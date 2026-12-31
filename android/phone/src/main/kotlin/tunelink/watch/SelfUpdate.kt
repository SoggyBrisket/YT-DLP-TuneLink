package tunelink.watch

import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.conflate
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeoutOrNull
import tunelink.update.Step
import tunelink.update.Updates

/** The watch's side of an update that the person starts on the phone. */
class SelfUpdate(
    private val line: Line,
    private val version: String,
    /** Null where the app can't be updated. */
    private val updates: () -> Updates?,
) {
    /** Between two steps the phone must not think that it is over. */
    @Volatile private var isRunning = false

    private fun now(): WatchVersion = updates()?.view?.value.let {
        val step = it?.step?.takeIf { s -> s != Step.NONE } ?: if (isRunning) Step.CHECKING else Step.NONE
        WatchVersion(version, it?.found?.version, step, it?.bytes ?: 0, it?.found?.bytes ?: 0, it?.problem)
    }

    suspend fun tell(node: String) {
        line.send(node, Paths.VERSION, now().toBytes())
    }

    /** Tells every phone that is connected. */
    suspend fun tell() {
        for (node in line.nodes().orEmpty()) tell(node.id)
    }

    /** Looks for the newest version and installs it, which ends the app, and keeps the phone informed. */
    suspend fun run(): Unit = coroutineScope {
        val updates = updates() ?: return@coroutineScope tell()
        isRunning = true
        val telling = launch {
            updates.view.map { now() }.distinctUntilChanged().conflate().collect { tell(); delay(TELL_EVERY) }
        }
        try {
            install(updates)
        } finally {
            isRunning = false
            telling.cancel()
        }
        telling.join() // so that this is the last word
        tell()
    }

    private suspend fun install(updates: Updates) {
        // The app may have been started just for this, and then looks by itself first.
        delay(START)
        updates.rest()
        if (updates.view.value.found == null) {
            updates.checkNow()
            updates.finish()
        }
        if (updates.view.value.found != null) { // it asks for the newest again by itself
            updates.install()
            updates.finish()
        }
    }

    private suspend fun Updates.rest() = view.first { it.step == Step.NONE }

    /** Waits for what was just asked for, which begins on another thread. */
    private suspend fun Updates.finish() {
        withTimeoutOrNull(START) { view.first { it.step != Step.NONE } }
        rest()
    }

    private companion object {
        const val START = 500L
        const val TELL_EVERY = 700L
    }
}
