package tunelink.play

import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch

sealed interface Sleep {
    data object Off : Sleep

    /** [until] is a time as in System.currentTimeMillis. */
    data class After(val minutes: Int, val until: Long) : Sleep
    data object AtSongEnd : Sleep
}

/** Stops the music once, after a while or when the song ends. Off again when the app restarts. The PC's twin is ui/sleep.py. */
class SleepTimer(
    private val scope: CoroutineScope,
    private val player: Player,
    private val now: () -> Long = System::currentTimeMillis,
    private val lookEveryMillis: Long = 5_000,
    private val say: (String) -> Unit,
) {
    private val choice = MutableStateFlow<Sleep>(Sleep.Off)
    val state: StateFlow<Sleep> = choice.asStateFlow()
    private var job: Job? = null

    /** Call it, and [off] and [atSongEnd], on the main thread. */
    fun after(minutes: Int) {
        off()
        val until = now() + minutes * 60_000L
        choice.value = Sleep.After(minutes, until)
        job = scope.launch {
            // Looks at the clock, because a wait doesn't count while the phone sleeps.
            while (now() < until) delay((until - now()).coerceIn(1, lookEveryMillis))
            // The phone slept, so nothing played when the time was up. What plays now was started since.
            if (now() - until <= LATE_MILLIS) {
                player.pause()
                say(STOPPED)
            }
            choice.value = Sleep.Off
        }
    }

    fun atSongEnd() {
        off()
        choice.value = Sleep.AtSongEnd
        player.stopAtEnd {
            choice.value = Sleep.Off
            say(STOPPED)
        }
    }

    fun off() {
        job?.cancel()
        if (choice.value == Sleep.AtSongEnd) player.stopAtEnd(null)
        choice.value = Sleep.Off
    }

    companion object {
        val MINUTES = listOf(15, 30, 45, 60, 90)
        private const val LATE_MILLIS = 60_000
        private const val STOPPED = "The sleep timer stopped the music"
    }
}
