package tunelink.media

import java.io.File
import java.io.IOException
import java.time.Instant
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.util.UUID
import kotlin.random.Random
import kotlin.random.nextLong
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.Deferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.async
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.delay
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.job
import kotlinx.coroutines.launch
import kotlinx.coroutines.runInterruptible
import kotlinx.coroutines.sync.Semaphore
import kotlinx.coroutines.sync.withPermit
import tunelink.core.AudioFolder
import tunelink.core.Track
import tunelink.play.PlayedSongs

sealed interface Download {
    data object Waiting : Download
    data class Running(val done: Long, val total: Long?) : Download
    data class Failed(val reason: String) : Download
}

/** Songs that were asked for together. */
data class Batch(
    val total: Int,
    val done: Int = 0,
    val failed: List<Track> = emptyList(),
    /** How it went, once it is over. */
    val end: String? = null,
    /** Only songs picked by hand, so nobody needs to hear that it went well. */
    val isSmall: Boolean = false,
    /** In milliseconds since 1970, while the person's account rests. */
    val pausedUntil: Long? = null,
    /** Signing in would help with some that failed. */
    val signIn: Boolean = false,
) {
    val soFar: String get() = "$done of $total ${if (total == 1) "song" else "songs"} downloaded."

    /** Where it stands, for the person. */
    val text: String
        get() = end ?: pausedUntil?.let {
            val at = DateTimeFormatter.ofPattern("HH:mm").format(Instant.ofEpochMilli(it).atZone(ZoneId.systemDefault()))
            "$soFar It goes on by itself at $at, so that your account isn't used too much."
        } ?: "Downloading song ${minOf(done + failed.size + 1, total)} of $total"
}

/**
 * Fetches songs from YouTube into the audio folder. Every song waits in one queue before YouTube is asked
 * for it.
 *
 * YouTube refuses guests who ask for some 300 songs in an hour, so the queue takes one at a time and rests in
 * between, as yt-dlp's wiki advises. It stops when YouTube refuses, and pauses when the person's account was
 * used enough for this hour. Songs that are played don't come through here.
 */
