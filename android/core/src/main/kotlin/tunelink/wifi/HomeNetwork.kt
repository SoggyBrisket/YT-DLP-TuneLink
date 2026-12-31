package tunelink.wifi

import java.io.IOException
import java.net.InetAddress
import java.net.InetSocketAddress
import java.net.Socket
import tunelink.link.ByteStream

/** Reaches a PC without Bluetooth at an address from its pairing code, like `192.168.1.20:47800`. */
class HomeNetwork(
    private val newSocket: () -> Socket = ::Socket,
    /** A VPN is on, which can keep this phone from the home network. */
    val isOnVpn: () -> Boolean = { false },
) {
    /** Blocks for a few seconds at most. Throws IOException if nobody answers there. */
    fun dial(address: String): ByteStream {
        val there = homeAddress(address) ?: throw IOException("not an address on a home network")
        return networkStream(newSocket()) { connect(there, CONNECT_MILLIS) }
    }

    private companion object {
        const val CONNECT_MILLIS = 3_000
    }
}

/** Null unless this is a port on an IPv4 address in 10/8, 172.16/12 or 192.168/16. Never asks DNS. */
fun homeAddress(text: String): InetSocketAddress? {
    val parts = ADDRESS.matchEntire(text)?.groupValues ?: return null
    val bytes = parts[1].split('.').map { it.toInt() }
    val port = parts[2].toInt()
    if (bytes.any { it > 255 } || port !in 1024..65535) return null
    val host = InetAddress.getByAddress(ByteArray(4) { bytes[it].toByte() })
    return if (host.isSiteLocalAddress) InetSocketAddress(host, port) else null
}

private val ADDRESS = Regex("""([0-9]{1,3}(?:\.[0-9]{1,3}){3}):([0-9]{4,5})""")

/** Closes the socket if [prepare] or anything else fails. */
fun networkStream(socket: Socket, prepare: Socket.() -> Unit = {}): ByteStream = try {
    socket.prepare()
    socket.tcpNoDelay = true // or every range of a copy waits about 40 ms
    ByteStream(socket.getInputStream(), socket.getOutputStream(), isNetwork = true, socket::close)
} catch (e: IOException) {
    socket.close()
    throw e
}
