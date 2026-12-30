package tunelink.watch

import kotlin.coroutines.CoroutineContext
import kotlin.math.abs
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import tunelink.App
import tunelink.core.Lyrics
import tunelink.play.Place
import tunelink.play.Repeat

/** How loud the phone plays. */
interface Loudness {
    var volume: Int
    val loudest: Int
}

/** Makes a cover small enough for a watch. */
fun interface Shrinker {
    /** A square JPEG of the picture at [address], or null if it can't be had. */
    suspend fun shrink(address: String): ByteArray?
}

/** What the phone knows of a watch, for the person. */
data class WatchView(val name: String, val state: State) {
    enum class State {
        /** Connected to the phone, but TuneLink there hasn't been heard since this app started. */
        SILENT,

        /** TuneLink was open there and isn't now. */
        CLOSED,
        OPEN,

        /** TuneLink there asks, but the answers can't be sent. */
        UNREACHED,
    }
}

/**
 * The phone's side of the watch app. It tells a watch what plays for as long as the app is open there, and
 * does what its buttons say. Without an open watch it does nothing at all.
 */
class WatchDesk(
    private val app: App,
    private val line: Line,
    private val loudness: Loudness,
    private val shrinker: Shrinker,
    /** Where the player has to be called. */
    private val main: CoroutineContext,
    private val clock: () -> Long = { System.nanoTime() / 1_000_000 },
) {
    private class Watch(var seen: Long, var sent: Now? = null, var sentAt: Long = 0, var isReached: Boolean = true)

    /** Only [serve] and [heard] touch it, and both hold it while they do. */
    private val watches = HashMap<String, Watch>()
    private val heardOf = HashSet<String>()
    private var isServing = false
    private val changed = Channel<Unit>(Channel.CONFLATED)

    private var lyricsOf: Triple<String, Long, Long?>? = null

    /** The watches that are connected to this phone. Null if it has nothing to do with any. */
    suspend fun look(): List<WatchView>? = line.nodes()?.map { (id, name) ->
        synchronized(watches) {
            val open = watches[id]
            val state = when {
                open != null && !open.isReached -> WatchView.State.UNREACHED
                open != null -> WatchView.State.OPEN
                id in heardOf -> WatchView.State.CLOSED
                else -> WatchView.State.SILENT
            }
            WatchView(name, state)
        }
    }

    /** A message from the watch [node]. May be called from any thread. */
    fun heard(node: String, path: String, data: ByteArray) {
        when (path) {
            Paths.HELLO -> greet(node, isFresh = true)
            Paths.BYE -> synchronized(watches) { watches.remove(node) }
            Paths.DO -> Press.from(data)?.let { press ->
                app.scope.launch(main) {
                    press(press)
                    greet(node, isFresh = false)
                }
            }
            Paths.WORDS -> app.scope.launch {
                val id = data.toString(Charsets.UTF_8)
                line.send(node, Paths.LYRICS, Words(id, app.extras.lyrics(id)).toBytes())
            }
            Paths.PICTURE -> app.scope.launch {
                val id = data.toString(Charsets.UTF_8)
                val track = app.player.state.value.queue.find { it.id == id } ?: return@launch
                val address = app.extras.pictureOf(track) ?: return@launch
                val small = shrinker.shrink(address)?.takeIf { it.size <= Cover.MAX_BYTES }
                line.send(node, Paths.COVER, Cover(numberOf(address), small ?: ByteArray(0)).toBytes())
            }
        }
    }

    private fun greet(node: String, isFresh: Boolean) {
        synchronized(watches) {
            val watch = watches.getOrPut(node) { Watch(0) }
            watch.seen = clock()
            heardOf += node
            if (isFresh) watch.sent = null // it asks because it wants to know
            if (!isServing) {
                isServing = true
                app.scope.launch { serve() }
            }
        }
        changed.trySend(Unit)
    }

    private suspend fun serve() {
        while (true) {
            val open = synchronized(watches) {
                watches.values.removeAll { clock() - it.seen > SILENCE }
                if (watches.isEmpty()) isServing = false
                watches.toMap()
            }
            if (open.isEmpty()) return
            val now = now()
            val time = clock()
            for ((node, watch) in open) {
                if (!isNews(watch, now, time)) continue
                val before = watch.sent
                watch.sent = now
                watch.sentAt = time
                watch.isReached = line.send(node, Paths.NOW, now.toBytes())
                if (!watch.isReached && watch.sent === now) watch.sent = before
            }
            withTimeoutOrNull(EVERY) { changed.receive() }
        }
    }

    /** The watch lets the time run by itself, so only a jump is worth a message. */
    private fun isNews(watch: Watch, now: Now, time: Long): Boolean {
        val old = watch.sent ?: return true
        if (old.copy(positionMs = 0) != now.copy(positionMs = 0)) return true
        val runs = old.isPlaying && !old.isWaiting
        return abs(old.positionMs + (if (runs) time - watch.sentAt else 0) - now.positionMs) > JUMP
    }

    private suspend fun now(): Now {
        val (state, position) = withContext(main) { app.player.state.value to app.player.positionMs }
        val song = state.track?.let { t ->
            Song(
                t.id, t.title, t.artists.joinToString(", "), app.library.view.value.score(t.id), app.isUnsaved(t.id),
                wordsOf(t.id), app.extras.pictureOf(t)?.let(::numberOf),
            )
        }
        return Now(
            song, state.isPlaying, state.isWaiting, position.coerceAtLeast(0), state.durationMs, state.repeat,
            state.isSmart, (state.coming?.track ?: state.queue.getOrNull(state.index + 1))?.title, loudness.volume, loudness.loudest,
            app.settings.theme.state.value,
        )
    }

    /** Asks the store only when there may be new ones. */
    private suspend fun wordsOf(id: String): Long? {
        val rev = app.extras.rev.value
        lyricsOf?.let { (song, at, words) -> if (song == id && at == rev) return words }
        return app.extras.lyrics(id)?.let(::fingerprint).also { lyricsOf = Triple(id, rev, it) }
    }

    /** Saved covers are named by what is in them, so this changes with the picture. */
    private fun numberOf(address: String) = address.hashCode().toLong()

    private fun fingerprint(lyrics: Lyrics) = lyrics.hashCode().toLong()

    private fun press(press: Press) {
        val player = app.player
        val state = player.state.value
        val shown = state.queue.find { it.id == press.songId }
        when (press.act) {
            Act.PLAY -> when {
                state.track == null -> player.playSmart(Place.LIBRARY)
                !state.isPlaying -> player.toggle()
            }
            Act.PAUSE -> if (state.isPlaying) player.toggle()
            Act.NEXT -> if (state.track != null) player.next()
            Act.PREVIOUS -> if (state.track != null) player.previous()
            Act.LIKE -> shown?.let { app.vote(it, like = true) }
            Act.DISLIKE -> shown?.let { app.vote(it, like = false) }
            Act.SAVE -> shown?.takeIf { app.isUnsaved(it.id) }?.let(app::save)
            Act.SMART -> if (state.track != null && state.isSmart != (press.value == 1L)) player.toggleSmart()
            Act.REPEAT -> Repeat.entries.getOrNull(press.value.coerceIn(-1, 100).toInt())?.let(player::setRepeat)
            Act.VOLUME -> loudness.volume = press.value.coerceIn(0, loudness.loudest.toLong()).toInt()
            Act.SEEK -> if (state.track?.id == press.songId) {
                player.seekTo(press.value.coerceIn(0, state.durationMs.coerceAtLeast(0)))
            }
        }
    }

    private companion object {
        /** The watch says hello every 10 seconds while the app is open there. */
        const val SILENCE = 25_000L
        const val EVERY = 500L
        const val JUMP = 1_500L
    }
}
