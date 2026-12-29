package tunelink.media

import java.io.File
import java.io.IOException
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

/** Songs that were asked for together. [end] says how it went, once it is over. */
data class Batch(val total: Int, val done: Int = 0, val failed: List<Track> = emptyList(), val end: String? = null)

/**
 * Fetches songs from YouTube into the audio folder, two at a time.
 *
 * Many songs together go into a queue instead. YouTube refuses guests who ask for some 300 songs in an
 * hour, so the queue takes one at a time and rests in between, as yt-dlp's wiki advises. It
 * never uses the person's account, and stops when YouTube refuses.
 */
class Downloads(
    private val scope: CoroutineScope,
    private val youtube: YouTube,
    private val audio: AudioFolder,
    private val extras: Extras,
    private val restMillis: LongRange = 5000L..8000L,
    /** The turn of a song from the queue has come. */
    private val onTurn: suspend (Track) -> Unit = {},
    /** How many songs an hour may use the person's account if YouTube asks for that. Never those from the queue. */
    private val accountLimit: () -> Int = { 30 },
    /** Songs that were just played. Saving one uses that copy. */
    private val played: PlayedSongs? = null,
    /** A song has arrived. */
    private val onDone: (Track) -> Unit,
) {
    private val slots = Semaphore(2)
    private val jobs = HashMap<String, Deferred<File>>()
    private val states = MutableStateFlow<Map<String, Download>>(emptyMap())

    /** By track id. Finished ones are not in here. */
    val state: StateFlow<Map<String, Download>> = states.asStateFlow()

    /** Songs whose turn hasn't come. This and the next two are guarded by [jobs]. */
    private val waiting = LinkedHashMap<String, Track>()
    private var queue: Job? = null
    private var current: String? = null
    private val batchNow = MutableStateFlow<Batch?>(null)

    /** The songs that were asked for together, until the person has seen how it went. */
    val batch: StateFlow<Batch?> = batchNow.asStateFlow()

    /** Starts the download, or joins the one that is running. Await it for the file. */
    fun start(track: Track): Deferred<File> = start(track, many = false)

    private fun start(track: Track, many: Boolean): Deferred<File> = synchronized(jobs) {
        if (waiting.remove(track.id) != null) count(total = -1) // it is wanted now, so it leaves the queue
        jobs[track.id]?.takeIf { it.isActive } ?: scope.async(start = CoroutineStart.LAZY) { fetch(track, many) }.also { job ->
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
            jobs.remove(trackId)
        }
        states.update { it - trackId }
        job?.cancel()
    }

    /** Puts them in the queue, and says how many there was something to do for. */
    fun startAll(tracks: List<Track>): Int = synchronized(jobs) {
        val new = tracks.distinctBy { it.id }.filter {
            it.videoId != null && it.id !in waiting && jobs[it.id]?.isActive != true && audio.find(it.id) == null
        }
        if (new.isEmpty()) return 0
        batchNow.update { it?.takeIf { b -> b.end == null } ?: Batch(0) }
        count(total = new.size)
        new.forEach { waiting[it.id] = it }
        states.update { it + new.associate { t -> t.id to Download.Waiting } }
        if (queue == null) queue = scope.launch { takeTurns() }
        new.size
    }

    /** Ends the queue. What it has finished stays. */
    fun stopAll() = synchronized(jobs) {
        val running = current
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
                start(track, many = true).await()
            } catch (e: Exception) {
                currentCoroutineContext().ensureActive()
                problem = e
            }
            synchronized(jobs) {
                if (queue !== me) return
                current = null
                when (problem) {
                    null -> count(done = 1)
                    is CancellationException -> count(total = -1) // the person stopped this one
                    else -> count(failed = track)
                }
                failedInARow = if (problem == null) 0 else if (problem is CancellationException) failedInARow else failedInARow + 1
                val why = problem?.message.orEmpty()
                if (problem is Refused) return end("Stopped. $why ${doneText()}")
                if (failedInARow == MAX_FAILED) {
                    return end("Stopped after $MAX_FAILED songs in a row that couldn't be downloaded: $why. ${doneText()}")
                }
            }
            if (synchronized(jobs) { waiting.isNotEmpty() }) delay(Random.nextLong(restMillis))
        }
    }

    private fun count(total: Int = 0, done: Int = 0, failed: Track? = null) = batchNow.update {
        if (it == null || it.end != null) return@update it
        it.copy(total = it.total + total, done = it.done + done, failed = it.failed + listOfNotNull(failed))
    }

    private fun doneText(): String {
        val b = batchNow.value ?: return ""
        val names = b.failed.take(3).joinToString { "“${it.title}”" }
        val more = if (b.failed.size > 3) " and ${b.failed.size - 3} more" else ""
        return "${b.done} of ${b.total} songs downloaded." + if (names.isEmpty()) "" else " These didn't work: $names$more."
    }

    /** With [jobs] locked. */
    private fun end(text: String) {
        val left = waiting.keys.toSet()
        waiting.clear()
        states.update { it - left }
        queue = null
        current = null
        // Last, so that whoever sees the end finds the rest cleared.
        batchNow.update { it?.takeIf { b -> b.total > 0 }?.let { b -> if (b.end == null) b.copy(end = text) else b } }
    }

    /** What an earlier run of the app left behind. Call before the first download. */
    fun cleanUp() {
        audio.root.listFiles { f -> f.name.startsWith(PREFIX) }?.forEach { it.deleteRecursively() }
    }

    private suspend fun fetch(track: Track, many: Boolean): File {
        try {
            audio.find(track.id)?.let { return it }
            if (track.videoId == null) throw MediaFailed("Only songs from YouTube can be downloaded.")
            slots.withPermit {
                show(track.id, Download.Running(0, null))
                // On the same storage as the library, so the last step is a rename and never half a file.
                val folder = File(audio.root, PREFIX + UUID.randomUUID())
                try {
                    if (!folder.mkdirs()) throw MediaFailed("There is no room to download this song.")
                    val onProgress = { done: Long, total: Long? -> show(track.id, Download.Running(done, total)) }
                    val have = played?.copyTo(track.id, folder, onProgress)
                    val new = youtube.download(track, folder, extras.usesLrclib, accountLimit(), many, have, onProgress)
                    runInterruptible(Dispatchers.IO) {
                        audio.adopt(track.id, new.file, new.mime)
                        new.extras?.let(extras::keep)
                    }
                } finally {
                    folder.deleteRecursively()
                }
            }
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
    }
}
