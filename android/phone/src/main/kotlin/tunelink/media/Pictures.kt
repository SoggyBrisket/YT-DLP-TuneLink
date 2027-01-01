package tunelink.media

import java.io.IOException
import java.io.InterruptedIOException
import java.net.ConnectException
import java.net.Inet4Address
import java.net.Inet6Address
import java.net.InetAddress
import java.net.InetSocketAddress
import java.net.Proxy
import java.net.SocketException
import java.net.UnknownHostException
import java.util.concurrent.TimeUnit
import javax.net.ssl.SSLException
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import okhttp3.Call
import okhttp3.Dispatcher
import okhttp3.Dns
import okhttp3.EventListener
import okhttp3.OkHttpClient
import okhttp3.Protocol
import okhttp3.Response

/** What became of the pictures asked for since the start. [problems] says how often each one happened. */
data class PictureReport(val loaded: Int = 0, val failed: Int = 0, val problems: Map<String, Int> = emptyMap())

/** Counts why pictures don't load, for Settings. It names only the site, never the picture. */
class PictureLog {
    private val now = MutableStateFlow(PictureReport())
    val report: StateFlow<PictureReport> = now.asStateFlow()

    fun loaded() = now.update { it.copy(loaded = it.loaded + 1) }

    fun failed(site: String, why: String) = now.update { noted(it, site, why).copy(failed = it.failed + 1) }

    /** The picture may still come, from the site's next address. */
    fun troubled(site: String, why: String) = now.update { noted(it, site, why) }

    private fun noted(report: PictureReport, site: String, why: String): PictureReport {
        val problem = "$site: $why"
        return report.copy(problems = report.problems + (problem to (report.problems[problem] ?: 0) + 1))
    }
}

/**
 * Asks for pictures in a way that a VPN can't hold up for long. A tunnel may take an address and never answer
 * from it, often an IPv6 one, and it may drop a connection without a word when it reconnects. OkHttp by itself
 * then waits 10 seconds for each address, and only five pictures of a site are asked for at once.
 */
fun pictureClient(
    log: PictureLog, addresses: (host: String) -> List<InetAddress> = Dns.SYSTEM::lookup, patienceMs: Long = 4_000,
): OkHttpClient = OkHttpClient.Builder()
    .dns(object : Dns {
        override fun lookup(hostname: String) = addresses(hostname).sortedBy { it !is Inet4Address }
    })
    .connectTimeout(patienceMs, TimeUnit.MILLISECONDS)
    .readTimeout(patienceMs * 2, TimeUnit.MILLISECONDS)
    .callTimeout(patienceMs * 4, TimeUnit.MILLISECONDS)
    .pingInterval(patienceMs, TimeUnit.MILLISECONDS) // finds a dead connection, so that the next picture gets a new one
    .dispatcher(Dispatcher().apply { maxRequestsPerHost = 16 })
    .eventListenerFactory { Watcher(log) }
    .build()

private class Watcher(private val log: PictureLog) : EventListener() {
    private var refusal: String? = null

    override fun connectFailed(call: Call, inetSocketAddress: InetSocketAddress, proxy: Proxy, protocol: Protocol?, ioe: IOException) {
        if (!call.isCanceled()) log.troubled(call.site, "${reason(ioe)} over ${family(inetSocketAddress.address)}")
    }

    override fun responseHeadersEnd(call: Call, response: Response) {
        val type = response.header("Content-Type")
        refusal = when {
            response.isRedirect || response.code == 304 -> null
            !response.isSuccessful -> "refused with code ${response.code}"
            type != null && !type.startsWith("image/") -> "sent something else than a picture"
            else -> null
        }
    }

    override fun callEnd(call: Call) = refusal?.let { log.failed(call.site, it) } ?: log.loaded()

    override fun callFailed(call: Call, ioe: IOException) {
        // The row was scrolled away. When the time is up, the call is cancelled as well.
        if (call.isCanceled() && ioe !is InterruptedIOException) return
        log.failed(call.site, reason(ioe))
    }

    private val Call.site get() = request().url.host
}

private fun family(address: InetAddress?) = if (address is Inet6Address) "IPv6" else "IPv4"

private fun reason(e: IOException) = when (e) {
    is UnknownHostException -> "address not found"
    is InterruptedIOException -> "no answer in time"
    is SSLException -> "no secure connection"
    is ConnectException, is SocketException -> "no connection"
    else -> "connection broke off"
}