class Downloads(
    private val scope: CoroutineScope,
    private val youtube: YouTube,
    private val audio: AudioFolder,
    private val extras: Extras,
    private val restMillis: LongRange = 5000L..8000L,
    /** The turn of a song from the queue has come. */
    private val onTurn: suspend (Track) -> Unit = {},
    /** How many songs an hour may use the person's account if YouTube asks for that. */
    private val accountLimit: () -> Int = { 30 },
    /** Songs that were just played. Saving one uses that copy. */
    private val played: PlayedSongs? = null,
    /** A song has arrived. */
    private val onDone: (Track) -> Unit,
) {
    private val slot = Semaphore(1)
    private val jobs = HashMap<String, Deferred<File>>()
    private val states = MutableStateFlow<Map<String, Download>>(emptyMap())

    /** By track id. Finished ones are not in here. */
    val state: StateFlow<Map<String, Download>> = states.asStateFlow()

    /** Songs whose turn hasn't come. This and the next two are guarded by [jobs]. */
    private val waiting = LinkedHashMap<String, Track>()
    private var queue: Job? = null
    private var current: String? = null

    /** In System.nanoTime. Also after the last song, because the person may ask for another right away. */
    private var restUntil = System.nanoTime()

    /** [accountLimit] when the queue paused. */
    private var limitThen = 0
    private val batchNow = MutableStateFlow<Batch?>(null)

    /** The songs that were asked for together, until the person has seen how it went. */
    val batch: StateFlow<Batch?> = batchNow.asStateFlow()

    /**
     * Starts the download right now, or joins the one that is running. For a song from the queue, or one that was
     * just played. Await it for the file.
     */
    fun start(track: Track): Deferred<File> = synchronized(jobs) {
        if (waiting.remove(track.id) != null) count(total = -1) // it is wanted now, so it leaves the queue
        jobs[track.id]?.takeIf { it.isActive } ?: scope.async(start = CoroutineStart.LAZY) { fetch(track) }.also { job ->
            jobs[track.id] = job
            states.update { it + (track.id to Download.Waiting) }
            job.invokeOnCompletion { problem ->
                synchronized(jobs) {
                    if (jobs[track.id] !== job) return@invokeOnCompletion
                    jobs -= track.id
                    states.update { if (it[track.id] is Download.Failed && problem != null) it else it - track.id }
                }
            }
            job.start()
        }
    }

    /** The download of this song, if it is running now. */
    fun running(trackId: String): Deferred<File>? = synchronized(jobs) { jobs[trackId]?.takeIf { it.isActive } }

    /** Stops the download, or clears a failed one away. */
    fun cancel(trackId: String) {
        val job = synchronized(jobs) {
            if (waiting.remove(trackId) != null) count(total = -1)
            if (waiting.isEmpty() && current == null && queue != null) {
                queue?.cancel()
                end(doneText())
            }
            jobs.remove(trackId)
        }
        states.update { it - trackId }
        job?.cancel()
    }

    /**
     * Puts them in the queue, and says how many there was something to do for. [first]: picked by hand, so they
     * go before a long list.
     */
    fun startAll(tracks: List<Track>, first: Boolean = false): Int = synchronized(jobs) {
        val needed = tracks.distinctBy { it.id }.filter {
            it.videoId != null && jobs[it.id]?.isActive != true && audio.find(it.id) == null
        }
        val (ready, rest) = needed.partition { hasCopy(it) }
        ready.forEach(::start)
        val new = rest.filter { it.id !in waiting }
        if (first) {
            val others = LinkedHashMap(waiting)
            waiting.clear()
            rest.forEach { waiting[it.id] = it }
            others.forEach { (id, track) -> waiting.putIfAbsent(id, track) }
        } else {
            new.forEach { waiting[it.id] = it }
        }
        if (new.isEmpty()) return ready.size
        batchNow.update {
            val now = it?.takeIf { b -> b.end == null } ?: Batch(0, isSmall = first)
            now.copy(isSmall = now.isSmall && first)
        }
        count(total = new.size)
        states.update { it + new.associate { t -> t.id to Download.Waiting } }
        if (queue == null) queue = scope.launch { takeTurns() }
        new.size + ready.size
    }

    /** It was played, so YouTube isn't asked for it again. */
    private fun hasCopy(track: Track) = played?.find(track.id)?.let { it.isDone || it.isArriving } == true

    /** Ends the queue. What it has finished stays. */
    fun stopAll() = synchronized(jobs) {
        val running = current
        if (running != null) rest()
        queue?.cancel()
        end("Stopped. ${doneText()}")
        running?.let(::cancel)
        Unit
    }

    /** The person has seen how it went. */
    fun forgetBatch() = batchNow.update { it?.takeIf { b -> b.end == null } }

    private suspend fun takeTurns() {
        val me = currentCoroutineContext().job
        var failedInARow = 0
        while (true) {
            while (true) delay(synchronized(jobs) { if (queue !== me) return else millisToWait() } ?: break)
            val track = synchronized(jobs) {
                if (queue !== me) return
                val next = waiting.values.firstOrNull()
                if (next == null) {
                    end(doneText())
                    return
                }
                waiting -= next.id
                current = next.id
                next
            }
            var problem: Exception? = null
            try {
                onTurn(track)
                start(track).await()
            } catch (e: Exception) {
                currentCoroutineContext().ensureActive()
                problem = e
            }
            synchronized(jobs) {
                if (queue !== me) return
                current = null
                rest()
                if (problem is Resting) {
                    pause(track, problem.seconds)
                    return@synchronized
                }
                if ((problem as? MediaFailed)?.signIn == true) batchNow.update { it?.copy(signIn = true) }
                when (problem) {
                    null -> count(done = 1)
                    is CancellationException -> count(total = -1) // the person stopped this one
                    else -> count(failed = track)
                }
                failedInARow = if (problem == null) 0 else if (problem is CancellationException) failedInARow else failedInARow + 1
                val why = problem?.message.orEmpty()
                if (problem is Refused || problem is SignInExpired) return end("Stopped. $why ${batchNow.value?.soFar}")
                if (failedInARow == MAX_FAILED) {
                    return end("Stopped after $MAX_FAILED songs in a row that couldn't be downloaded: ${why.trimEnd('.')}. ${doneText()}")
                }
                if (waiting.isEmpty()) return end(doneText())
            }
        }
    }

    // These four are called with [jobs] locked.

    private fun rest() {
        restUntil = System.nanoTime() + Random.nextLong(restMillis) * 1_000_000
    }

    /** Null if it is time for the next song. */
    private fun millisToWait(): Long? {
        val left = batchNow.value?.pausedUntil?.let { it - System.currentTimeMillis() }
        if (left != null) {
            if (left > 0 && accountLimit() <= limitThen) return minOf(left, LOOK_MILLIS)
            batchNow.update { it?.copy(pausedUntil = null) }
        }
        return ((restUntil - System.nanoTime()) / 1_000_000).takeIf { it > 0 }
    }

    /** The account may not be used for this song yet, so it stays the next one. */
    private fun pause(track: Track, seconds: Long) {
        val others = LinkedHashMap(waiting)
        waiting.clear()
        waiting[track.id] = track
        waiting.putAll(others)
        states.update { it + (track.id to Download.Waiting) }
        limitThen = accountLimit()
        batchNow.update { it?.copy(pausedUntil = System.currentTimeMillis() + seconds * 1000) }
    }

    private fun count(total: Int = 0, done: Int = 0, failed: Track? = null) = batchNow.update {
        if (it == null || it.end != null) return@update it
        it.copy(total = it.total + total, done = it.done + done, failed = it.failed + listOfNotNull(failed))
    }

    private fun doneText(): String {
        val b = batchNow.value ?: return ""
        val names = b.failed.take(3).joinToString { "“${it.title}”" }
        val more = if (b.failed.size > 3) " and ${b.failed.size - 3} more" else ""
        if (names.isEmpty()) return b.soFar
        return "${b.soFar} These didn't work: $names$more." + if (b.signIn) " YouTube wants a sign-in for some songs." else ""
    }

    private fun end(text: String) {
        val left = waiting.keys.toSet()
        waiting.clear()
        states.update { it - left }
        queue = null
        current = null
        // Last, so that whoever sees the end finds the rest cleared.
        batchNow.update { b ->
            when {
                b == null || b.end != null -> b
                b.total == 0 || b.isSmall && (b.failed.isEmpty() || b.total == 1) -> null // the song's row tells enough
                else -> b.copy(end = text, pausedUntil = null)
            }
        }
    }

    /** What an earlier run of the app left behind. Call before the first download. */
    fun cleanUp() {
        audio.root.listFiles { f -> f.name.startsWith(PREFIX) }?.forEach { it.deleteRecursively() }
    }

    private suspend fun fetch(track: Track): File {
        try {
            audio.find(track.id)?.let { return it }
            if (track.videoId == null) throw MediaFailed("Only songs from YouTube can be downloaded.")
            show(track.id, Download.Running(0, null))
            // On the same storage as the library, so the last step is a rename and never half a file.
            val folder = File(audio.root, PREFIX + UUID.randomUUID())
            try {
                if (!folder.mkdirs()) throw MediaFailed("There is no room to download this song.")
                val onProgress = { done: Long, total: Long? -> show(track.id, Download.Running(done, total)) }
                val have = played?.copyTo(track.id, folder, onProgress)
                suspend fun get() = youtube.download(track, folder, extras.usesLrclib, accountLimit(), have, onProgress)
                val new = if (have != null) get() else slot.withPermit { get() }
                runInterruptible(Dispatchers.IO) {
                    audio.adopt(track.id, new.file, new.mime)
                    new.extras?.let(extras::keep)
                }
            } finally {
                folder.deleteRecursively()
            }
        } catch (e: Resting) {
            throw e // the queue tries again
        } catch (e: IOException) {
            show(track.id, Download.Failed(e.message ?: "The download failed."))
            throw e
        }
        onDone(track)
        return audio.find(track.id) ?: throw MediaFailed("The downloaded song has gone.")
    }

    /** Only while it is still wanted. */
    private fun show(trackId: String, new: Download) = states.update { if (trackId in it) it + (trackId to new) else it }

    private companion object {
        const val PREFIX = ".download-"
        const val MAX_FAILED = 5

        /** How often a paused queue looks at the clock and the person's choice. */
        const val LOOK_MILLIS = 5000L
    }
}
