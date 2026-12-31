package tunelink.phone

import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.PackageInstaller
import android.content.pm.PackageInstaller.SessionParams
import android.net.Uri
import android.provider.Settings
import java.io.File
import java.io.IOException
import java.util.concurrent.atomic.AtomicReference
import tunelink.update.Installer

/**
 * Installs a newer version of this app through Android's own installer. [answer] is the app's receiver for
 * what Android says about it, which passes it on to [answered].
 */
class PackageUpdater(
    private val context: Context,
    private val answer: Intent,
    /** Sets what only newer Android versions know. */
    private val prepare: (SessionParams) -> Unit,
    private val pendingFlags: Int,
    /** Shows Android's question, once the app is in sight. */
    private val show: (Intent) -> Unit,
    /** Gets the reason if Android refused an update that another run of the app asked for. */
    private val refused: (String?) -> Unit,
) : Installer {
    private val waiting = AtomicReference<(String?) -> Unit>()
    @Volatile private var isAsking = false
    @Volatile private var current = 0

    override val isAllowed: Boolean get() = context.packageManager.canRequestPackageInstalls()

    override fun askToAllow() {
        val page = Uri.fromParts("package", context.packageName, null)
        show(Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES, page))
    }

    override fun install(file: File, onEnd: (String?) -> Unit) {
        val installer = context.packageManager.packageInstaller
        val params = SessionParams(SessionParams.MODE_FULL_INSTALL)
        params.setAppPackageName(context.packageName) // Android refuses any other app
        params.setSize(file.length())
        prepare(params)
        try {
            // Not "old.sessionId": Kotlin would read the field, which real devices don't give to apps, and the app crashes.
            @Suppress("UsePropertyAccessSyntax")
            for (old in installer.mySessions) installer.abandonSession(old.getSessionId())
            val id = installer.createSession(params)
            installer.openSession(id).use { session ->
                session.openWrite("TuneLink.apk", 0, file.length()).use { out ->
                    file.inputStream().use { it.copyTo(out) }
                    session.fsync(out)
                }
                current = id
                waiting.set(onEnd)
                session.commit(PendingIntent.getBroadcast(context, 0, answer, pendingFlags).intentSender)
            }
        } catch (e: SecurityException) {
            throw IOException(e)
        } catch (e: IllegalStateException) {
            throw IOException(e)
        }
    }

    fun answered(intent: Intent, question: Intent?) {
        // An earlier try, which the current one ended.
        if (current != 0 && intent.getIntExtra(PackageInstaller.EXTRA_SESSION_ID, current) != current) return
        val status = intent.getIntExtra(PackageInstaller.EXTRA_STATUS, PackageInstaller.STATUS_FAILURE)
        if (status == PackageInstaller.STATUS_PENDING_USER_ACTION) {
            isAsking = question != null
            if (question != null) return show(question.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
        }
        isAsking = false
        val end = waiting.getAndSet(null) ?: refused
        end(
            when (status) {
                PackageInstaller.STATUS_SUCCESS, PackageInstaller.STATUS_FAILURE_ABORTED -> null
                PackageInstaller.STATUS_FAILURE_STORAGE -> "There isn't enough free space on this phone."
                PackageInstaller.STATUS_FAILURE_BLOCKED -> "This phone blocked the update."
                else -> "Android refused the update. Your app and your library are unchanged." + reason(intent)
            },
        )
    }

    /** Android's own words, so that the person can pass them on: "INSTALL_FAILED_…: …". */
    private fun reason(intent: Intent): String {
        val words = intent.getStringExtra(PackageInstaller.EXTRA_STATUS_MESSAGE)?.trim().orEmpty()
        return if (words.isEmpty()) "" else " (${words.take(100)})"
    }

    /**
     * Call it when the app has been in sight for [UNANSWERED], with nothing over it. Android says nothing if its
     * question ended up behind the app, which would wait for ever. It doesn't stop an install that still runs.
     */
    fun giveUpAsking() {
        if (!isAsking) return
        isAsking = false
        waiting.getAndSet(null)?.invoke(null)
    }

    companion object {
        /** Milliseconds, longer than Android needs to begin after a yes. */
        const val UNANSWERED = 8_000L
    }
}
