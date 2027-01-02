package tunelink

import java.io.File
import java.io.IOException
import java.net.Socket
import java.nio.file.Path
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.runBlocking
import org.junit.jupiter.api.AfterEach
import org.junit.jupiter.api.Assertions.assertArrayEquals
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertNull
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.BeforeEach
import org.junit.jupiter.api.Test
import org.junit.jupiter.api.assertThrows
import org.junit.jupiter.api.io.TempDir
import tunelink.core.AudioFolder
import tunelink.core.Store
import tunelink.devices.Devices
import tunelink.devices.Dialer
import tunelink.devices.Nearby
import tunelink.devices.Radio
import tunelink.link.ByteStream
import tunelink.link.HandshakeFailed
import tunelink.link.IdentityFile
import tunelink.link.LinkConnector
import tunelink.link.PairingCode
import tunelink.wifi.networkStream

/** The phone's connections against the real PC code, with a local socket instead of Bluetooth. */
class DevicesTest {
    @TempDir lateinit var folder: Path
    private val pc = PythonPeer()
    private lateinit var scope: CoroutineScope
    private lateinit var start: () -> Unit
    private val active = MutableStateFlow(true)
    private val radio = MutableStateFlow(Radio.READY)
    private var port = 0
    private var dials = 0
    private val sockets = ArrayList<Socket>()
    private lateinit var store: Store
    private lateinit var audio: AudioFolder
    private lateinit var devices: Devices
    @Volatile private var extrasCame = 0

    private val dialer = object : Dialer {
        override val radio = this@DevicesTest.radio
        override fun known() = emptyList<Nearby>()
        override fun dial(address: String): ByteStream {
            dials++
            if (address != "AA:BB:CC:DD:EE:FF") throw IOException("wrong address")
            val socket = Socket("127.0.0.1", port).also { sockets += it }
            return ByteStream(socket.getInputStream(), socket.getOutputStream(), socket::close)
        }
    }

    @BeforeEach fun setUp() {
        store = Store(TestDatabase())
        audio = AudioFolder(folder.resolve("audio").toFile(), store)
        val key = javax.crypto.spec.SecretKeySpec(ByteArray(16), "AES")
        val identity = IdentityFile(File(folder.toFile(), "identity")) { key }.loadOrCreate()
        val settings = testSettings()
        start = {
            scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
            devices = Devices(
                scope, store, LinkConnector(identity, store, audio, "Pixel"), dialer, settings, {}, { extrasCame++ }, active, 200,
            ) { address -> networkStream(Socket("127.0.0.1", address.removePrefix("192.168.7.7:").toInt()).also { sockets += it }) }
            runBlocking { devices.start() }
        }
        start()
        port = ((pc.call("start_pc", "root" to folder.toString()) as Map<*, *>)["port"] as Long).toInt()
    }

    @AfterEach fun tearDown() {
        scope.cancel()
        pc.close()
    }

    private fun pair() = runBlocking {
        val code = PairingCode.parse(pc.call("offer") as String)
        devices.pair(code, code.bluetoothAddress!!)
        waitFor("connected") { device().isConnected && !device().isSyncing }
    }

    private fun device() = devices.view.value.single()

    private fun addSong(n: Int, size: Int) =
        (pc.call("add_song", "n" to n, "size" to size) as Map<*, *>)["path"] as String

    @Test fun `pairs, syncs both ways, copies and streams`() {
        val path = addSong(1, 700_000)
        store.addTrack(song(5))
        pair()
        waitFor("the PC's song") { store.tracks().size == 2 && device().files.size == 1 }
        assertEquals(1, dials)
        waitFor("the PC is told") { (pc.call("library_changes") as Long) > 0 }

        val remote = devices.remoteSong(song(1).id)!!
        val original = File(path).readBytes()
        assertArrayEquals(original.copyOfRange(1000, 2000), remote.read(1000, 1000))

        devices.copy(device().peer)
        waitFor("the copy") { audio.find(song(1).id) != null && device().copying == null }
        assertArrayEquals(original, audio.find(song(1).id)!!.readBytes())

        addSong(2, 1000)
        pc.call("notify")
        waitFor("a change over there") { device().files.size == 2 }
    }

