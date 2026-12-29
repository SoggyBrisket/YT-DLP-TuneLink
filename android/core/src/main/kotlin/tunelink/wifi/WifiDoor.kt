package tunelink.wifi

import java.io.IOException
import java.net.InetAddress
import java.net.ServerSocket
import java.net.Socket
import java.util.concurrent.CountDownLatch
import java.util.concurrent.Semaphore
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import kotlin.concurrent.thread
import tunelink.core.Peer
import tunelink.link.ByteStream
import tunelink.link.HandshakeFailed
import tunelink.link.LinkConnector
import tunelink.link.LinkSession

/**
 * A listening port for one paired device, for a short time. It closes when that device has come in or
 * when the time is up, whichever is first. Anyone else on the network can knock, so failed and replayed
 * attempts change nothing: they don't close the door and don't keep it open.
 */
internal class WifiDoor(
    addresses: List<InetAddress>,
    val peer: Peer,
    private val connector: LinkConnector,
    openMillis: Long = 30_000,
    /** Gets the finished link, not started yet. Runs on a thread of the door. */
    private val onEntered: (LinkSession) -> Unit,
) {
    private val used = AtomicBoolean()
    private val shut = CountDownLatch(1)
    private val checking = Semaphore(MAX_CHECKING)
    private val checked = HashSet<ByteStream>()
    private var aborted = false
    private val listening = ArrayList<ServerSocket>()

    val port: Int
    val hosts: List<String>
    val isOpen: Boolean get() = shut.count > 0

    init {
        require(addresses.isNotEmpty()) { "no Wi-Fi address" }
        try {
            listening += ServerSocket(0, MAX_CHECKING, addresses.first())
        } catch (e: IOException) {
            throw IOException("can't listen on Wi-Fi", e)
        }
        port = listening.first().localPort
        for (address in addresses.drop(1)) {
            try {
                listening += ServerSocket(port, MAX_CHECKING, address)
            } catch (_: IOException) {
                // Another app has this port there, or the address is gone. The others will do.
            }
        }
        hosts = listening.map { it.inetAddress.hostAddress!! }
        for (socket in listening) thread(name = "wifi-door", isDaemon = true) { listen(socket) }
        thread(name = "wifi-door-timer", isDaemon = true) {
            shut.await(openMillis, TimeUnit.MILLISECONDS)
            stopListening()
        }
    }

    /** Ends everything, also attempts that are still being checked. */
    fun close() {
        stopListening()
        synchronized(checked) {
            aborted = true
            checked.toList()
        }.forEach { it.close() }
    }

    private fun stopListening() {
        shut.countDown()
        listening.forEach { it.close() }
    }

    private fun listen(server: ServerSocket) {
        while (isOpen) {
            val socket = try {
                server.accept()
            } catch (_: IOException) {
                break
            }
            if (!checking.tryAcquire()) {
                socket.close()
                continue
            }
            thread(name = "wifi-check", isDaemon = true) {
                try {
                    check(socket)
                } finally {
                    checking.release()
                }
            }
        }
    }

    private fun check(socket: Socket) {
        val stream = try {
            socket.tcpNoDelay = true // or every range of a copy waits about 40 ms
            ByteStream(socket.getInputStream(), socket.getOutputStream(), socket::close)
        } catch (_: IOException) {
            socket.close()
            return
        }
        val wanted = synchronized(checked) { !aborted && checked.add(stream) }
        if (!wanted) return stream.close()
        var proven = false
        try {
            val session = connector.answer(stream, peer) {
                used.compareAndSet(false, true).also { proven = it }
            }
            synchronized(checked) { checked -= stream }
            close() // the others were not the device, or are too late
            onEntered(session)
        } catch (_: HandshakeFailed) {
            // The door stays as it was, unless it was the device and the link broke right after.
            if (proven) close()
        } finally {
            synchronized(checked) { checked -= stream }
        }
    }

    private companion object {
        const val MAX_CHECKING = 4
    }
}
