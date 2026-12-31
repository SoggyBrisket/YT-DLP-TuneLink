package tunelink.media

import java.io.IOException
import java.util.ArrayDeque
import java.util.concurrent.TimeUnit
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import tunelink.Settings
import tunelink.core.CoverFolder
import tunelink.core.Lyrics
import tunelink.core.Store
import tunelink.core.Track

/** What was found on the web for a song. */
class Found(
    /** With the details filled in that were missing. */
    val track: Track,
    val cover: ByteArray?,
    val lyrics: Lyrics?,
    /** What got a clear answer, also if that was "there is none". */
    val looked: Set<String>,
)

/**
 * Covers, details and lyrics kept on this phone. While the app [isActive] it gives every song in the
 * library what it lacks, slowly and in the background. The PC's twin is media/extras.py. The YouTube
 * sign-in is never used for it.
 */
class Extras(
    private val scope: CoroutineScope,
    private val store: Store,
    private val covers: CoverFolder,
    private val youtube: YouTube,
    private val settings: Settings,
    private val isActive: StateFlow<Boolean>,
    /** A second, for the pauses. Shorter in tests. */
    private val second: Long = 1_000,
    /** Something was found on the web. [details]: also a song's album or year. */
    private val onFound: suspend (details: Boolean) -> Unit,
) {
    private val picturesNow = MutableStateFlow<Map<String, String>>(emptyMap())

    /** Addresses of the saved covers, by track id. */
    val pictures: StateFlow<Map<String, String>> = picturesNow.asStateFlow()

    private val revNow = MutableStateFlow(0L)

    /** Changes when there may be new lyrics. */
    val rev: StateFlow<Long> = revNow.asStateFlow()

    private val findingNow = MutableStateFlow<Set<String>>(emptySet())

    /** Songs that are being looked up. */
    val finding: StateFlow<Set<String>> = findingNow.asStateFlow()

    private val reading = Mutex()
    private val wake = Channel<Unit>(Channel.CONFLATED)
    private val asked = ArrayDeque<Track>() // guarded by itself
    private val failed = HashMap<String, Long>()
    @Volatile private var hasChanged = false
    @Volatile private var isIdle = false

    val usesLrclib: Boolean get() = settings.lrclib.state.value

    fun setLrclib(on: Boolean) {
        settings.lrclib.set(on)
        if (!on) return
        scope.launch(Dispatchers.IO) {
            store.forgetLooked(LYRICS) // songs without lyrics so far may have some there
            wake.trySend(Unit)
        }
    }

    /** The saved cover, or else where it is on the web. */
    fun pictureOf(track: Track): String? = pictures.value[track.id] ?: track.picture

    /** The same for Android's own controls, which show it large and keep what they got first. */
    fun largePictureOf(track: Track): String? = pictures.value[track.id] ?: track.largePicture

    suspend fun lyrics(trackId: String): Lyrics? = withContext(Dispatchers.IO) { store.lyrics(trackId) }

    /** After covers or lyrics came from anywhere. */
    suspend fun refresh() = reading.withLock {
        withContext(Dispatchers.IO) {
            picturesNow.value = covers.all().mapValues { (_, file) -> "file://${file.path}" }
            revNow.value = store.extrasRev()
        }
    }

    /** Only songs that are saved, or in [played], keep their large picture. The others show the small one again. */
    suspend fun dropLoose(played: Set<String>) {
        if (withContext(Dispatchers.IO) { covers.dropLoose(played) }) refresh()
    }

    /** Saves what was found. Blocks. True if the song's details changed. */
    fun keep(found: Found): Boolean {
        val id = found.track.id
        val isAmended = store.amendTrack(found.track)
        try {
            found.cover?.let { covers.adopt(id, it) }
        } catch (_: IOException) {
            // Not a picture, or no room for it. The song is fine without.
        }
        found.lyrics?.checked()?.let { if (it.timed || store.lyrics(id) == null) store.setLyrics(id, it) }
        store.setLooked(id, found.looked)
        return isAmended
    }

    /** This song next: the person is listening to it. */
    fun ask(track: Track) {
        synchronized(asked) {
            asked.removeAll { it.id == track.id }
            asked.addFirst(track)
        }
        wake.trySend(Unit)
    }

    /** The library may have new songs. Doesn't shorten the pause between two of them. */
    fun lookAgain() {
        hasChanged = true
        if (isIdle) wake.trySend(Unit)
    }

    fun start() {
        scope.launch {
            withContext(Dispatchers.IO) { store.lookForTimes() }
            refresh()
            run()
        }
    }

    // --- one song after the other --------------------------------------------------------------

    private class Wanted(val track: Track, val what: Set<String>)

    private suspend fun run() {
        var todo = ArrayDeque<Wanted>()
        var problems = 0
        var offline = OFFLINE
        var pause = FIRST
        while (true) {
            val isWoken = withTimeoutOrNull(pause * second) { wake.receive() } != null
            isIdle = false
            isActive.first { it }
            if (isWoken || hasChanged) {
                hasChanged = false
                todo.clear() // so that the list is made again
            }
            var next = synchronized(asked) { asked.poll() }?.let { lacking(listOf(it)).firstOrNull() }
            if (next == null) {
                if (isWoken && problems >= OFFLINE_AFTER) continue // only what is played is tried before the pause ends
                if (todo.isEmpty()) todo = lacking()
                next = todo.poll()
            }
            if (next == null) {
                pause = AGAIN
                isIdle = true
                if (hasChanged) wake.trySend(Unit) // just before it was idle
                continue
            }
            if (fetch(next)) {
                problems = 0
                offline = OFFLINE
                pause = PAUSE
                continue
            }
            failed[next.track.id] = System.nanoTime() + TimeUnit.MILLISECONDS.toNanos(AGAIN * second)
            pause = PAUSE
            if (++problems >= OFFLINE_AFTER) {
                pause = offline
                offline = minOf(offline * 2, AGAIN)
            }
        }
    }

    /** The songs that lack something worth looking for, those on this phone first. */
    private suspend fun lacking(only: List<Track>? = null): ArrayDeque<Wanted> = withContext(Dispatchers.IO) {
        val looked = store.looked(LOOK_AGAIN_MILLIS)
        val haveCover = covers.all().keys
        val haveLyrics = store.songsWithTimedLyrics()
        val here = store.files().mapTo(HashSet()) { it.trackId }
        val now = System.nanoTime()
        val wanted = (only ?: store.tracks().filter { (failed[it.id] ?: now) <= now }).filter(::canLookUp).map { t ->
            val what = buildSet {
                if (t.album == null || t.year == null) add(DETAILS)
                if (t.id !in haveCover) add(COVER)
                if (t.id !in haveLyrics) add(LYRICS)
            }
            Wanted(t, what.filterTo(HashSet()) { (t.id to it) !in looked })
        }
        ArrayDeque(wanted.filter { it.what.isNotEmpty() }.sortedBy { it.track.id !in here })
    }

    /** A file without an artist could be anything. */
    private fun canLookUp(track: Track) = track.videoId != null || track.artists.isNotEmpty()

    /** False: try again some time. */
    private suspend fun fetch(wanted: Wanted): Boolean {
        val id = wanted.track.id
        findingNow.update { it + id }
        try {
            val found = youtube.extras(wanted.track, wanted.what, usesLrclib)
            val isAmended = withContext(Dispatchers.IO) { keep(found) }
            refresh()
            onFound(isAmended)
            return found.looked.containsAll(wanted.what)
        } catch (_: IOException) {
            return false
        } catch (_: IllegalArgumentException) {
            return false // details that can't be stored
        } finally {
            findingNow.update { it - id }
        }
    }

    companion object {
        // The names that the helper uses too: pc/src/tunelink/media/finder.py.
        const val DETAILS = "details"
        const val COVER = "cover"
        const val LYRICS = "lyrics"

        // In seconds.
        private const val FIRST = 5L
        private const val PAUSE = 3L // between songs, so that a large library isn't a flood of questions
        private const val OFFLINE = 60L
        private const val OFFLINE_AFTER = 3 // songs in a row
        private const val AGAIN = 3_600L // for one song that gave no clear answer
        private const val LOOK_AGAIN_MILLIS = 30L * 24 * 3_600_000 // lyrics can be added later
    }
}
