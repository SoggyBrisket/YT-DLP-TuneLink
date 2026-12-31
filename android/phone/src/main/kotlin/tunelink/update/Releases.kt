package tunelink.update

import java.io.File
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URI
import java.net.URL
import java.net.URLConnection
import java.security.MessageDigest
import kotlin.coroutines.coroutineContext
import kotlinx.coroutines.ensureActive
import tunelink.core.Json

/** Where the app's code and its releases are. */
const val SOURCE = "https://github.com/SoggyBrisket/YT-DLP-TuneLink"

/** A version that this phone can install. [sha256] is what GitHub measured, if it says so. */
data class Release(val version: String, val bytes: Long, val sha256: String?)

/** Compares by number, so that 0.10.0 is newer than 0.9.1. Null for anything that isn't a version. */
internal fun numbers(version: String): List<Int>? =
    if (VERSION.matches(version)) version.split('.').map(String::toInt) else null

fun isNewer(version: String, than: String): Boolean {
    val a = numbers(version) ?: return false
    val b = numbers(than) ?: return false
    for (i in 0 until maxOf(a.size, b.size)) {
        val difference = a.getOrElse(i) { 0 }.compareTo(b.getOrElse(i) { 0 })
        if (difference != 0) return difference > 0
    }
    return false
}

/** What the files on GitHub are called, without the version. */
const val PHONE_APP = "TuneLink"
const val WATCH_APP = "TuneLink-watch"

/** The highest finished version that has the app called [name]. Other releases are passed over. */
internal fun newest(json: String, name: String = PHONE_APP): Release? {
    val releases = Json.parse(json) as? List<*> ?: throw IllegalArgumentException("not a list of releases")
    return releases.mapNotNull { release(it, name) }.reduceOrNull { best, r -> if (isNewer(r.version, best.version)) r else best }
}

private fun release(value: Any?, name: String): Release? {
    val r = value as? Map<*, *> ?: return null
    if (r["draft"] != false || r["prerelease"] != false) return null
    val version = (r["tag_name"] as? String)?.removePrefix("v")?.takeIf { numbers(it) != null } ?: return null
    val file = (r["assets"] as? List<*>)?.firstNotNullOfOrNull { a ->
        (a as? Map<*, *>)?.takeIf { it["name"] == fileName(name, version) && it["state"] == "uploaded" }
    } ?: return null
    val bytes = (file["size"] as? Long)?.takeIf { it in 1..MAX_APP } ?: return null
    val sha256 = (file["digest"] as? String)?.removePrefix("sha256:")?.takeIf(SHA256::matches)
    return Release(version, bytes, sha256)
}

private fun fileName(name: String, version: String) = "$name-$version.apk"

/** Chooses the network for a whole app. It may fetch a second time, over another one, after an [IOException]. */
fun interface Road {
    suspend fun travel(fetch: suspend (connect: (URL) -> URLConnection) -> Unit)
}

/** Asks GitHub. The addresses are made here, never taken from an answer. */
class Releases(
    private val list: String = "https://api.github.com/repos/SoggyBrisket/YT-DLP-TuneLink/releases?per_page=30",
    private val files: String = "$SOURCE/releases/download",
    /** [PHONE_APP] or [WATCH_APP]. */
    private val name: String = PHONE_APP,
    private val road: Road = Road { fetch -> fetch(URL::openConnection) },
) {
    /** Blocks. */
    fun newest(): Release? = open(list) { connection ->
        val out = java.io.ByteArrayOutputStream()
        connection.inputStream.use { input ->
            val buffer = ByteArray(16_384)
            while (true) {
                val n = input.read(buffer)
                if (n < 0) break
                out.write(buffer, 0, n)
                if (out.size() > MAX_LIST) throw IOException("the list of releases is too long")
            }
        }
        try {
            newest(out.toString("UTF-8"), name)
        } catch (e: IllegalArgumentException) {
            throw IOException("GitHub's answer makes no sense", e)
        }
    }

    /** Blocks. Leaves nothing behind unless the whole file arrived as GitHub described it. */
    suspend fun download(release: Release, to: File, onProgress: (Long) -> Unit) =
        road.travel { connect -> fetch(release, to, connect, onProgress) }

    private suspend fun fetch(release: Release, to: File, connect: (URL) -> URLConnection, onProgress: (Long) -> Unit) {
        val context = coroutineContext
        val hash = MessageDigest.getInstance("SHA-256")
        var isDone = false
        try {
            open("$files/v${release.version}/${fileName(name, release.version)}", connect) { connection ->
                var total = 0L
                connection.inputStream.use { input ->
                    to.outputStream().use { out ->
                        val buffer = ByteArray(65_536)
                        while (true) {
                            context.ensureActive()
                            val n = input.read(buffer)
                            if (n < 0) break
                            total += n
                            if (total > release.bytes) break
                            hash.update(buffer, 0, n)
                            out.write(buffer, 0, n)
                            onProgress(total)
                        }
                    }
                }
                val sha256 = hash.digest().joinToString("") { "%02x".format(it) }
                if (total != release.bytes || release.sha256 != null && release.sha256 != sha256) {
                    throw IOException("the download is damaged")
                }
            }
            isDone = true
        } finally {
            if (!isDone) to.delete()
        }
    }

    private inline fun <T> open(address: String, connect: (URL) -> URLConnection = URL::openConnection, use: (HttpURLConnection) -> T): T {
        val connection = connect(URI(address).toURL()) as HttpURLConnection // follows redirects, but not out of https
        try {
            connection.connectTimeout = 15_000
            connection.readTimeout = 30_000
            connection.setRequestProperty("User-Agent", "TuneLink")
            if (connection.responseCode != 200) throw IOException("GitHub answered ${connection.responseCode}")
            return use(connection)
        } finally {
            connection.disconnect()
        }
    }
}

private val VERSION = Regex("[0-9]{1,6}(\\.[0-9]{1,6}){1,3}")
private val SHA256 = Regex("[0-9a-f]{64}")
private const val MAX_APP = 300_000_000L
private const val MAX_LIST = 4_000_000
