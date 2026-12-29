package tunelink.wifi

import java.io.ByteArrayOutputStream
import java.io.File
import java.io.IOException
import java.io.OutputStream
import java.net.InetAddress
import java.net.Socket
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit
import org.junit.jupiter.api.AfterEach
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertFalse
import org.junit.jupiter.api.Assertions.assertNotNull
import org.junit.jupiter.api.Assertions.assertNull
import org.junit.jupiter.api.Assertions.assertThrows
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test
import org.junit.jupiter.api.io.TempDir
import tunelink.TestDatabase
import tunelink.core.AudioFolder
import tunelink.core.Peer
import tunelink.core.Store
import tunelink.link.ByteStream
import tunelink.link.HandshakeFailed
import tunelink.link.Identity
import tunelink.link.LinkConnector
import tunelink.link.LinkSession
import tunelink.link.SecureChannel
import tunelink.waitFor

/** The door's rules in docs/protocol.md, with this code also playing the PC. */
class WifiDoorTest {
    @TempDir lateinit var folder: File
    private val here = InetAddress.getByName("127.0.0.1")
    private val phone = Identity.generate()
    private val pc = Identity.generate()
    private val store = Store(TestDatabase())
    private val pcStore = Store(TestDatabase())
    private val asPc = Peer(pc.publicKey, "pc", "PC", 0)
    private val asPhone = Peer(phone.publicKey, "phone", "Phone", 0)
    private val entered = LinkedBlockingQueue<LinkSession>()
    private val doors = ArrayList<WifiDoor>()

    @AfterEach
    fun stop() {
        doors.forEach { it.close() }
        entered.forEach { it.close() }
    }

    private fun connector(me: Identity, store: Store) =
        LinkConnector(me, store, AudioFolder(File(folder, "audio"), store), "x")

    private fun open(millis: Long = 10_000, addresses: List<InetAddress> = listOf(here)): WifiDoor {
        store.addPeer(asPc)
        return WifiDoor(addresses, asPc, connector(phone, store), millis, entered::put).also { doors += it }
    }

    private fun knock(door: WifiDoor) = Socket(here, door.port).apply { soTimeout = 3000 }

    private fun Socket.stream(copy: OutputStream? = null): ByteStream {
        val out = getOutputStream()
        val tee = object : OutputStream() {
            override fun write(b: Int) = out.write(b)
            override fun write(b: ByteArray) {
                copy?.write(b)
                out.write(b)
            }
        }
        return ByteStream(getInputStream(), tee, ::close)
    }

    private fun enter(door: WifiDoor, me: Identity = pc, copy: OutputStream? = null) =
        connector(me, pcStore).reconnect(knock(door).stream(copy), asPhone)

    /** What the phone sent before it hung up. */
    private fun Socket.rest(): Int = try {
        getInputStream().readAllBytes().size
    } catch (_: java.net.SocketException) {
        0 // hung up without reading everything
    }

    private fun assertShut(door: WifiDoor) {
        assertFalse(door.isOpen)
        waitFor("the port to close") { runCatching { Socket(here, door.port).close() }.isFailure }
    }

    @Test
    fun `the invited device gets in, once, and the door closes`() {
        val door = open()
        val waiting = knock(door)
        enter(door).use { assertNotNull(entered.poll(3, TimeUnit.SECONDS)) }
        assertShut(door)
        assertEquals(0, waiting.rest()) // the others are cut off
    }

    @Test
    fun `it closes when its time is up, and failed attempts don't extend it`() {
        val start = System.nanoTime()
        val door = open(1000)
        while (door.isOpen) {
            try {
                knock(door).use {
                    it.getOutputStream().write("GET / HTTP/1.1".toByteArray())
                    it.rest()
                }
            } catch (_: IOException) {
                // It may close at any moment here.
            }
            check(System.nanoTime() - start < 3_000_000_000) { "the door is still open" }
        }
        assertTrue(System.nanoTime() - start >= 1_000_000_000)
        assertShut(door)
        assertNull(entered.poll())
    }

    @Test
    fun `strangers learn nothing and don't use it up`() {
        val door = open()
        assertThrows(HandshakeFailed::class.java) { enter(door, me = Identity.generate()) }
        for (knock in listOf(
            "TL\u0001R".toByteArray() + byteArrayOf(0, 96) + ByteArray(96) { 7 }, // not a real handshake
            "TL\u0001P".toByteArray() + ByteArray(8) + byteArrayOf(0, 96) + ByteArray(96), // pairing
            "TL\u0002R".toByteArray() + ByteArray(98),
            "TL\u0001R".toByteArray() + byteArrayOf(0, 0),
        )) {
            knock(door).use {
                it.getOutputStream().write(knock)
                assertEquals(0, it.rest())
            }
        }
        assertTrue(door.isOpen)
        enter(door).use { assertNotNull(entered.poll(3, TimeUnit.SECONDS)) }
    }

    @Test
    fun `a replay changes nothing and doesn't use it up`() {
        val sent = ByteArrayOutputStream()
        enter(open(), copy = sent).close()
        entered.poll(3, TimeUnit.SECONDS)!!.close()
        val peers = store.peers()

        val door = open()
        val again = knock(door)
        again.getOutputStream().write(sent.toByteArray()) // the handshake, the hello and all
        assertEquals(2 + 48, again.rest()) // the answer to a valid first message, and then nothing
        assertTrue(door.isOpen)
        assertNull(entered.poll())
        assertEquals(peers, store.peers())
        enter(door).use { assertNotNull(entered.poll(3, TimeUnit.SECONDS)) }
    }

    @Test
    fun `the handshake alone is not enough`() {
        val door = open()
        val channel = SecureChannel.reconnect(knock(door).stream(), pc, phone.publicKey)
        Thread.sleep(300)
        assertTrue(door.isOpen)
        assertNull(entered.poll())
        channel.close()
    }

    @Test
    fun `a device that was unpaired meanwhile stays out`() {
        val door = open()
        store.removePeer(asPc)
        assertThrows(HandshakeFailed::class.java) { enter(door) }
        assertNull(entered.poll())
    }

    @Test
    fun `only four are checked at once, and room comes back`() {
        val door = open()
        val idle = List(4) { knock(door) }
        Thread.sleep(200)
        knock(door).use { assertEquals(0, it.rest()) }
        idle[0].close()
        Thread.sleep(200)
        enter(door).use { assertNotNull(entered.poll(3, TimeUnit.SECONDS)) }
    }

    @Test
    fun `closing the door cuts off whoever is being checked`() {
        val door = open()
        val waiting = knock(door)
        Thread.sleep(100)
        door.close()
        assertEquals(0, waiting.rest())
        assertShut(door)
    }

    @Test
    fun `it listens on the given addresses only`() {
        val other = InetAddress.getByName("127.0.0.2")
        val door = open(addresses = listOf(here, other))
        assertEquals(listOf("127.0.0.1", "127.0.0.2"), door.hosts)
        Socket(other, door.port).close()
        assertTrue(runCatching { Socket(InetAddress.getByName("127.0.0.3"), door.port).close() }.isFailure)
        assertTrue(door.port >= 1024)
    }

    @Test
    fun `mobile data and VPN connections don't count as Wi-Fi`() {
        for (name in listOf("wlan0", "wlan1", "ap0", "swlan0", "softap0", "ap_br_wlan0")) {
            assertTrue(WIFI_NAMES.matches(name), name)
        }
        for (name in listOf("rmnet0", "rmnet_data1", "tun0", "lo", "ccmni0", "p2p0", "bt-pan", "eth0")) {
            assertFalse(WIFI_NAMES.matches(name), name)
        }
    }
}
