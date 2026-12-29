package tunelink.android

import android.content.Context
import com.yausername.youtubedl_android.YoutubeDL
import com.yausername.youtubedl_android.YoutubeDLException
import java.io.File
import java.io.IOException
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit
import java.util.zip.ZipInputStream
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.withContext
import tunelink.media.Helper
import tunelink.phone.SecretFile

/**
 * Runs the helper with the Python that youtubedl-android brings. That library only starts yt-dlp
 * itself, so this repeats how it does that (version 0.18.1): the folders and the environment.
 */
class PythonRuntime(private val context: Context) {
    private val secrets = mapOf(
        "sign_in" to SecretFile(File(context.noBackupFilesDir, "youtube"), "tunelink-youtube"),
        "pages" to SecretFile(File(context.noBackupFilesDir, "youtube-pages"), "tunelink-youtube-pages"),
    )
    // Encrypting megabytes of pages takes a moment, and the helper's answers must not wait for it.
    private val keeper = Executors.newSingleThreadExecutor()
    private val preferences = context.getSharedPreferences("python", Context.MODE_PRIVATE)

    val helper = Helper(::launch, ::settings) { name, value -> keeper.execute { secrets.getValue(name).write(value) } }

    private val root = File(context.noBackupFilesDir, YoutubeDL.baseName)
    private val ytdlp = File(File(root, YoutubeDL.ytdlpDirName), YoutubeDL.ytdlpBin)
    private val programs = File(context.applicationInfo.nativeLibraryDir)
    private val python = File(programs, "libpython.so")

    private fun settings(): Map<String, Any?> {
        keeper.submit {}.get() // what the last helper wanted to keep comes first
        return buildMap {
            put("ytdlp", listOf(python.path, ytdlp.path, "--js-runtimes", "quickjs:$programs/libqjs.so"))
            for ((name, file) in secrets) {
                val saved = file.read()
                put(name, saved)
                put("${name}_lost", saved == null && file.exists)
            }
        }
    }

    @Synchronized
    private fun launch(): Process {
        try {
            YoutubeDL.init(context)
        } catch (e: YoutubeDLException) {
            throw IOException(e)
        }
        // The one that came with the app is old by now, and YouTube changes often.
        if (preferences.getLong(CHECKED, 0) == 0L) update()
        val own = unpack()
        val home = File(root, "packages/python/usr")
        return ProcessBuilder(python.path, File(own, "phone_helper.py").path).directory(own).apply {
            environment().apply {
                put("PYTHONHOME", home.path)
                put("PYTHONPATH", "$own:$ytdlp")
                put("PYTHONDONTWRITEBYTECODE", "1")
                put("PYTHONUTF8", "1")
                put("LD_LIBRARY_PATH", "$home/lib")
                put("SSL_CERT_FILE", "$home/etc/tls/cert.pem")
                put("PATH", "${System.getenv("PATH")}:$programs")
                put("HOME", context.noBackupFilesDir.path)
                put("TMPDIR", context.cacheDir.path)
            }
        }.start()
    }

    /** Unpacks our Python once for each version of the app. */
    private fun unpack(): File {
        val installed = context.packageManager.getPackageInfo(context.packageName, 0).lastUpdateTime
        val folder = File(context.noBackupFilesDir, "helper-$installed")
        if (folder.isDirectory) return folder
        context.noBackupFilesDir.listFiles { f -> f.name.startsWith("helper-") }?.forEach { it.deleteRecursively() }
        val new = File(context.noBackupFilesDir, "helper-new")
        ZipInputStream(context.assets.open("python.zip").buffered()).use { zip ->
            generateSequence { zip.nextEntry }.forEach { entry ->
                val file = File(new, entry.name)
                file.parentFile!!.mkdirs()
                file.outputStream().use { zip.copyTo(it) }
            }
        }
        if (!new.renameTo(folder)) throw IOException("could not unpack the helper")
        return folder
    }

    /** Looks for a newer yt-dlp now and then, for as long as the app runs. */
    suspend fun keepCurrent() {
        while (true) {
            val due = preferences.getLong(CHECKED, 0) + TimeUnit.HOURS.toMillis(12)
            if (preferences.getLong(CHECKED, 0) != 0L && System.currentTimeMillis() > due) {
                if (withContext(Dispatchers.IO) { update() }) helper.renew()
            }
            delay(TimeUnit.HOURS.toMillis(1))
        }
    }

    /** True if there is a new one. Without internet, the old one stays and it is tried again. */
    @Synchronized
    private fun update(): Boolean = try {
        YoutubeDL.init(context)
        val status = YoutubeDL.updateYoutubeDL(context, YoutubeDL.UpdateChannel.STABLE)
        preferences.edit().putLong(CHECKED, System.currentTimeMillis()).apply()
        status == YoutubeDL.UpdateStatus.DONE
    } catch (_: YoutubeDLException) {
        false
    }

    private companion object {
        const val CHECKED = "checked"
    }
}