    @Test fun `the PC app copies songs saved here by itself`() {
        fun save(n: Int, size: Int) {
            store.addTrack(song(n))
            val file = File(folder.toFile(), "incoming").apply { writeBytes(ByteArray(size) { (it * n).toByte() }) }
            audio.adopt(song(n).id, file, "audio/mp4")
        }
        port = ((pc.call("start_app", "root" to folder.toString()) as Map<*, *>)["port"] as Long).toInt()
        save(1, 5_000_000)
        save(2, 1000)
        store.removeTrack(song(2).id) // its audio stays on the phone, and only there
        val code = PairingCode.parse(pc.call("app_offer") as String)
        runBlocking { devices.pair(code, code.bluetoothAddress!!) }
        waitFor("the song") { pc.call("app_has") == listOf(song(1).id) }

        sockets.last().close()
        waitFor("lost") { !device().isConnected }
        save(3, 5_000_000)
        devices.connectNow()
        waitFor("the song saved while apart") { pc.call("app_has") == listOf(song(1).id, song(3).id) }

        save(4, 1000)
        devices.extrasFound() // what the app does when a download is finished
        waitFor("the song saved while connected") { (pc.call("app_has") as List<*>).size == 3 }
        assertEquals(setOf(song(1).id, song(3).id, song(4).id), store.tracks().map { it.id }.toSet())
    }

    @Test fun `covers and lyrics follow a sync, and the PC hears of what is found here`() {
        store.addTrack(song(1))
        store.addTrack(song(2))
        val jpeg = "ffd8ffc00011080040004000112233"
        pc.call("add_cover", "track_id" to song(1).id, "hex" to jpeg)
        pair()
        waitFor("the cover") { audio.covers.find(song(1).id) != null && extrasCame > 0 }
        pc.call("set_lyrics", "track_id" to song(2).id, "text" to "Words", "timed" to false)
        pc.call("notify")
        waitFor("the lyrics") { store.lyrics(song(2).id)?.text == "Words" }

        waitFor("a quiet PC") { (pc.call("library_changes") as Long) > 0 }
        Thread.sleep(300)
        val before = pc.call("library_changes") as Long
        repeat(20) { devices.extrasFound() }
        waitFor("the PC is told") { (pc.call("library_changes") as Long) > before }
        Thread.sleep(500)
        assertTrue((pc.call("library_changes") as Long) <= before + 2)
    }

    @Test fun `copies the PC's songs by itself, but none at the lowest score`() {
        addSong(1, 1000)
        addSong(2, 1000)
        store.addTrack(song(1))
        repeat(10) { store.dislike(song(1).id) }
        pair()
        waitFor("the other song") { audio.find(song(2).id) != null && device().copying == null }
        assertNull(audio.find(song(1).id))
        devices.copy(device().peer, setOf(song(1).id))
        waitFor("the one asked for") { audio.find(song(1).id) != null }
    }

    @Test fun `comes back by itself, and goes on copying`() {
        addSong(1, 3_000_000)
        pair()
        devices.copy(device().peer)
        waitFor("half a copy") { (device().copying?.done ?: 0) > 0 }
        sockets.last().close()
        waitFor("lost") { !device().isConnected }
        assertNull(devices.remoteSong(song(1).id))
        devices.connectNow()
        waitFor("the rest") { audio.find(song(1).id) != null }
        assertEquals(2, dials)
    }

