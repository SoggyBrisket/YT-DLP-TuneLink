package tunelink.media

import java.io.File
import java.io.IOException
import java.io.InputStream
import java.security.MessageDigest
import java.util.UUID
import kotlin.math.abs
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.runInterruptible
import kotlinx.coroutines.withContext
import tunelink.core.AudioFolder
import tunelink.core.Lyrics
import tunelink.core.Store
import tunelink.core.Track

/** A file that the person chose, wherever it is. It is only ever read. */
interface ChosenFile {
    val name: String

    /** Null if the place it is in doesn't say. */
    val size: Long?

    fun open(): InputStream
}

/** What the person chose: some files, or a folder with everything inside it. */
interface Chosen {
    /** Null for files that were chosen one by one. */
    val folder: String?

    /** Blocks, and throws [IOException]. */
    fun files(): List<ChosenFile>
}

/** What a music file says about itself. [track] has no id yet. */
class SongFile(val track: Track, val mime: String, val cover: File?, val lyrics: Lyrics?, val isAppleLossless: Boolean)

/** Reads music files. */
interface SongFiles {
    /** Throws [MediaFailed] if it isn't a song that can be imported; the message says why. */
    suspend fun read(file: File, name: String): SongFile

    /** Which of the [candidates] is the same song, by title, artist, album and length. Null for none. */
    suspend fun same(track: Track, candidates: List<Track>): String?
}

/** One import, until the person has seen how it went. */
data class Import(
    val total: Int = 0,
    val at: Int = 0,
    val added: Int = 0,
    /** Already in the library, with their sound. */
    val known: Int = 0,
    /** In the library, but their sound wasn't on this phone until now. */
    val filled: Int = 0,
    /** File names, and why they couldn't be imported. */
    val failed: List<Pair<String, String>> = emptyList(),
    /** Waits for the person to agree: how many files, their size and where from. */
    val question: Question? = null,
    /** How it went, once it is over. */
    val end: String? = null,
) {
    class Question(val folder: String, val files: Int, val bytes: Long)
}

/**
 * Music files that the person already has, as songs of the library. The files are only read, never changed,
 * moved or deleted: the library gets a copy. The PC's twin is media/incoming.py, whose Python also reads the
 * files here.
 */
