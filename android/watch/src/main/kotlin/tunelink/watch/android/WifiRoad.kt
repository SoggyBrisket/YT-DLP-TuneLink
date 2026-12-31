package tunelink.watch.android

import android.content.Context
import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import android.net.NetworkRequest
import android.util.Log
import java.io.IOException
import java.net.URL
import java.net.URLConnection
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.withTimeoutOrNull
import tunelink.update.Road

/**
 * The watch's own Wi-Fi. While a phone is near, Wear OS leaves Wi-Fi off and sends everything over Bluetooth
 * through the phone, which is slow, unless an app asks for Wi-Fi. Without one that works it is Bluetooth after all.
 */
class WifiRoad(context: Context) : Road {
    private val manager = context.getSystemService(ConnectivityManager::class.java)

    override suspend fun travel(fetch: suspend (connect: (URL) -> URLConnection) -> Unit) {
        val found = CompletableDeferred<Network?>()
        val callback = object : ConnectivityManager.NetworkCallback() {
            override fun onAvailable(network: Network) { found.complete(network) }
            override fun onUnavailable() { found.complete(null) }
        }
        val request = NetworkRequest.Builder().addTransportType(NetworkCapabilities.TRANSPORT_WIFI)
            .addCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET).build()
        manager.requestNetwork(request, callback, WAIT)
        try {
            val wifi = withTimeoutOrNull(WAIT + 2_000L) { found.await() }
            Log.i(TAG, if (wifi != null) "the update comes over Wi-Fi" else "no Wi-Fi for the update")
            if (wifi != null) return fetch(wifi::openConnection)
        } catch (e: IOException) {
            Log.i(TAG, "the update didn't come over Wi-Fi: ${e.javaClass.simpleName}")
        } finally {
            manager.unregisterNetworkCallback(callback) // Wi-Fi may sleep again
        }
        fetch(URL::openConnection)
    }

    private companion object {
        const val TAG = "TuneLink"
        const val WAIT = 15_000
    }
}
