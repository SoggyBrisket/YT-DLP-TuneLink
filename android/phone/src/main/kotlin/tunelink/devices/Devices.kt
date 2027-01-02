package tunelink.devices

import java.io.IOException
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.runInterruptible
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import tunelink.Settings
import tunelink.core.AudioFile
import tunelink.core.InvalidRecord
import tunelink.core.LargeRemoval
import tunelink.core.Lyrics
import tunelink.core.Peer
import tunelink.core.Removals
import tunelink.core.Score
import tunelink.core.Store
import tunelink.link.ByteStream
import tunelink.link.HandshakeFailed
import tunelink.link.LinkClosed
import tunelink.link.LinkConnector
import tunelink.link.LinkSession
import tunelink.link.PairingCode
import tunelink.play.RemoteSong
import tunelink.wifi.HomeNetwork
import tunelink.wifi.WifiLinks

enum class Status {
    /** Not connected. The app tries again by itself. */
    AWAY,
    CONNECTING,
    CONNECTED,

    /** The PC no longer knows this phone. Scan a new code. */
    REFUSED,
}

data class Copying(val song: Int, val songs: Int, val done: Long = 0, val size: Long = 0)

data class DeviceView(
    val peer: Peer,
    val status: Status = Status.AWAY,
    val isOnWifi: Boolean = false,
    val isOnBluetooth: Boolean = false,
    /** It can be reached without Bluetooth. */
    val hasNetwork: Boolean = false,
    val isSyncing: Boolean = false,
    /** What the PC can play, by track id. */
    val files: Map<String, AudioFile> = emptyMap(),
    val copying: Copying? = null,
    /** A sync would remove this much, and waits for the person's answer. */
    val question: Removals? = null,
    val problem: String? = null,
) {
    val isConnected: Boolean get() = status == Status.CONNECTED
}

/**
 * Keeps the paired PCs connected and in step while [isActive], and copies songs from them. The PC does
 * the same from its side, so together they sync both ways.
 */
