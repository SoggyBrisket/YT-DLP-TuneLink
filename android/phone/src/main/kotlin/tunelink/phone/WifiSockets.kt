package tunelink.phone

import android.content.Context
import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import android.net.NetworkRequest
import java.net.Socket
import java.util.concurrent.CopyOnWriteArraySet

/**
 * Sockets that use Wi-Fi even while Android prefers mobile data, as it does when the Wi-Fi has no
 * internet. [onJoined] is called when the phone joins a network where a PC may be.
 */
class WifiSockets(context: Context, private val onJoined: () -> Unit) {
    private val networks = CopyOnWriteArraySet<Network>()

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
        context.getSystemService(ConnectivityManager::class.java).registerNetworkCallback(request, changes)
    }

    /** Without Wi-Fi an ordinary one, which also reaches a PC on this phone's own hotspot. */
    fun open(): Socket = networks.firstOrNull()?.socketFactory?.createSocket() ?: Socket()
}
