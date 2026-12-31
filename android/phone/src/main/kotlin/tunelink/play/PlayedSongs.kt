package tunelink.play

import java.io.File
import java.io.IOException
import java.io.InterruptedIOException
import java.io.RandomAccessFile
import java.nio.file.Files
import java.nio.file.StandardCopyOption.REPLACE_EXISTING
import java.util.UUID
import java.util.concurrent.TimeUnit
import java.util.concurrent.locks.ReentrantLock
import kotlin.concurrent.withLock
import kotlin.math.ceil
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.DelicateCoroutinesApi
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.runInterruptible
import kotlinx.coroutines.withContext
import tunelink.core.Json
import tunelink.core.Track
import tunelink.media.MediaFailed
import tunelink.media.asObject

/**
 * Songs that are played without being saved. The PC's twin is media/played.py.
 *
 * A song plays while it is still arriving. Its copy stays here for a while, so that hearing it again or
 * saving it doesn't ask YouTube a second time. The last ones are kept, also after a restart. They are
 * not in the library, and the PC doesn't see them.
 *
 * At most one song is fetched at a time for playing. One that nobody waits for any more is stopped.
 */
class PlayedSongs(
    private val scope: CoroutineScope,
    private val root: File,
    /** While someone skips on faster than this, nothing is fetched. */
    private val settleMillis: Long = 800,
    /** How many stay. After it has become less, call [trim]. */
    private val keep: () -> Int = { KEEP },
    /**
     * Writes one file into the empty folder, from its start to its end, and returns it. Tells its full size
     * only if that is certain.
     */
    private val fetch: suspend (Track, File, Arrival) -> File,
) {
    /** What is told about a song on its way: how much of it is here, and its size. */
    interface Arrival : (Long, Long?) -> Unit {
        /** YouTube holds it back for so long, because of the ads before it. */
        fun held(millis: Long)
    }

    /** One song: on its way, here, or failed. Change it only with [change]. */
    class Copy internal constructor(val track: Track, internal val folder: File, file: File? = null) {
        private val lock = ReentrantLock()
        private val changed = lock.newCondition()
        @Volatile internal var file: File? = file
        @Volatile internal var arrived = 0L
        @Volatile internal var size: Long? = file?.length()
        @Volatile internal var isDone = file != null

        /** On System.nanoTime's clock. */
        @Volatile internal var heldUntil: Long? = null
        @Volatile internal var problem: IOException? = null

        /** How many wait for it to save it, so it isn't stopped or thrown away. */
        internal var savers = 0
        internal var job: Job? = null
        internal val isArriving get() = !isDone && problem == null

        internal fun change(what: Copy.() -> Unit) = lock.withLock {
            what()
            changed.signalAll()
        }

        /** Until something changed, or for a moment, because the file grows without a word. */
        internal fun waitABit() {
            lock.withLock { changed.await(LOOK_MILLIS, TimeUnit.MILLISECONDS) }
        }
    }

    private val lock = Any()
    private val copies = LinkedHashMap<String, Copy>() // the one played last at the end
    private val ending = HashSet<Copy>() // stopped, but not over yet. Nobody gets these any more
    private var wanted = emptySet<String>() // what plays now, and what comes next
    private var first: String? = null // goes before all others, which aren't asked for meanwhile
    private var lastAsked = 0L
    private val now = MutableStateFlow<Map<String, Track>>(emptyMap())

    /** The songs that are here or on their way, by id. */
    val state: StateFlow<Map<String, Track>> = now.asStateFlow()

    init {
        load()
    }

    /** All of it is here. */
    fun isHere(trackId: String): Boolean = find(trackId)?.isDone == true

    /** Enough of it is here to play at once. */
    fun canStart(trackId: String): Boolean =
        find(trackId)?.let { it.isDone || it.isArriving && it.size != null && it.file != null && it.arrived >= START } == true

    /** For how many seconds YouTube still holds it back, or 0. */
    fun heldSeconds(trackId: String): Int {
        val until = find(trackId)?.takeIf { it.isArriving && it.arrived == 0L }?.heldUntil ?: return 0
        return ceil((until - System.nanoTime()) / 1e9).toInt().coerceAtLeast(0)
    }

    fun find(trackId: String): Copy? = synchronized(lock) { copies[trackId] }

    /** Its copy. Fetches the song unless it is here or on its way. */
    @OptIn(DelicateCoroutinesApi::class) // atomic, so that a copy stopped before it began is cleared away too
    fun get(track: Track): Copy = synchronized(lock) {
        copies[track.id]?.let { return it }
        val time = System.nanoTime() / 1_000_000
        val isQuick = lastAsked != 0L && time - lastAsked < settleMillis
        lastAsked = time
        wanted = wanted + track.id
        val copy = Copy(track, File(root, UUID.randomUUID().toString()))
        copies[track.id] = copy
        copy.job = scope.launch(Dispatchers.IO, CoroutineStart.ATOMIC) { run(copy, isQuick) }
        show()
        copy
    }

    /** Like [get], but blocks while another song goes first. Stop it by interrupting the thread. */
    fun getInTurn(track: Track): Copy = waiting {
        while (true) {
            synchronized(lock) { if (first == null || first == track.id || track.id in copies) return get(track) }
            Thread.sleep(LOOK_MILLIS)
        }
        @Suppress("UNREACHABLE_CODE") error("")
    }

    /** What plays now and next. Anything else that is on its way is stopped. One can go [first]. */
    fun only(ids: Set<String>, first: String? = null): Unit = synchronized(lock) {
        this.first = first
        wanted = ids
        val unwanted = copies.values.filter { it.isArriving && it.track.id !in ids && it.savers == 0 }
        if (unwanted.isEmpty()) return
        for (copy in unwanted) {
            // Off the list at once, so that someone who comes back doesn't get this one.
            copies -= copy.track.id
            ending += copy
            copy.job?.cancel()
        }
        show()
    }

    /** It has started to play. */
    fun heard(trackId: String): Unit = synchronized(lock) {
        if (copies.keys.lastOrNull() == trackId) return
        copies[trackId] = copies.remove(trackId) ?: return
        save()
    }

    /**
     * Opens a copy for the player. Reading waits for what hasn't arrived. Blocks until the size of the song is
     * known; stop it by interrupting the thread.
     */
    fun open(copy: Copy): SongReader {
        waiting { while (copy.isArriving && (copy.size == null || copy.file == null)) copy.waitABit() }
        copy.problem?.let { throw it }
        return Reader(copy)
    }

    /** Puts another copy into [folder], once it is all here. Null if there is none. */
    suspend fun copyTo(trackId: String, folder: File, onProgress: (Long, Long?) -> Unit): File? {
        val copy = synchronized(lock) {
            copies[trackId]?.takeIf { it.isDone || it.job?.isCancelled != true }?.also { it.savers++ }
        } ?: return null
        try {
            while (copy.isArriving) {
                onProgress(copy.arrived, copy.size)
                delay(LOOK_MILLIS)
            }
            copy.problem?.let { if (it is Stopped) return null else throw it }
            val from = copy.file!!
            return runInterruptible(Dispatchers.IO) {
                if (!from.isFile) null else File(folder, from.name).also { Files.copy(from.toPath(), it.toPath(), REPLACE_EXISTING) }
            }
        } finally {
            synchronized(lock) {
                copy.savers--
                only(wanted, first)
                dropAllBut(keep())
            }
        }
    }

    /** How many are here, and their size. */
    fun size(): Pair<Int, Long> = synchronized(lock) {
        copies.values.filter { it.isDone }.let { here -> here.size to here.sumOf { it.size ?: 0 } }
    }

    /** Drops the oldest of those that are too many. */
    fun trim() = synchronized(lock) { dropAllBut(keep()) }

    /** All but what plays now and next. */
    fun clear() = synchronized(lock) { dropAllBut(0) }

    // --- fetching ------------------------------------------------------------------------------

    private suspend fun run(copy: Copy, isQuick: Boolean) {
        try {
            if (isQuick) delay(settleMillis)
            while (!isTurnOf(copy)) delay(LOOK_MILLIS)
            if (!copy.folder.mkdirs()) throw MediaFailed("There is no room for this song.")
            val file = fetch(copy.track, copy.folder, object : Arrival {
                override fun invoke(done: Long, total: Long?) {
                    val growing = copy.folder.listFiles()?.firstOrNull()
                    copy.change {
                        arrived = done
                        size = total
                        this.file = growing
                    }
                }

                override fun held(millis: Long) {
                    copy.heldUntil = System.nanoTime() + millis * 1_000_000
                }
            })
            synchronized(lock) {
                ending -= copy
                if (copies.getOrPut(copy.track.id) { copy } !== copy) {
                    throw CancellationException() // it was stopped too late, and is being fetched again
                }
                copy.change {
                    this.file = file
                    size = file.length()
                    isDone = true
                }
                dropAllBut(keep())
            }
        } catch (e: Exception) {
            withContext(NonCancellable) {
                synchronized(lock) {
                    if (copies[copy.track.id] === copy) copies -= copy.track.id
                    show()
                }
                copy.change {
                    problem = when (e) {
                        is CancellationException -> Stopped()
                        is IOException -> e
                        else -> MediaFailed("The song could not be loaded.")
                    }
                }
                copy.folder.deleteRecursively() // whoever still reads the file can go on
                synchronized(lock) { ending -= copy }
            }
            if (e is CancellationException) throw e
        }
    }

    /** One after the other. A copy that is being saved counts as a download instead. */
    private fun isTurnOf(copy: Copy) = synchronized(lock) {
        ending.isEmpty() && copies.values.takeWhile { it !== copy }.none { it.isArriving && it.savers == 0 }
    }

    // --- what stays ----------------------------------------------------------------------------

    /** With [lock]. The one played longest ago goes first, and never one that plays, comes next or is being saved. */
    private fun dropAllBut(keep: Int) {
        val here = copies.values.filter { it.isDone }
        here.filter { it.track.id !in wanted && it.savers == 0 }.take(maxOf(0, here.size - keep)).forEach {
            copies -= it.track.id
            it.folder.deleteRecursively()
        }
        save()
        show()
    }

    private fun show() {
        now.value = copies.mapValues { it.value.track }
    }

    private val index get() = File(root, "played.json")

    private fun save() {
        val songs = copies.values.filter { it.isDone }.map { c ->
            val t = c.track
            mapOf(
                "id" to t.id, "title" to t.title, "artists" to t.artists, "album" to t.album, "duration_ms" to t.durationMs,
                "thumbnail_url" to t.thumbnailUrl, "year" to t.year, "path" to "${c.folder.name}/${c.file!!.name}",
            )
        }
        try {
            root.mkdirs()
            val new = File(root, "played.new")
            new.writeText(Json.write(mapOf("songs" to songs)))
            Files.move(new.toPath(), index.toPath(), REPLACE_EXISTING)
        } catch (_: IOException) {
            // No room. The songs that play don't need it, only the next start of the app.
        }
    }

    /** What an earlier run kept. Everything else in the folder is left over from it. */
    private fun load() {
        try {
            for (entry in Json.parse(index.readText()).asObject()!!["songs"] as List<*>) {
                val s = entry.asObject()!!
                val file = File(root, s["path"] as String)
                if (!file.isFile) continue
                val track = Track(
                    s["id"] as String, s["title"] as String, (s["artists"] as List<*>).map { it as String },
                    s["album"] as String?, s["duration_ms"] as Long?, s["thumbnail_url"] as String?, (s["year"] as Long?)?.toInt(),
                )
                copies[track.id] = Copy(track, file.parentFile!!, file)
            }
        } catch (_: Exception) {
            // There is none yet, or it was damaged. Then these songs are fetched again.
        }
        val kept = copies.values.mapTo(HashSet()) { it.folder.name }
        root.listFiles { f -> f.isDirectory && f.name !in kept }?.forEach { it.deleteRecursively() }
        show()
    }

    private class Stopped : IOException("The song was stopped.")

    private class Reader(private val copy: Copy) : SongReader {
        private val file = RandomAccessFile(copy.file!!, "r")
        override val size = copy.size!!

        override fun read(position: Long, into: ByteArray, offset: Int, length: Int): Int = waiting {
            if (position >= size) return -1
            while (true) {
                val isArriving = copy.isArriving // before looking, or its last piece could be missed
                file.seek(position)
                val n = file.read(into, offset, length)
                if (n > 0) return n
                if (!isArriving) copy.problem?.let { throw it } ?: return -1
                copy.waitABit()
            }
            @Suppress("UNREACHABLE_CODE") -1
        }

        override fun close() = file.close()
    }

    companion object {
        const val KEEP = 15 // unless the person chose another number

        /** What can be chosen, in steps of [KEEP_STEP]. The same as in media/played.py. */
        val KEEP_CHOICE = 5..100
        const val KEEP_STEP = 5

        fun checked(keep: Int?) = keep?.coerceIn(KEEP_CHOICE) ?: KEEP

        /** So many bytes sound for some 10 seconds, and arrive faster than that. */
        const val START = 192 * 1024L
        private const val LOOK_MILLIS = 100L

        private inline fun <T> waiting(work: () -> T): T = try {
            work()
        } catch (_: InterruptedException) {
            throw InterruptedIOException()
        }
    }
}