class Devices(
    private val scope: CoroutineScope,
    private val store: Store,
    private val connector: LinkConnector,
    private val dialer: Dialer,
    private val settings: Settings,
    /** The library or the audio on this phone changed. */
    private val onChanged: suspend () -> Unit,
    /** Covers or lyrics came from a PC. */
    private val onExtras: suspend () -> Unit,
    /** Turn off to stop looking for PCs, for example when the app is out of sight. */
    private val isActive: StateFlow<Boolean>,
    /** How long the PC may wait to hear about covers and lyrics found here. */
    private val quietMillis: Long = 60_000,
    /** Connects to a PC on the home network, for one without Bluetooth. Blocks. Throws IOException. */
    private val dialNetwork: (String) -> ByteStream = HomeNetwork()::dial,
) {
    private inner class Device(val peer: Peer) {
        val syncs = Channel<Unit>(Channel.CONFLATED)
        val copies = Channel<Unit>(Channel.CONFLATED)
        val extras = Channel<Unit>(Channel.CONFLATED)
        val wake = Channel<Unit>(Channel.CONFLATED)
        val handover = Channel<LinkSession>(1)
        var job: Job? = null
        var copyJob: Job? = null

        /** What the person asked to copy: nothing (null), some songs, or all of them (empty). */
        @Volatile var wanted: Set<String>? = null

        /** Songs that were asked for one by one. They are copied whatever their score. */
        @Volatile var asked: Set<String> = emptySet()
    }

    private val quiet = Channel<Unit>(Channel.CONFLATED)
    private val devices = HashMap<String, Device>() // by device id; guarded by itself
    private val views = MutableStateFlow<List<DeviceView>>(emptyList())
    val view: StateFlow<List<DeviceView>> = views.asStateFlow()

    val radio: StateFlow<Radio> get() = dialer.radio

    val wifi: WifiLinks = WifiLinks(
        connector,
        store,
        onChange = { peer -> refresh(peer) },
        onLibraryChanged = { peer -> device(peer)?.syncs?.trySend(Unit) },
        onRemote = { peer, message -> if (message["t"] == "plugin") heardPlugin(peer, message) else onRemote(peer, message) },
    )

    private val wifiAllowed = MutableStateFlow(wifi.isAllowed)
    val usesWifi: StateFlow<Boolean> = wifiAllowed.asStateFlow()

    /** The person's switch. Off, only Bluetooth is used. */
    suspend fun setUsesWifi(value: Boolean) {
        withContext(Dispatchers.IO) { wifi.isAllowed = value }
        wifiAllowed.value = value
    }

    // --- the remote control -------------------------------------------------------------------

    private val watched = MutableStateFlow(false)

    /** A watch is open that may control a PC, so PCs are looked for also while the app is out of sight. */
    var isWatched: Boolean
        get() = watched.value
        set(value) {
            watched.value = value
            if (value) connectNow()
        }

    /** What a PC says about what it plays. Runs on a background thread and must not block. */
    @Volatile var onRemote: (Peer, Map<String, Any?>) -> Unit = { _, _ -> }

    /** What a plugin on a PC says to the one with this id here. Runs on a background thread and must not block. */
    @Volatile var onPlugin: (Peer, String, Map<String, Any?>) -> Unit = { _, _, _ -> }

    private fun heardPlugin(peer: Peer, message: Map<String, Any?>) {
        @Suppress("UNCHECKED_CAST") // JSON has only text as keys
        onPlugin(peer, message["plugin"] as? String ?: return, message["data"] as? Map<String, Any?> ?: return)
    }

    /** To the plugin with this id on a PC. Lost if it isn't connected or has no such plugin. */
    fun sendPlugin(peer: Peer, plugin: String, data: Map<String, Any?>) {
        wifi.best(peer)?.sendPlugin(plugin, data)
    }

    /** The PCs that can be reached now. */
    fun connected(): List<Peer> = views.value.map { it.peer }.filter { wifi.best(it) != null }

    fun sendRemote(peer: Peer, type: String, vararg fields: Pair<String, Any?>) {
        wifi.best(peer)?.sendRemote(type, *fields)
    }

    /** The lyrics that the PC has for a song. Throws IOException. */
    suspend fun lyrics(peer: Peer, trackId: String): Lyrics? =
        runInterruptible(Dispatchers.IO) { wifi.over(peer) { it.lyrics(trackId) } }

    /** Starts looking after the PCs that are paired. */
    suspend fun start() {
        scope.launch {
            for (x in quiet) {
                delay(quietMillis)
                libraryEdited()
            }
        }
        scope.launch { isActive.collect { if (it) connectNow() } }
        reconcile()
    }

    /** Computers to choose from when a pairing code has no address. */
    fun known(): List<Nearby> = dialer.known()

    /** Uses a scanned code once. Throws IOException, with [HandshakeFailed] when the PC refused. */
    suspend fun pair(code: PairingCode, bluetooth: String? = code.bluetoothAddress) {
        val session = connect { open(bluetooth, code.networkAddresses) { connector.pair(it, code) } }
        val id = session.peer.deviceId
        // What the code doesn't say may only be switched off on the PC now.
        if (bluetooth != null) settings.setAddress(id, bluetooth)
        if (code.networkAddresses.isNotEmpty()) settings.setNetwork(id, code.networkAddresses)
        reconcile(session)
    }

    suspend fun unpair(peer: Peer) {
        withContext(Dispatchers.IO) { wifi.unpair(peer) }
        settings.setAddress(peer.deviceId, null)
        settings.setNetwork(peer.deviceId, emptyList())
        reconcile()
    }

    /** Tries all PCs now instead of at the next turn. */
    fun connectNow() = all().forEach { it.wake.trySend(Unit) }

    /** The person changed the library here. */
    fun libraryEdited() = all().forEach { device ->
        scope.launch(Dispatchers.IO) { device.tell() }
    }

    /** Covers, details or lyrics were found here. The PC hears of many at once, some time later. */
    fun extrasFound() {
        quiet.trySend(Unit)
    }

    fun syncNow() = all().forEach { it.syncs.trySend(Unit) }

    /** The person's answer to [DeviceView.question]. */
    fun answer(peer: Peer, remove: Boolean) {
        val device = device(peer) ?: return
        change(peer) { it.copy(question = null) }
        scope.launch {
            if (!remove) withContext(Dispatchers.IO) { store.keepEverything() }
            if (sync(device, allowLargeRemoval = remove)) device.tell()
        }
    }

    /**
     * Copies songs from the PC, all that are missing or just these. Goes on after a lost connection.
     * "All" leaves out the songs at the lowest score.
     */
    fun copy(peer: Peer, trackIds: Set<String> = emptySet()) {
        val device = device(peer) ?: return
        val before = device.wanted
        device.asked = device.asked + trackIds
        device.wanted = if (trackIds.isEmpty() || before?.isEmpty() == true) emptySet() else before.orEmpty() + trackIds
        device.copies.trySend(Unit)
    }

    fun stopCopying(peer: Peer) {
        val device = device(peer) ?: return
        device.wanted = null
        device.asked = emptySet()
        device.copyJob?.cancel()
    }

    /** A song on a PC that is connected now. */
    fun remoteSong(trackId: String): RemoteSong? = views.value.firstNotNullOfOrNull { v ->
        val f = v.files[trackId]
        if (f == null || wifi.best(v.peer) == null) null else Remote(v.peer, f)
    }

    private inner class Remote(private val peer: Peer, override val file: AudioFile) : RemoteSong {
        override fun read(position: Long, length: Int) = wifi.over(peer) { it.read(file, position, length) }
    }

    // --- one PC ------------------------------------------------------------------------------

    private suspend fun lookAfter(device: Device) = coroutineScope {
        launch { for (x in device.syncs) sync(device) }
        launch { for (x in device.extras) pullExtras(device.peer) }
        launch {
            for (x in device.copies) {
                device.copyJob = launch { copyWanted(device) }.also { it.join() }
            }
        }
        keepConnected(device)
    }

    private suspend fun keepConnected(device: Device) {
        val peer = device.peer
        var pause = FIRST_PAUSE
        var refusals = 0
        while (true) {
            var session = device.handover.tryReceive().getOrNull()
            if (session == null) {
                val bluetooth = settings.addressOf(peer.deviceId)
                val network = settings.networkOf(peer.deviceId)
                combine(isActive, watched, dialer.radio, wifiAllowed, settings.stayConnected.state) { active, watched, radio, wifi, stay ->
                    val isPossible = (radio == Radio.READY && bluetooth != null) || (wifi && network.isNotEmpty())
                    (active || watched) && stay && isPossible
                }.first { it }
                if (wifi.best(peer) == null) change(peer) { it.copy(status = Status.CONNECTING) }
                try {
                    session = connect { open(bluetooth, network) { connector.reconnect(it, peer) } }
                } catch (_: HandshakeFailed) {
                    refusals++ // once can also be a connection that broke at a bad moment
                } catch (_: IOException) {
                    // It is off, or out of reach.
                }
            }
            if (session != null) {
                refusals = 0
                pause = FIRST_PAUSE
                stayWith(device, session)
            }
            refresh(peer)
            if (refusals >= MAX_REFUSALS) change(peer) { it.copy(status = Status.REFUSED) }
            val woken = withTimeoutOrNull(pause) { device.wake.receive() } != null
            pause = if (woken) FIRST_PAUSE else minOf(pause * 2, MAX_PAUSE)
        }
    }

    /** Until this link ends. */
    private suspend fun stayWith(device: Device, session: LinkSession) {
        val ended = CompletableDeferred<Unit>()
        session.onLibraryChanged = { device.syncs.trySend(Unit) }
        session.onClosed = { ended.complete(Unit) }
        try {
            wifi.attach(session)
            session.start()
            refresh(device.peer)
            if (sync(device)) device.tell()
            ended.await()
        } finally {
            session.close()
        }
        scope.launch { reconcile() } // the PC may have ended it because it unpaired this phone
    }

    /** Asks the PC to pull too. */
    private fun Device.tell() {
        try {
            wifi.best(peer)?.notifyLibraryChanged()
        } catch (_: IOException) {
            // It pulls when it is back.
        }
    }

    /** False if it didn't work, or waits for the person. */
    private suspend fun sync(device: Device, allowLargeRemoval: Boolean = false): Boolean {
        val peer = device.peer
        if (wifi.best(peer) == null) return false
        change(peer) { it.copy(isSyncing = true) }
        try {
            val files = runInterruptible(Dispatchers.IO) {
                wifi.over(peer) { it.syncLibrary(allowLargeRemoval) }
                wifi.over(peer) { it.remoteFiles() }
            }
            onChanged()
            change(peer) { v -> v.copy(files = files.associateBy { it.trackId }, question = null, problem = null) }
            if (settings.copyFromPc.state.value && device.wanted == null) device.wanted = emptySet()
            if (device.wanted != null) device.copies.trySend(Unit)
            device.extras.trySend(Unit)
            return true
        } catch (e: LargeRemoval) {
            change(peer) { it.copy(question = e.removals) }
        } catch (_: InvalidRecord) {
            change(peer) { it.copy(problem = "The PC sent something this version can't read. Update both apps.") }
        } catch (_: LinkClosed) {
            // Syncs again once it is back.
        } catch (_: IOException) {
            change(peer) { it.copy(problem = "The last sync didn't finish. It will be tried again.") }
        } finally {
            change(peer) { it.copy(isSyncing = false) }
        }
        return false
    }

    /** Some at a time, so that they show up while more are coming. */
    private suspend fun pullExtras(peer: Peer) {
        try {
            do {
                val got = runInterruptible(Dispatchers.IO) { wifi.over(peer) { it.syncExtras() } }
                if (got.came > 0) onExtras()
            } while (got.isMore)
        } catch (_: IOException) {
            // The songs are fine without. The next sync asks again.
        }
    }

    private suspend fun copyWanted(device: Device) {
        val peer = device.peer
        val only = device.wanted ?: return
        if (wifi.best(peer) == null) return // starts again after the next sync
        var failed = 0
        try {
            val missing = runInterruptible(Dispatchers.IO) {
                val found = wifi.over(peer) { it.missingFiles() }
                if (only.isNotEmpty()) return@runInterruptible found.filter { it.trackId in only }
                val scores = store.scores()
                found.filter { (scores[it.trackId] ?: 0) > Score.LOWEST || it.trackId in device.asked }
            }
            missing.forEachIndexed { i, f ->
                change(peer) { it.copy(copying = Copying(i + 1, missing.size, 0, f.size), problem = null) }
                try {
                    runInterruptible(Dispatchers.IO) {
                        wifi.copyFile(peer, f) { done, size ->
                            change(peer) { it.copy(copying = Copying(i + 1, missing.size, done, size)) }
                        }
                    }
                    onChanged()
                } catch (e: LinkClosed) {
                    throw e
                } catch (_: IOException) {
                    failed++ // this song only: gone meanwhile, damaged, or no room
                }
            }
            // Songs asked for meanwhile are still wanted.
            device.wanted = device.wanted?.takeIf { it != only }
            if (failed > 0) change(peer) { it.copy(problem = "$failed of ${missing.size} songs couldn't be copied.") }
        } catch (_: LinkClosed) {
            // `wanted` stays, so it goes on after the next sync.
        } catch (_: IOException) {
            change(peer) { it.copy(problem = "The songs couldn't be copied. Try again.") }
        } finally {
            change(peer) { it.copy(copying = null) }
        }
    }

    // --- bookkeeping ---------------------------------------------------------------------------

    /** Over Bluetooth if that works, or else at the first network address where the PC answers. Blocks. */
    private fun open(bluetooth: String?, network: List<String>, link: (ByteStream) -> LinkSession): LinkSession {
        var problem = IOException("no way to reach it")
        if (bluetooth != null && dialer.radio.value == Radio.READY) {
            try {
                return link(dialer.dial(bluetooth))
            } catch (e: HandshakeFailed) {
                throw e
            } catch (e: IOException) {
                problem = e
            } catch (e: SecurityException) {
                problem = IOException("Bluetooth isn't allowed", e)
            }
        }
        if (!wifi.isAllowed) throw problem
        for (address in network) {
            try {
                return link(dialNetwork(address))
            } catch (e: IOException) {
                // Another PC can have this address by now, so a refusal isn't the last word.
                if (problem !is HandshakeFailed) problem = e
            }
        }
        throw problem
    }

    /** Off the main thread, and never losing a link that opens just as the caller is cancelled. */
    private suspend fun connect(open: () -> LinkSession): LinkSession {
        var opened: LinkSession? = null
        try {
            return withContext(Dispatchers.IO) { open().also { opened = it } }
        } catch (e: CancellationException) {
            opened?.close()
            throw e
        }
    }

    /** Makes the list match the paired PCs in the store. [first] is the open link to a new one. */
    private suspend fun reconcile(first: LinkSession? = null) {
        val peers = withContext(Dispatchers.IO) { store.peers() }
        synchronized(devices) {
            val gone = devices.values.filter { d ->
                peers.none { it == d.peer } || d.peer.deviceId == first?.peer?.deviceId
            }
            for (device in gone) {
                devices.remove(device.peer.deviceId)
                device.job?.cancel()
            }
            val new = peers.filter { it.deviceId !in devices }.map { peer ->
                Device(peer).also { devices[peer.deviceId] = it }
            }
            if (first != null) devices[first.peer.deviceId]?.handover?.trySend(first) ?: first.close()
            views.update { old -> peers.map { p -> old.find { it.peer == p } ?: DeviceView(p, hasNetwork = settings.networkOf(p.deviceId).isNotEmpty()) } }
            for (device in new) device.job = scope.launch { lookAfter(device) }
        }
    }

    private fun refresh(peer: Peer) = change(peer) {
        val isThere = wifi.best(peer) != null
        it.copy(
            status = if (isThere) Status.CONNECTED else Status.AWAY,
            isOnWifi = wifi.isOnWifi(peer),
            isOnBluetooth = wifi.isOnBluetooth(peer),
            hasNetwork = settings.networkOf(peer.deviceId).isNotEmpty(),
            files = if (isThere) it.files else emptyMap(),
        )
    }

    private fun change(peer: Peer, edit: (DeviceView) -> DeviceView) =
        views.update { all -> all.map { if (it.peer.deviceId == peer.deviceId) edit(it) else it } }

    private fun device(peer: Peer) = synchronized(devices) { devices[peer.deviceId] }

    private fun all() = synchronized(devices) { devices.values.toList() }

    private companion object {
        const val FIRST_PAUSE = 5_000L
        const val MAX_PAUSE = 300_000L
        const val MAX_REFUSALS = 3
    }
}
