package tunelink.wifi

import java.io.File
import java.net.InetAddress
import java.net.Socket
import java.util.Random
import java.util.concurrent.atomic.AtomicInteger
import org.junit.jupiter.api.AfterEach
import org.junit.jupiter.api.Assertions.assertArrayEquals
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertFalse
import org.junit.jupiter.api.Assertions.assertNull
import org.junit.jupiter.api.Assertions.assertSame
import org.junit.jupiter.api.Assertions.assertThrows
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.BeforeEach
import org.junit.jupiter.api.Test
import org.junit.jupiter.api.io.TempDir
import tunelink.PythonPeer
import tunelink.TestDatabase
import tunelink.core.AudioFile
import tunelink.core.AudioFolder
import tunelink.core.Peer
import tunelink.core.Store
import tunelink.core.asObject
import tunelink.link.ByteStream
import tunelink.link.Identity
import tunelink.link.LinkClosed
import tunelink.link.LinkConnector
import tunelink.link.LinkSession
import tunelink.link.PairingCode
import tunelink.song
import tunelink.waitFor

/** The PC's real Wi-Fi code dials this phone code. One local socket stands in for Bluetooth. */
class WifiLinksTest {
    @TempDir lateinit var folder: File
    private val python = PythonPeer()
    private lateinit var pc: Map<String, Any?>
    private val store = Store(TestDatabase())
    private val audio by lazy { AudioFolder(File(folder, "phone-audio"), store) }
    private val connector by lazy { LinkConnector(Identity.generate(), store, audio, "Phone") }
    private val changes = AtomicInteger()
    private val libraryChanges = AtomicInteger()
    private val asked = AtomicInteger()
    private val wifi by lazy {
        WifiLinks(connector, store, { changes.incrementAndGet() }, { libraryChanges.incrementAndGet() }) {
            asked.incrementAndGet()
            listOf(InetAddress.getByName("127.0.0.1"))
        }
    }
    private lateinit var bluetooth: LinkSession
    private val peer: Peer get() = bluetooth.peer

    @BeforeEach
    fun start() {
        pc = python.call("start_pc", "root" to folder.path).asObject()!!
        python.call("allow_wifi", "on" to true)
        connect { connector.pair(it, PairingCode.parse(python.call("offer") as String)) }
    }

    @AfterEach
    fun stop() {
        wifi.isAllowed = false
        bluetooth.close()
        python.close()
    }

    private fun connect(how: (ByteStream) -> LinkSession) {
        val socket = Socket("127.0.0.1", (pc["port"] as Long).toInt())
        bluetooth = how(ByteStream(socket.getInputStream(), socket.getOutputStream(), socket::close))
        assertEquals(true, python.call("connected"))
        wifi.attach(bluetooth)
        bluetooth.start()
    }

    private fun songOnPc(n: Int): AudioFile {
        python.call("add_song", "n" to n.toLong(), "size" to 2_000_000L)
        bluetooth.syncLibrary()
        return bluetooth.missingFiles().single()
    }

    private fun assertArrived(f: AudioFile) =
        assertEquals(f.sha256, audio.find(f.trackId)!!.inputStream().use(AudioFolder::sha256))

    private fun lift(song: Int = 99) {
        wifi.copyFile(peer, songOnPc(song)) { _, _ -> waitFor("Wi-Fi") { wifi.isOnWifi(peer) } }
        waitFor("the PC to notice") { python.call("on_wifi") == true }
    }

    @Test
    fun `a copy to the phone starts on Bluetooth and moves to Wi-Fi`() {
        val f = songOnPc(1)
        val used = ArrayList<LinkSession?>()
        val progress = ArrayList<Long>()
        wifi.copyFile(peer, f) { done, _ ->
            used += wifi.best(peer)
            progress += done
            waitFor("Wi-Fi") { wifi.isOnWifi(peer) }
        }
        assertArrived(f)
        assertTrue(used.last() !== bluetooth)
        assertEquals(progress.toSortedSet().toList(), progress) // nothing was copied twice
        waitFor("the callback") { changes.get() == 1 }
        assertFalse(bluetooth.isClosed)
        assertEquals(1, asked.get())
    }

