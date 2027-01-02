package tunelink.watch

import java.io.IOException
import java.util.concurrent.ConcurrentHashMap
import kotlin.coroutines.CoroutineContext
import kotlin.math.abs
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import tunelink.App
import tunelink.core.Lyrics
import tunelink.core.Track
import tunelink.media.MediaFailed
import tunelink.media.Source
import tunelink.play.Place
import tunelink.play.Repeat
import tunelink.update.Step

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
data class WatchView(
    val id: String,
    val name: String,
    val state: State,
    /** Null until the watch app says it. Older ones never do. */
    val version: WatchVersion? = null,
) {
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
 *
 * While a PC that is linked to the phone plays, the watch is about that PC. It belongs to whatever started
 * playing last, or was chosen on the watch since.
 */
class WatchDesk(
    private val app: App,
    private val line: Line,
    private val loudness: Loudness,
    private val shrinker: Shrinker,
    /** Where the player has to be called. */
    private val main: CoroutineContext,
    /** Milliseconds that go on while the phone sleeps. */
    private val clock: () -> Long = { System.nanoTime() / 1_000_000 },
) {
    private class Watch(var seen: Long, var sent: Now? = null, var sentAt: Long = 0, var isReached: Boolean = true)

    /** Only [serve] and [heard] touch it, and both hold it while they do. */
    private val watches = HashMap<String, Watch>()
    private val heardOf = HashSet<String>()
    private var isServing = false
    private val changed = Channel<Unit>(Channel.CONFLATED)

    private val computers = Computers(app.devices, clock) { changed.trySend(Unit) }
    @Volatile private var phoneStarted: Long? = null

    /** The id of a device that the person chose on the watch, and when. */
    @Volatile private var chosen: Pair<String, Long>? = null

    init {
        app.scope.launch {
            var quietSince: Long? = null
            app.player.state.map { it.isPlaying }.distinctUntilChanged().collect { plays ->
                val time = clock()
                // One song after the other is no new start.
                if (!plays) quietSince = time
                else if (phoneStarted == null || quietSince.let { it != null && time - it > BREATH }) phoneStarted = time
            }
        }
    }

    /** What the watches said last about their version, and when. Used from any thread. */
    private val versions = ConcurrentHashMap<String, Pair<WatchVersion, Long>>()
    private val askedAt = ConcurrentHashMap<String, Long>()

    /** Has TuneLink on the watch [node] update itself, also while it is closed there. */
    fun update(node: String) {
        val before = versions[node]?.first ?: return
        versions[node] = before.copy(step = Step.CHECKING, bytes = 0, problem = null) to clock()
        askedAt[node] = clock()
        app.scope.launch {
            if (!line.send(node, Paths.UPDATE, UpdateAsk(isGo = true).toBytes())) {
                versions[node] = before.copy(step = Step.NONE, problem = "The watch can't be reached. Is it close to the phone?") to clock()
            }
        }
    }

    /** Asks for it now and then, and more often while an update runs: the new app answers after the old one ended. */
    private fun versionOf(node: String): WatchVersion? {
        val time = clock()
        val (known, at) = versions[node] ?: (null to time)
        val isBusy = known != null && known.step != Step.NONE
        if (askedAt[node].let { it == null || time - it > if (isBusy) ASK_BUSY else ASK }) {
            askedAt[node] = time
            app.scope.launch { line.send(node, Paths.UPDATE, UpdateAsk(isGo = false).toBytes()) }
        }
        if (isBusy && time - at > LOST) {
            versions.remove(node)
            return null
        }
        return known
    }

    /** The PC that the watch is about, or null for this phone. */
    private fun shown(): Computers.Pc? {
        val pcs = computers.all()
        fun turn(id: String, started: Long?) =
            maxOf(started ?: Long.MIN_VALUE, chosen?.takeIf { it.first == id }?.second ?: Long.MIN_VALUE)
        val last = pcs.maxByOrNull { turn(it.id, it.startedAt) } ?: return null
        if (turn(last.id, last.startedAt) <= turn(Player.PHONE, phoneStarted)) return null
        if (!computers.isGone(last)) return last
        // Whatever still plays is of more use than a PC that can't be reached.
        if (app.player.state.value.isPlaying) return null
        return pcs.find { it.now.isPlaying && !computers.isGone(it) } ?: last
    }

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
            WatchView(id, name, state, versionOf(id))
        }
    }

    /** A message from the watch [node]. May be called from any thread. */
    fun heard(node: String, path: String, data: ByteArray) {
        when (path) {
            Paths.HELLO -> greet(node, isFresh = true)
            Paths.BYE -> synchronized(watches) { watches.remove(node) }
            Paths.VERSION -> WatchVersion.from(data)?.let {
                versions[node] = it to clock()
                synchronized(watches) { heardOf += node }
            }
            Paths.DO -> Press.from(data)?.let { press ->
                app.scope.launch(main) {
                    press(press)
                    greet(node, isFresh = false)
                }
            }
            Paths.WORDS -> app.scope.launch {
                val id = data.toString(Charsets.UTF_8)
                val pc = shown()?.takeIf { it.now.song?.id == id }
                val lyrics = try {
                    if (pc == null) app.extras.lyrics(id) else app.devices.lyrics(pc.peer, id)
                } catch (_: IOException) {
                    return@launch // the watch asks again
                }
                line.send(node, Paths.LYRICS, Words(id, lyrics).toBytes())
            }
            Paths.SAY -> {
                greet(node, isFresh = false) // someone is there, and the PCs are asked what they play
                app.scope.launch {
                    val answer = say(data.toString(Charsets.UTF_8).take(MAX_SAID))
                    line.send(node, Paths.SAID, answer.toByteArray())
                }
            }
            Paths.PICTURE -> app.scope.launch {
                val id = data.toString(Charsets.UTF_8)
                val track = app.player.state.value.queue.find { it.id == id }
                    ?: computers.all().firstNotNullOfOrNull { pc -> pc.track?.takeIf { it.id == id } } ?: return@launch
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
                app.devices.isWatched = true
                app.scope.launch { serve() }
            }
        }
        changed.trySend(Unit)
    }

    private suspend fun serve() {
        while (true) {
            val open = synchronized(watches) {
                watches.values.removeAll { clock() - it.seen > SILENCE }
                if (watches.isEmpty()) {
                    isServing = false
                    app.devices.isWatched = false
                    computers.leave()
                }
                watches.toMap()
            }
            if (open.isEmpty()) return
            computers.ask()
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
        val pc = shown()
        val reached = computers.all().filterNot(computers::isGone)
        if (pc == null && reached.isEmpty()) return ofPhone()
        val players = (listOf(Player(Player.PHONE, "Phone")) + reached.map { it.player })
        val player = pc?.player ?: players.first()
        val isGone = pc != null && pc !in reached
        // One that is gone plays nothing, also for a watch app that doesn't know the word.
        val now = if (pc == null) ofPhone() else if (isGone) Now(theme = app.settings.theme.state.value) else of(pc)
        return now.copy(player = player, others = players.filter { it.id != player.id }, isGone = isGone)
    }

    private fun of(pc: Computers.Pc): Now {
        val now = pc.now
        val runs = now.isPlaying && !now.isWaiting
        return now.copy(
            song = now.song?.copy(cover = pc.track?.let(app.extras::pictureOf)?.let(::numberOf)),
            positionMs = now.positionMs + if (runs) clock() - pc.heardAt else 0,
            theme = app.settings.theme.state.value,
        )
    }

    private suspend fun ofPhone(): Now {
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

    /** Does what the person said to the watch, and answers in a few words. */
    private suspend fun say(words: String): String {
        val spoken = Spoken.from(words) ?: return "I didn't get “$words”. Try “pause”, “next” or “play” and a name."
        app.library.view.first { it.isLoaded }
        // Right after the watch opened, a PC that plays may not have answered yet.
        withTimeoutOrNull(FIRST_WORD) { do delay(100) while (computers.isAwaited()) }
        val pc = shown()
        if (pc != null && computers.isGone(pc)) return "${pc.peer.name} can't be reached."
        if (spoken is Spoken.PlayNamed) {
            if (pc != null) return "Songs can only be picked on the phone. Choose Phone on the watch first."
            return playNamed(spoken)
        }
        val now = if (pc == null) ofPhone() else of(pc)
        val song = now.song
        if (song == null && spoken !is Spoken.Resume) return "Nothing is playing."
        fun act(act: Act, value: Long = 0) = Press(act, song?.id, value, pc?.id ?: Player.PHONE)
        val (press, answer) = when (spoken) {
            Spoken.Resume -> act(Act.PLAY) to "Playing"
            Spoken.Pause -> act(Act.PAUSE) to "Paused"
            Spoken.Next -> act(Act.NEXT) to "Next song"
            Spoken.Previous -> act(Act.PREVIOUS) to "Going back"
            Spoken.Like -> act(Act.LIKE) to "Liked ${song?.title}"
            Spoken.Dislike -> act(Act.DISLIKE) to "Disliked ${song?.title}"
            Spoken.Save -> {
                if (song?.isUnsaved != true) return "That song is saved already."
                act(Act.SAVE) to "Saving ${song.title}"
            }
            is Spoken.Smart -> act(Act.SMART, if (spoken.isOn) 1 else 0) to "Smart shuffle ${if (spoken.isOn) "on" else "off"}"
            is Spoken.Again -> act(Act.REPEAT, spoken.repeat.ordinal.toLong()) to when (spoken.repeat) {
                Repeat.OFF -> "Repeat off"
                Repeat.ALL -> "Repeating the queue"
                Repeat.ONE -> "Repeating this song"
            }
            is Spoken.Louder -> {
                val step = (now.loudest / 5).coerceAtLeast(1)
                val volume = (now.volume + if (spoken.isLouder) step else -step).coerceIn(0, now.loudest)
                act(Act.VOLUME, volume.toLong()) to if (spoken.isLouder) "Louder" else "Quieter"
            }
            is Spoken.PlayNamed -> error("done above")
        }
        withContext(main) { press(press) }
        changed.trySend(Unit)
        return answer
    }

    /** From the library if it is there, or else from a search on YouTube Music. */
    private suspend fun playNamed(asked: Spoken.PlayNamed): String {
        val found = find(app.library.view.value, asked)
        if (found != null) {
            withContext(main) {
                if (found.isShuffled) app.player.playSmart(found.place)
                else app.player.play(found.tracks, found.index, found.place)
            }
            return "Playing ${found.said}"
        }
        if (asked.only == Spoken.Only.PLAYLIST) return "There is no playlist called “${asked.name}”."
        val songs = try {
            app.youtube.search(asked.name, Source.YOUTUBE_MUSIC)
        } catch (e: MediaFailed) {
            return "Couldn't search for “${asked.name}”: ${e.message}"
        }
        val first = songs.firstOrNull() ?: return "Nothing was found for “${asked.name}”."
        withContext(main) { app.player.play(songs, 0, Place(null, "Search: ${asked.name}", songs, isSearch = true)) }
        return "Playing ${first.title}" + first.artists.firstOrNull()?.let { " by $it" }.orEmpty() + " from YouTube Music"
    }

    private fun press(press: Press) {
        if (press.act == Act.PLAYER) {
            press.player?.let { chosen = it to clock() }
            return
        }
        if (press.player != Player.PHONE) {
            // An older watch app doesn't say which device it means.
            val pc = if (press.player == null) shown() else computers.all().find { it.id == press.player } ?: return
            if (pc != null) return computers.press(pc, press)
        }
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
            Act.PLAYER -> Unit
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
        const val FIRST_WORD = 2_500L
        const val MAX_SAID = 200
        const val BREATH = 2_000L
        const val ASK = 60_000L
        const val ASK_BUSY = 10_000L

        /** An updating watch that is silent for so long won't say more. */
        const val LOST = 120_000L
    }
}