class Imports(
    private val scope: CoroutineScope,
    private val store: Store,
    private val audio: AudioFolder,
    private val reader: SongFiles,
    /** Makes a picture small enough to keep, or null if it can't be read. */
    private val shrink: (ByteArray) -> ByteArray?,
    /** Songs came into the library. Called now and then, and at the end. */
    private val onAdded: suspend () -> Unit,
) {
    private val now = MutableStateFlow<Import?>(null)
    val state: StateFlow<Import?> = now.asStateFlow()

    private var job: Job? = null
    private var waiting: List<ChosenFile> = emptyList()

    /** Files start right away. For a folder it first asks whether to import what is in there. */
    @Synchronized
    fun start(chosen: Chosen) {
        if (isBusy) return
        waiting = emptyList()
        now.value = Import()
        work {
            val files = try {
                runInterruptible(Dispatchers.IO) { chosen.files() }
            } catch (_: IOException) {
                return@work end("That folder can't be read.")
            }
            val folder = chosen.folder
            when {
                files.isEmpty() && folder == null -> now.value = null
                files.isEmpty() -> end("There are no music files in that folder.")
                folder == null -> run(files)
                else -> {
                    waiting = files
                    now.value = Import(question = Import.Question(folder, files.size, files.sumOf { it.size ?: 0 }))
                }
            }
        }
    }

    private fun work(block: suspend () -> Unit) {
        // Stopping can come at any moment, also before the work has begun.
        job = scope.launch { block() }.also { it.invokeOnCompletion { if (isBusy) end("Stopped.") } }
    }

    private val isBusy get() = now.value.let { it != null && it.end == null && it.question == null }

    /** The person's answer to [Import.question]. */
    @Synchronized
    fun answer(yes: Boolean) {
        if (now.value?.question == null) return
        val files = waiting
        waiting = emptyList()
        if (!yes) {
            now.value = null
            return
        }
        now.value = Import(total = files.size)
        work { run(files) }
    }

    /** The songs that are done stay. */
    @Synchronized
    fun stop() {
        job?.cancel()
    }

    /** The person has seen how it went. */
    fun forget() = now.update { if (it?.end != null) null else it }

    /** What an earlier run of the app left behind. */
    fun cleanUp() {
        audio.root.listFiles { f -> f.name.startsWith(PREFIX) }?.forEach { it.deleteRecursively() }
    }

    private fun end(text: String) = now.update { (it ?: Import()).copy(end = text) }

    private suspend fun run(files: List<ChosenFile>) {
        now.value = Import(total = files.size)
        // On the same storage as the library, so the last step is a rename and never half a file.
        val folder = File(audio.root, PREFIX + UUID.randomUUID())
        var stopped = ""
        var shownAt = System.nanoTime()
        try {
            val library = withContext(Dispatchers.IO) { folder.mkdirs(); store.tracks().toMutableList() }
            for ((i, file) in files.withIndex()) {
                currentCoroutineContext().ensureActive()
                now.update { it?.copy(at = i + 1) }
                if (audio.root.usableSpace < (file.size ?: 0) + ROOM) {
                    stopped = "The phone's storage is almost full. "
                    break
                }
                try {
                    bring(file, folder, library)
                } catch (e: MediaFailed) {
                    fail(file, e.message!!)
                } catch (_: IOException) {
                    fail(file, "it can't be read")
                } catch (_: SecurityException) {
                    fail(file, "it can't be read") // the permission for it has ended
                }
                if (System.nanoTime() - shownAt > SHOW_NANOS && now.value?.let { it.added + it.filled > 0 } == true) {
                    onAdded()
                    shownAt = System.nanoTime()
                }
            }
        } catch (e: CancellationException) {
            stopped = "Stopped. "
            throw e
        } finally {
            withContext(NonCancellable) {
                withContext(Dispatchers.IO) { folder.deleteRecursively() }
                if (now.value?.let { it.added + it.filled > 0 } == true) onAdded()
                now.value?.let { end(stopped + describe(it)) }
            }
        }
    }

    private fun fail(file: ChosenFile, why: String) = now.update { it?.copy(failed = it.failed + (file.name to why)) }

    private suspend fun bring(file: ChosenFile, folder: File, library: MutableList<Track>) {
        val suffix = file.name.substringAfterLast('.', "").lowercase().filter { it in 'a'..'z' || it in '0'..'9' }
        val copy = File(folder, "song.${suffix.take(5)}")
        val hash = runInterruptible(Dispatchers.IO) { copy(file, copy) }
        val own = "file:$hash"
        if (withContext(Dispatchers.IO) { store.track(own) != null && audio.find(own) != null }) {
            return now.update { it?.copy(known = it.known + 1) }
        }
        val song = reader.read(copy, file.name)
        if (song.isAppleLossless) throw MediaFailed("Apple Lossless may not play on this phone. TuneLink on the PC can import it")
        val length = song.track.durationMs
        val near = library.filter { t -> length != null && t.durationMs.let { it != null && abs(it - length) <= NEAR_MILLIS } }
        val same = if (near.isEmpty()) null else reader.same(song.track, near)
        withContext(Dispatchers.IO) {
            if (same != null && audio.find(same) != null) return@withContext now.update { it?.copy(known = it.known + 1) }
            val track = song.track.copy(id = same ?: own)
            val isNew = store.track(track.id) == null
            audio.adopt(track.id, copy, song.mime)
            store.addTrack(track)
            library += track
            now.update { it?.copy(added = it.added + (if (isNew) 1 else 0), filled = it.filled + (if (isNew) 0 else 1)) }
            keepExtras(track.id, song)
        }
    }

    /** The song is in the library already, and stays there whatever goes wrong here. */
    private fun keepExtras(id: String, song: SongFile) {
        if (song.lyrics != null && store.lyrics(id) == null) store.setLyrics(id, song.lyrics)
        if (audio.covers.find(id) != null) return
        try {
            val cover = song.cover?.takeIf { it.length() <= MAX_PICTURE }?.readBytes() ?: return
            try {
                audio.covers.adopt(id, cover)
            } catch (_: IOException) {
                shrink(cover)?.let { audio.covers.adopt(id, it) } // it was too large, or of another type
            }
        } catch (_: IOException) {
            // The song is fine without.
        }
    }

    /** Copies it, and says its SHA-256. Stop it by interrupting the thread. */
    private fun copy(from: ChosenFile, to: File): String {
        val digest = MessageDigest.getInstance("SHA-256")
        val buffer = ByteArray(256 * 1024)
        from.open().use { input ->
            to.outputStream().use { out ->
                while (true) {
                    if (Thread.interrupted()) throw InterruptedException()
                    val n = input.read(buffer)
                    if (n < 0) break
                    digest.update(buffer, 0, n)
                    out.write(buffer, 0, n)
                }
            }
        }
        return digest.digest().joinToString("") { "%02x".format(it) }
    }

    companion object {
        private const val PREFIX = ".import-"
        private const val ROOM = 300L * 1024 * 1024 // left free on the phone
        private const val NEAR_MILLIS = 3_000L // SongIndex in media/songlist.py decides
        private const val MAX_PICTURE = 20L * 1024 * 1024
        private const val SHOW_NANOS = 3_000_000_000L

        /** File endings of what is worth reading in a folder: PLAYABLE and UNPLAYABLE in media/incoming.py. */
        val ENDINGS = setOf(
            "mp3", "m4a", "m4b", "ogg", "oga", "opus", "flac", "wav", "webm",
            "wma", "aac", "aif", "aiff", "ape", "wv", "mpc", "m4p", "dsf", "dff", "amr", "ra",
        )

        /** Whether a file in a folder is music. A Mac leaves files that begin with ._ beside each one. */
        fun isMusic(name: String) = !name.startsWith("._") && name.substringAfterLast('.', "").lowercase() in ENDINGS

        fun describe(i: Import): String = buildList {
            if (i.added > 0 || i.known + i.filled + i.failed.size == 0) add("Imported ${songs(i.added)}.")
            if (i.filled > 0) add("${songs(i.filled)} of your library got the sound from your files.")
            if (i.known > 0) add("${songs(i.known)} you already had.")
            if (i.failed.isNotEmpty()) add("${if (i.failed.size == 1) "1 file" else "${i.failed.size} files"} couldn't be imported.")
        }.joinToString(" ")

        private fun songs(n: Int) = if (n == 1) "1 song" else "$n songs"
    }
}

/** With the PC's own Python: `read_song` in media/incoming.py. */
class HelperSongFiles(private val helper: Helper) : SongFiles {
    override suspend fun read(file: File, name: String): SongFile {
        val r = helper.ask("read_file", "path" to file.path, "name" to name).asObject()!!
        val lyrics = r["lyrics"].asObject()?.let { Lyrics(it["text"] as String, it["timed"] as Boolean, it["source"] as String) }
        return SongFile(
            trackOf(r["track"].asObject()!!), r["mime"] as String, (r["cover"] as String?)?.let(::File), lyrics,
            r["apple_lossless"] as Boolean,
        )
    }

    override suspend fun same(track: Track, candidates: List<Track>): String? =
        helper.ask("same_song", "track" to fieldsOf(track), "candidates" to candidates.map(::fieldsOf)) as String?
}