    @Test
    fun `a copy to the PC asks the phone for Wi-Fi and moves there`() {
        val data = ByteArray(2_000_000).also { Random(5).nextBytes(it) }
        store.addTrack(song(5))
        val mine = audio.adopt(song(5).id, File(audio.root, "in").apply { writeBytes(data) }, "audio/mp4")
        python.call("sync")
        val copied = python.call("copy_over_best").asObject()!!
        assertEquals(listOf(mine.sha256), copied["done"])
        assertEquals(true, (copied["used"] as List<*>).last())
        assertTrue(wifi.isOnWifi(peer))
    }

    @Test
    fun `losing Wi-Fi in mid-song continues on Bluetooth`() {
        lift()
        val f = songOnPc(1)
        val progress = ArrayList<Long>()
        wifi.copyFile(peer, f) { done, _ ->
            progress += done
            if (progress.size == 2) wifi.best(peer)!!.close()
        }
        assertArrived(f)
        assertEquals(progress.toSortedSet().toList(), progress)
        assertSame(bluetooth, wifi.best(peer))
    }

    @Test
    fun `losing Bluetooth leaves Wi-Fi working for everything`() {
        lift()
        val f = songOnPc(1)
        bluetooth.close()
        val session = wifi.best(peer)!!
        assertTrue(session !== bluetooth)
        assertEquals(1000, wifi.over(peer) { it.read(f, 0, 1000) }.size)
        wifi.copyFile(peer, f)
        assertArrived(f)
        session.notifyLibraryChanged()
        waitFor("the PC to hear of a change") { python.call("wifi_changes") == 1L }
        connect { connector.reconnect(it, store.peers().single()) }
        assertSame(session, wifi.best(peer)) // Bluetooth coming back leaves Wi-Fi alone
        bluetooth.close()
        session.close()
        assertNull(wifi.best(peer))
        assertThrows(LinkClosed::class.java) { wifi.copyFile(peer, f.copy(trackId = "yt:other______")) }
    }

    @Test
    fun `reading goes on when a link breaks`() {
        lift()
        val f = songOnPc(1)
        val expected = bluetooth.read(f, 5000, 1000)
        var tries = 0
        val got = wifi.over(peer) {
            if (tries++ == 0) it.close()
            it.read(f, 5000, 1000)
        }
        assertArrayEquals(expected, got)
        assertEquals(2, tries)
    }

    @Test
    fun `switched off means no Wi-Fi at all, also after a restart`() {
        lift()
        wifi.isAllowed = false
        waitFor("the PC to notice") { python.call("on_wifi") == false }
        assertFalse(wifi.isOnWifi(peer))
        val before = asked.get()
        assertArrived(wifi.copyFile(peer, songOnPc(1)))
        assertEquals(before, asked.get())
        assertFalse(WifiLinks(connector, store).isAllowed)
        assertTrue(WifiLinks(connector, Store(TestDatabase())).isAllowed) // on at first
    }

    @Test
    fun `a PC that doesn't use Wi-Fi isn't asked for every song`() {
        python.call("allow_wifi", "on" to false)
        for (n in 1..3) wifi.copyFile(peer, songOnPc(n))
        assertEquals(1, asked.get())
        assertFalse(wifi.isOnWifi(peer))
    }

    @Test
    fun `unpairing on either side ends both links`() {
        lift()
        val old = peer
        val links = listOf(bluetooth, wifi.best(old)!!)
        wifi.unpair(old)
        waitFor("both links to end") { links.all { it.isClosed } }
        waitFor("the PC to forget") { python.call("peers") == emptyList<Any>() }
        assertEquals(emptyList<Peer>(), store.peers())

        connect { connector.pair(it, PairingCode.parse(python.call("offer") as String)) }
        lift(98)
        val again = listOf(bluetooth, wifi.best(peer)!!)
        python.call("unpair_everywhere")
        waitFor("both links to end") { again.all { it.isClosed } }
        waitFor("the phone to forget") { store.peers().isEmpty() }
        assertNull(wifi.best(peer))
    }
}