    @Test fun `asks before a sync removes a lot`() {
        val lists = (1..4).map { store.createPlaylist("P$it") }
        pair()
        pc.call("sync")
        lists.forEach { pc.call("edit", "store" to 0, "action" to "delete_playlist", "args" to listOf(it)) }
        pc.call("notify")
        waitFor("the question") { device().question?.playlists?.size == 4 }
        assertEquals(4, store.playlists().size)
        devices.answer(device().peer, remove = false)
        waitFor("a finished sync") { !device().isSyncing && device().question == null }
        assertEquals(4, store.playlists().size)
    }

    @Test fun `rests while out of sight, and when the PC unpairs`() {
        pair()
        active.value = false
        sockets.last().close()
        waitFor("lost") { !device().isConnected }
        devices.connectNow()
        Thread.sleep(300)
        assertEquals(1, dials)
        active.value = true
        waitFor("back") { device().isConnected && !device().isSyncing }
        pc.call("unpair")
        waitFor("forgotten") { devices.view.value.isEmpty() }
    }

    private fun pairWithoutBluetooth() {
        radio.value = Radio.MISSING
        pc.call("start_app", "root" to folder.toString(), "network" to true)
        val code = PairingCode.parse(pc.call("app_offer") as String)
        assertNull(code.bluetoothAddress)
        runBlocking { devices.pair(code) }
        waitFor("connected") { device().isConnected && !device().isSyncing }
    }

    @Test fun `a PC without Bluetooth pairs, syncs, and comes back after both were restarted`() {
        store.addTrack(song(1))
        val file = File(folder.toFile(), "incoming").apply { writeBytes(ByteArray(500_000) { it.toByte() }) }
        audio.adopt(song(1).id, file, "audio/mp4")
        pairWithoutBluetooth()
        assertTrue(device().isOnWifi && !device().isOnBluetooth && device().hasNetwork)
        waitFor("the song on the PC") { pc.call("app_has") == listOf(song(1).id) }
        waitFor("its file") { device().files.size == 1 || run { devices.syncNow(); Thread.sleep(100); false } }
        assertEquals(1000, devices.remoteSong(song(1).id)!!.read(1000, 1000).size)
        devices.sendRemote(device().peer, "remote.do", "act" to "pause") // as for a watch
        waitFor("the watch's pause") { (pc.call("app_remote") as List<*>).size == 1 }

        pc.call("stop_app")
        waitFor("lost") { !device().isConnected }
        scope.cancel()
        start()
        assertTrue(device().hasNetwork)
        pc.call("start_app", "root" to folder.toString(), "network" to true)
        devices.connectNow()
        waitFor("back") { device().isConnected && device().isOnWifi }
        assertEquals(0, dials) // never Bluetooth
        assertEquals(2, sockets.size)
    }

    @Test fun `the Wi-Fi switch also ends a link without Bluetooth`() {
        pairWithoutBluetooth()
        runBlocking { devices.setUsesWifi(false) }
        waitFor("lost") { !device().isConnected }
        devices.connectNow()
        Thread.sleep(300)
        assertEquals(1, sockets.size)
        runBlocking { devices.setUsesWifi(true) }
        devices.connectNow()
        waitFor("back") { device().isConnected }
    }

    @Test fun `falls back to the network when Bluetooth doesn't get through`() {
        pc.call("start_app", "root" to folder.toString(), "network" to true)
        port = 1 // nobody listens there
        val code = PairingCode.parse(pc.call("app_offer") as String + "&a=AA:BB:CC:DD:EE:FF")
        runBlocking { devices.pair(code) }
        waitFor("connected") { device().isConnected && device().isOnWifi }
        assertEquals(1, dials)
    }

    @Test fun `a used code is refused`() {
        val code = PairingCode.parse(pc.call("offer") as String)
        pc.call("advance", "seconds" to 121)
        assertThrows<HandshakeFailed> { runBlocking { devices.pair(code, code.bluetoothAddress!!) } }
        assertTrue(devices.view.value.isEmpty())
        assertTrue(store.peers().isEmpty())
    }
}
