package tunelink.wifi

import java.io.IOException
import java.net.Inet4Address
import java.net.InetAddress
import java.net.NetworkInterface
import java.nio.ByteBuffer
import java.util.concurrent.TimeUnit
import kotlin.concurrent.thread
import tunelink.core.AudioFile
import tunelink.core.Peer
import tunelink.core.Store
import tunelink.link.LinkClosed
import tunelink.link.LinkConnector
import tunelink.link.LinkSession

/**
 * Uses Wi-Fi beside Bluetooth while it is there, and Bluetooth alone when it is not. The Bluetooth link
 * tells the PC where to connect. A link to a PC without Bluetooth is over the network from the start, and
 * needs no second one. The rules are in docs/protocol.md.
 *
 * Keep one for the whole app. The callbacks run on background threads.
 */
class WifiLinks(
    private val connector: LinkConnector,
    private val store: Store,
    /** A Wi-Fi link to this device opened or closed. */
    private val onChange: (Peer) -> Unit = {},
    /** The device said over Wi-Fi that its library changed. */
    private val onLibraryChanged: (Peer) -> Unit = {},
    /** The device said what it plays, over any link. */
    private val onRemote: (Peer, Map<String, Any?>) -> Unit = { _, _ -> },
    private val addresses: () -> List<InetAddress> = ::wifiAddresses,
) {
    private class Device(val peer: Peer) {
        /** The link that this phone opened, over Bluetooth or the home network. */
        var first: LinkSession? = null
        var wifi: LinkSession? = null
        var nextTry = System.nanoTime()
        var retrySeconds = FIRST_RETRY_SECONDS

        fun open() = listOfNotNull(wifi, first).filter { !it.isClosed }
    }

    private val lock = Any() // never held while calling a session, a door or a callback
    private val devices = HashMap<ByteBuffer, Device>()
    private var door: WifiDoor? = null
    private var allowed = store.wifiAllowed

    /** The person's switch, remembered. Switching it off closes the Wi-Fi links. */
    var isAllowed: Boolean
        get() = synchronized(lock) { allowed }
        set(value) {
            store.wifiAllowed = value
            val ending = synchronized(lock) {
                allowed = value
                for (device in devices.values) device.tryAgainNow()
                if (value) emptyList() else devices.values.flatMap { d -> d.open().filter { it.isNetwork } }
            }
            if (!value) closeDoor()
            ending.forEach { it.close() }
        }

    /** Tell this about each link that this phone opened, before starting it. */
    fun attach(session: LinkSession) {
        val peer = session.peer
        val others = synchronized(lock) {
            devices.getOrPut(peer.key) { Device(peer) }.first = session
            devices.values.filter { it.peer.key != peer.key }.mapNotNull { d -> d.wifi?.let { d.peer to it } }
        }
        session.onRemote = { onRemote(peer, it) }
        watch(peer, session)
        // A device that was paired afresh has a new key.
        for ((other, wifi) in others) if (!isPaired(other)) wifi.close()
        if (session.isNetwork && !isAllowed) session.close() // switched off while it was opening
    }

    /** The link to use now: Wi-Fi if it is open, or else Bluetooth. Null if there is none. */
    fun best(peer: Peer): LinkSession? = synchronized(lock) { devices[peer.key]?.open()?.firstOrNull() }

    fun isOnWifi(peer: Peer): Boolean = isOpen(peer) { it.isNetwork }

    fun isOnBluetooth(peer: Peer): Boolean = isOpen(peer) { !it.isNetwork }

    private fun isOpen(peer: Peer, which: (LinkSession) -> Boolean) =
        synchronized(lock) { devices[peer.key]?.open().orEmpty().any(which) }

    /**
     * Does something over the best link, and again over the next one if that link breaks. Use it for
     * LinkSession.read and LinkSession.syncLibrary. For whole songs there is [copyFile].
     */
    fun <T> over(peer: Peer, action: (LinkSession) -> T): T {
        while (true) {
            val session = best(peer) ?: throw LinkClosed("not connected")
            try {
                return action(session)
            } catch (e: LinkClosed) {
                if (!session.isClosed) {
                    // It answers pings, but not requests. Without Wi-Fi there is nothing to change to.
                    if (synchronized(lock) { devices[peer.key]?.wifi } !== session) throw e
                    session.close()
                }
                if (best(peer) == null) throw e
            }
        }
    }

    /** LinkSession.copyFile, over whichever link is best at each moment. Asks for Wi-Fi first. */
    fun copyFile(peer: Peer, f: AudioFile, onProgress: (done: Long, total: Long) -> Unit = { _, _ -> }): AudioFile {
        val wanted = synchronized(lock) {
            val device = devices[peer.key]
            val now = System.nanoTime()
            if (device == null || device.open().any { it.isNetwork } || now - device.nextTry < 0) {
                false
            } else {
                device.nextTry = now + TimeUnit.SECONDS.toNanos(device.retrySeconds)
                device.retrySeconds = minOf(device.retrySeconds * 2, MAX_RETRY_SECONDS)
                true
            }
        }
        if (wanted) best(peer)?.let { offer(peer, it) }
        while (true) {
            over(peer) { session -> session.copyFile(f, onProgress) { best(peer) !== session } }?.let { return it }
        }
    }

    /** Forgets the device, tells it so over every link, and closes them. */
    fun unpair(peer: Peer) {
        store.removePeer(peer) // first, so that a link that is just opening is refused
        val device = synchronized(lock) { devices.remove(peer.key) }
        closeDoor(peer)
        for (session in listOfNotNull(device?.wifi, device?.first)) {
            thread(name = "unpair", isDaemon = true) { session.unpair() }
            // Telling it can block on a slow link. The end comes either way.
            thread(name = "unpair-limit", isDaemon = true) {
                Thread.sleep(UNPAIR_MILLIS)
                session.close()
            }
        }
    }

    /** Opens the door for the device, unless one is open already, and says where it is. */
    private fun offer(peer: Peer, over: LinkSession) {
        if (!isAllowed || !isPaired(peer)) return
        val current = synchronized(lock) { door?.takeIf { it.isOpen } }
        if (current != null) {
            if (current.peer.key == peer.key) over.offerWifi(current.hosts, current.port)
            return
        }
        val here = addresses().take(MAX_HOSTS)
        if (here.isEmpty()) return
        val new = try {
            WifiDoor(here, peer, connector) { entered(peer, it) }
        } catch (_: IOException) {
            return // Bluetooth carries on
        }
        val isWanted = synchronized(lock) {
            (allowed && door?.isOpen != true).also { if (it) door = new }
        }
        if (isWanted) over.offerWifi(new.hosts, new.port) else new.close()
    }

    private fun entered(peer: Peer, session: LinkSession) {
        watch(peer, session)
        session.onLibraryChanged = { onLibraryChanged(peer) }
        session.onRemote = { onRemote(peer, it) }
        val isPaired = isPaired(peer)
        var old: LinkSession? = null
        val isWanted = synchronized(lock) {
            val device = devices[peer.key]
            if (allowed && isPaired && device != null) {
                old = device.wifi
                device.wifi = session
                device.tryAgainNow()
                true
            } else {
                false
            }
        }
        if (!isWanted) return session.close()
        session.start()
        old?.close()
        onChange(peer)
    }

    private fun watch(peer: Peer, session: LinkSession) {
        session.onWifiWanted = { offer(peer, session) }
        session.onEnded = {
            var wasWifi = false
            val others = synchronized(lock) {
                val device = devices[peer.key]
                if (device?.wifi === session) {
                    device.wifi = null
                    wasWifi = true
                }
                listOfNotNull(device?.wifi, device?.first).filter { it !== session }
            }
            if (!isPaired(peer)) {
                others.forEach { it.close() }
                closeDoor(peer)
            }
            if (wasWifi) onChange(peer)
        }
    }

    private fun closeDoor(only: Peer? = null) = synchronized(lock) {
        door?.takeIf { only == null || it.peer.key == only.key }?.also { door = null }
    }?.close()

    private fun isPaired(peer: Peer) = store.peers().any { it.key == peer.key }

    private fun Device.tryAgainNow() {
        nextTry = System.nanoTime()
        retrySeconds = FIRST_RETRY_SECONDS
    }

    private val Peer.key: ByteBuffer get() = ByteBuffer.wrap(publicKey)

    private companion object {
        const val MAX_HOSTS = 4
        const val FIRST_RETRY_SECONDS = 30L
        const val MAX_RETRY_SECONDS = 600L
        const val UNPAIR_MILLIS = 5000L
    }
}

/**
 * This phone's addresses on Wi-Fi and on its own hotspot, never those of mobile data or a VPN. Android
 * has no call that covers the hotspot, so this goes by the names that phones give these connections.
 */
internal fun wifiAddresses(): List<InetAddress> = try {
    NetworkInterface.getNetworkInterfaces()?.toList().orEmpty()
        .filter { it.isUp && WIFI_NAMES.matches(it.name) }
        .flatMap { it.inetAddresses.toList() }
        .filter { it is Inet4Address && it.isSiteLocalAddress } // 10/8, 172.16/12 and 192.168/16
} catch (_: IOException) {
    emptyList()
}

internal val WIFI_NAMES = Regex("(wlan|swlan|ap|softap)([0-9_].*)?")
