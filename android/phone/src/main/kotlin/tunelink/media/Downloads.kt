package tunelink.media

import java.io.File
import java.io.IOException
import java.util.UUID
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.Deferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.runInterruptible
import kotlinx.coroutines.sync.Semaphore
import kotlinx.coroutines.sync.withPermit
import tunelink.core.AudioFolder
import tunelink.core.Track

sealed interface Download {
    data object Waiting : Download
    data class Running(val done: Long, val total: Long?) : Download
    data class Failed(val reason: String) : Download
}

/** Fetches songs from YouTube into the audio folder, two at a time. */
class Downloads(
    private val scope: CoroutineScope,
    private val youtube: YouTube,
    private val audio: AudioFolder,
    private val extras: Extras,
    /** A song has arrived. */
    private val onDone: (Track) -> Unit,
) {
    private val slots = Semaphore(2)
    private val jobs = HashMap<String, Deferred<File>>()
    private val states = MutableStateFlow<Map<String, Download>>(emptyMap())

    /** By track id. Finished ones are not in here. */
    val state: StateFlow<Map<String, Download>> = states.asStateFlow()

    /** Starts the download, or joins the one that is running. Await it for the file. */
    fun start(track: Track): Deferred<File> = synchronized(jobs) {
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

    /** Stops the download, or clears a failed one away. */
    fun cancel(trackId: String) {
        val job = synchronized(jobs) { jobs.remove(trackId) }
        states.update { it - trackId }
        job?.cancel()
    }

    /** What an earlier run of the app left behind. Call before the first download. */
    fun cleanUp() {
        audio.root.listFiles { f -> f.name.startsWith(PREFIX) }?.forEach { it.deleteRecursively() }
    }

    private suspend fun fetch(track: Track): File {
        try {
            audio.find(track.id)?.let { return it }
            if (track.videoId == null) throw MediaFailed("Only songs from YouTube can be downloaded.")
            slots.withPermit {
                show(track.id, Download.Running(0, null))
                // On the same storage as the library, so the last step is a rename and never half a file.
                val folder = File(audio.root, PREFIX + UUID.randomUUID())
                try {
                    if (!folder.mkdirs()) throw MediaFailed("There is no room to download this song.")
                    val new = youtube.download(track, folder, extras.usesLrclib) { done, total ->
                        show(track.id, Download.Running(done, total))
                    }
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
    }
}
