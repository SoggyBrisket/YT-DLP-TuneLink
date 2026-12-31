package tunelink.phone

import android.content.Context
import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import android.net.NetworkRequest
import java.io.IOException
import java.net.Socket
import java.util.concurrent.CopyOnWriteArraySet

/**
 * Sockets that use Wi-Fi even while Android prefers mobile data, as it does when the Wi-Fi has no
 * internet. [onJoined] is called when the phone joins a network where a PC may be.
 */
class WifiSockets(context: Context, private val onJoined: () -> Unit) {
    private val networks = CopyOnWriteArraySet<Network>()
    private val manager = context.getSystemService(ConnectivityManager::class.java)

    init {
        val request = NetworkRequest.Builder()
            .addTransportType(NetworkCapabilities.TRANSPORT_WIFI)
            .addTransportType(NetworkCapabilities.TRANSPORT_ETHERNET)
            .build()
        val changes = object : ConnectivityManager.NetworkCallback() {
            override fun onAvailable(network: Network) {
                networks += network
                onJoined()
            }

            override fun onLost(network: Network) {
                networks -= network
            }
        }
        manager.registerNetworkCallback(request, changes)
    }

    /**
     * Without Wi-Fi an ordinary one, which also reaches a PC on this phone's own hotspot. Also while a VPN
     * is on that doesn't let apps choose Wi-Fi themselves: Android refuses that with an IOException, and
     * then an ordinary socket gets through if the person excluded the home network in the VPN.
     */
    fun open(): Socket = try {
        networks.firstOrNull()?.socketFactory?.createSocket()
    } catch (_: IOException) {
        null
    } ?: Socket()

    fun isOnVpn(): Boolean =
        manager.getNetworkCapabilities(manager.activeNetwork)?.hasTransport(NetworkCapabilities.TRANSPORT_VPN) == true
}
