package tunelink.android

import android.content.Context
import android.net.nsd.NsdManager
import android.net.nsd.NsdServiceInfo
import android.os.Build
import androidx.annotation.RequiresApi
import com.flyfishxu.kadb.Kadb
import com.flyfishxu.kadb.cert.KadbCert
import java.io.File
import java.io.IOException
import java.net.Inet4Address
import kotlinx.coroutines.channels.awaitClose
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.callbackFlow
import kotlinx.coroutines.runBlocking
import okio.source
import tunelink.watch.Debugged
import tunelink.watch.Debugging
import tunelink.watch.Spot

/** With Kadb, which speaks Android's debugging protocol. Its key stays in memory and is thrown away after each use. */
@RequiresApi(29) // the pairing needs Android's own TLS 1.3
class WirelessDebugging(context: Context) : Debugging {
    private val finder = context.getSystemService(NsdManager::class.java)

    override val pairing = look("_adb-tls-pairing._tcp")
    override val open = look("_adb-tls-connect._tcp")

    private fun look(type: String): Flow<List<Spot>> = callbackFlow {
        val search = Search { trySend(it) }
        finder.discoverServices(type, NsdManager.PROTOCOL_DNS_SD, search)
        awaitClose {
            try {
                finder.stopServiceDiscovery(search)
            } catch (_: IllegalArgumentException) {
                // It never started.
            }
        }
    }

    private inner class Search(private val onChange: (List<Spot>) -> Unit) : NsdManager.DiscoveryListener {
        private val found = LinkedHashMap<String, Spot>()
        private val waiting = ArrayDeque<NsdServiceInfo>()
        private var isAsking = false

        /** Android only answers for one at a time. */
        @Suppress("DEPRECATION")
        private fun askNext() {
            if (isAsking) return
            val next = waiting.removeFirstOrNull() ?: return
            isAsking = true
            finder.resolveService(next, object : NsdManager.ResolveListener {
                override fun onServiceResolved(info: NsdServiceInfo) = answered(info)
                override fun onResolveFailed(info: NsdServiceInfo, error: Int) = answered(null)
            })
        }

        @Synchronized
        private fun answered(info: NsdServiceInfo?) {
            @Suppress("DEPRECATION")
            val host = if (Build.VERSION.SDK_INT >= 34) info?.hostAddresses?.firstOrNull { it is Inet4Address } else info?.host
            if (info != null && host is Inet4Address) {
                found[info.serviceName] = Spot(host.hostAddress!!, info.port)
                onChange(found.values.toList())
            }
            isAsking = false
            askNext()
        }

        @Synchronized
        override fun onServiceFound(info: NsdServiceInfo) {
            waiting += info
            askNext()
        }

        @Synchronized
        override fun onServiceLost(info: NsdServiceInfo) {
            found -= info.serviceName
            onChange(found.values.toList())
        }

        override fun onDiscoveryStarted(type: String) = Unit
        override fun onDiscoveryStopped(type: String) = Unit
        override fun onStartDiscoveryFailed(type: String, error: Int) = Unit
        override fun onStopDiscoveryFailed(type: String, error: Int) = Unit
    }

    override fun pair(at: Spot, code: String) = asIo { runBlocking { Kadb.pair(at.host, at.port, code, "TuneLink") } }

    override fun connect(to: Spot): Debugged = asIo { Connection(Kadb.create(to.host, to.port, connectTimeout = 10_000, socketTimeout = 180_000)) }

    private class Connection(private val adb: Kadb) : Debugged {
        override val isWatch get() = asIo { "watch" in adb.shell("getprop ro.build.characteristics").output }

        override fun install(app: File): String? = asIo {
            val said = app.source().use { source ->
                adb.execCmd("package", "install", "-r", "-S", app.length().toString()).use {
                    it.sink.writeAll(source)
                    it.sink.flush()
                    it.source.readUtf8().trim()
                }
            }
            if (said.startsWith("Success")) null else said.substringAfter('[').substringBeforeLast(']').take(200)
        }

        override fun finish() {
            try {
                asIo {
                    adb.shell("am start -n app.tunelink/tunelink.watch.android.WatchActivity")
                    adb.shell("settings put global adb_wifi_enabled 0")
                }
            } catch (_: IOException) {
                // The last one ends the connection, often before its answer.
            }
        }

        override fun close() = adb.close()
    }

    override fun forget() = KadbCert.clear()
}

/** Kadb also throws other exceptions if the other side breaks off or refuses. */
private inline fun <T> asIo(work: () -> T): T = try {
    work()
} catch (e: IOException) {
    throw e
} catch (e: RuntimeException) {
    throw IOException(e)
}
