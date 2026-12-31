package tunelink.update

import java.io.File
import java.io.IOException
import java.util.concurrent.TimeUnit
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import tunelink.Settings

/** Android's side of installing. */
interface Installer {
    /** Whether the person allowed this app to install updates. */
    val isAllowed: Boolean

    /** Opens the page of Android's settings where that is allowed. */
    fun askToAllow()

    /**
     * Hands the file to Android, which checks that it is this app, newer and signed with the same key.
     * If it installs it, it ends the app. Otherwise [onEnd] gets the reason, or null if the person said no.
     */
    fun install(file: File, onEnd: (String?) -> Unit)
}

enum class Step { NONE, CHECKING, DOWNLOADING, INSTALLING }

data class UpdateView(
    /** Newer than this app, or null. */
    val found: Release? = null,
    val step: Step = Step.NONE,
    val bytes: Long = 0,
    /** What went wrong, for the person. */
    val problem: String? = null,
    /** Asked GitHub by hand just now, and there was nothing. */
    val isNewest: Boolean = false,
)

/** Finds newer versions of the app and installs them, but only once the person says so. */
class Updates(
    private val scope: CoroutineScope,
    private val settings: Settings,
    private val version: String,
    private val releases: Releases,
    private val installer: Installer,
    private val folder: File,
    private val clock: () -> Long = System::currentTimeMillis,
) {
    private val now = MutableStateFlow(UpdateView(found = remembered()))
    val view: StateFlow<UpdateView> = now.asStateFlow()

    private var job: Job? = null
    @Volatile private var attempt = 0

    /** Looks now if the last time is long ago, and then again for as long as the app runs. */
    fun start() {
        scope.launch(Dispatchers.IO) {
            folder.deleteRecursively() // what an earlier update left
            while (true) {
                if (settings.lookForUpdates.state.value && isDue()) check(byHand = false)
                delay(TimeUnit.MINUTES.toMillis(30))
            }
        }
    }

    private fun isDue(): Boolean {
        val last = settings.updateChecked.state.value
        val time = clock()
        return last > time || time - last >= EVERY // a clock that was wrong must not stop it for ever
    }

    /** The button. */
    fun checkNow() {
        scope.launch(Dispatchers.IO) { check(byHand = true) }
    }

    private fun check(byHand: Boolean) {
        if (!enter(Step.CHECKING)) return
        try {
            val found = ask()
            now.value = UpdateView(found, isNewest = byHand && found == null)
        } catch (_: IOException) {
            // By itself it just tries again later.
            now.update { it.copy(step = Step.NONE, problem = if (byHand) NO_ANSWER else null) }
        }
    }

    /** Asks GitHub and remembers the answer. Null if nothing is newer than this app. */
    private fun ask(): Release? {
        val newest = releases.newest()
        settings.updateChecked.set(clock())
        val found = newest?.takeIf { isNewer(it.version, version) }
        settings.updateFound.set(found?.let { "${it.version} ${it.bytes} ${it.sha256.orEmpty()}" }.orEmpty())
        return found
    }

    /** Downloads the newest version and installs it. Asks GitHub again first, because what was found may be hours old. */
    fun install() {
        val known = now.value.found ?: return
        if (!installer.isAllowed) {
            now.update { it.copy(problem = NOT_ALLOWED) }
            return installer.askToAllow()
        }
        if (!enter(Step.CHECKING)) return
        val mine = ++attempt
        job = scope.launch(Dispatchers.IO) {
            val file = File(folder, "TuneLink.apk")
            try {
                val release = try {
                    ask()
                } catch (_: IOException) {
                    known // no answer, but this one is newer than what runs now
                }
                if (release == null) {
                    now.value = UpdateView(isNewest = true)
                    return@launch
                }
                now.update { it.copy(found = release, step = Step.DOWNLOADING) }
                folder.mkdirs()
                releases.download(release, file) { n -> now.update { it.copy(bytes = n) } }
                val since = clock()
                now.update { it.copy(step = Step.INSTALLING) }
                withContext(Dispatchers.IO) { installer.install(file) { if (attempt == mine) ended(it) else refused(it) } }
                endIfSilent(mine, since)
            } catch (e: CancellationException) {
                ended(null)
                throw e
            } catch (_: IOException) {
                ended(NO_DOWNLOAD)
            }
        }
    }

    /**
     * Android doesn't always say how it went, and the app would then show "Installing" until its process ends, which on a
     * watch isn't when it is closed. By the clock, because a delay stands still while the device sleeps. An install that
     * still runs goes on.
     */
    private suspend fun endIfSilent(mine: Int, since: Long) {
        while (attempt == mine && now.value.step == Step.INSTALLING) {
            if (clock() - since >= SILENT) {
                attempt++ // a late answer doesn't end the next try
                return ended(NO_WORD)
            }
            delay(TimeUnit.SECONDS.toMillis(1))
        }
    }

    /** Stops the download. */
    fun cancel() {
        if (now.value.step == Step.DOWNLOADING) job?.cancel()
    }

    private fun ended(problem: String?) {
        File(folder, "TuneLink.apk").delete()
        now.update { it.copy(step = Step.NONE, bytes = 0, problem = problem) }
    }

    /** Android's no came late, or only after it had ended the app that asked. */
    fun refused(problem: String?) {
        if (problem != null) now.update { if (it.step == Step.NONE) it.copy(problem = problem) else it }
    }

    /** Hides the notice on the home page until there is a still newer version. */
    fun later() {
        settings.updateLater.set(now.value.found?.version ?: return)
    }

    /** One thing at a time. */
    private fun enter(step: Step): Boolean {
        while (true) {
            val before = now.value
            if (before.step != Step.NONE) return false
            if (now.compareAndSet(before, before.copy(step = step, bytes = 0, problem = null, isNewest = false))) return true
        }
    }

    /** What an earlier check found, unless it is what runs now. */
    private fun remembered(): Release? {
        val parts = settings.updateFound.state.value.split(' ')
        if (parts.size != 3 || !isNewer(parts[0], version)) return null
        return Release(parts[0], parts[1].toLongOrNull() ?: return null, parts[2].ifEmpty { null })
    }

    companion object {
        private val EVERY = TimeUnit.HOURS.toMillis(6)
        private const val NO_ANSWER = "Couldn't ask GitHub. Is there an internet connection?"
        private const val NO_DOWNLOAD = "The download didn't work. Try again when the connection is better."
        private val SILENT = TimeUnit.SECONDS.toMillis(60)
        const val NO_WORD = "Android didn't say whether the update worked. Press Update to try again."
        const val NOT_ALLOWED =
            "Android asks once whether TuneLink may install its updates. Turn on “Allow from this source”, come back and press Update."
    }
}
