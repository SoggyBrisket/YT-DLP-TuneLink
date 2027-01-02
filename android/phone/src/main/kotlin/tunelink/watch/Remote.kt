package tunelink.watch

import java.util.concurrent.ConcurrentHashMap
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeoutOrNull
import tunelink.play.Repeat

enum class Reach {
    LOOKING, CONNECTED,

    /** The phone isn't connected to the watch. */
    NO_PHONE,

    /** The phone is there, but TuneLink on it doesn't answer. */
    NO_ANSWER,
}

data class RemoteView(
    val reach: Reach = Reach.LOOKING,
    /** Null until the phone has answered. */
    val now: Now? = null,
    /** Of the song in [now], once they are here. */
    val words: Words? = null,
    /** The small picture of the song in [now], once it is here. */
    val cover: ByteArray? = null,
)

/** The watch's side: what it shows, and its buttons. */
class Remote(
    private val scope: CoroutineScope,
    private val line: Line,
    /** Milliseconds that go on while the watch sleeps. */
    private val clock: () -> Long = { System.nanoTime() / 1_000_000 },
) {
    private val view = MutableStateFlow(RemoteView())
    val state: StateFlow<RemoteView> = view.asStateFlow()

    @Volatile private var phone: String? = null
    @Volatile private var nowAt = 0L
    @Volatile private var heardAt: Long? = null
    private var job: Job? = null

    /** What the person just changed here. The phone's word on it counts again a moment later. */
    private val held = ConcurrentHashMap<Act, Long>()

    /** The last few, by number, so that going back or on in an album asks for nothing. Empty: the phone has none. */
    private val covers = object : LinkedHashMap<Long, ByteArray>(16, 0.75f, true) {
        override fun removeEldestEntry(eldest: MutableMap.MutableEntry<Long, ByteArray>) = size > COVERS
    }

    private fun coverOf(song: Song?): ByteArray? = synchronized(covers) { song?.cover?.let(covers::get) }

    private val answer = MutableStateFlow<Spoken.Answer?>(null)
    /** The phone's answer to what was said last, until [forgetAnswer]. */
    val answered: StateFlow<Spoken.Answer?> = answer.asStateFlow()
    private val words = Channel<String>(Channel.CONFLATED)
    private var answers = 0

    private val volumes = Channel<Pair<Int, String?>>(Channel.CONFLATED)

    /** One after the other, so that they arrive in the order they were pressed. */
    private val presses = Channel<Press>(Channel.UNLIMITED)

    /** The app is in sight. */
    @Synchronized
    fun open() {
        if (job != null) return
        view.update { it.copy(reach = Reach.LOOKING) }
        job = scope.launch {
            launch { for (v in volumes) { send(Press(Act.VOLUME, value = v.first.toLong(), player = v.second)); delay(VOLUME_EVERY) } }
            launch {
                do { val old = presses.tryReceive() } while (old.isSuccess) // too late for what was pressed before
                for (press in presses) send(press)
            }
            launch { for (said in words) tell(said) }
            launch { fetchWords() }
            launch { fetchCovers() }
            keepInTouch()
        }
    }

    @Synchronized
    fun close() {
        job?.cancel()
        job = null
        answer.value = null // old news the next time, and it would lie over the buttons
        val node = phone ?: return
        scope.launch { line.send(node, Paths.BYE, ByteArray(0)) }
    }

    private suspend fun keepInTouch() {
        while (true) {
            val node = line.nodes()?.firstOrNull()?.id
            phone = node
            val asked = clock()
            if (node == null || !line.send(node, Paths.HELLO, ByteArray(0))) {
                view.update { it.copy(reach = Reach.NO_PHONE) }
                delay(AGAIN)
                continue
            }
            withTimeoutOrNull(ANSWER) { while ((heardAt ?: -1) < asked) delay(50) }
            if ((heardAt ?: -1) >= asked) {
                delay(HELLO_EVERY)
            } else {
                view.update { it.copy(reach = Reach.NO_ANSWER) }
                delay(AGAIN)
            }
        }
    }

    /** What the person said. It waits for the phone: the app may just have been opened for it. */
    fun say(said: String) {
        answer.value = null
        words.trySend(said)
    }

    fun forgetAnswer() {
        answer.value = null
    }

    /** Shows [text] as if the phone had said it, also for what goes wrong on the watch. */
    fun show(text: String) {
        answer.value = Spoken.Answer(++answers, text)
    }

    private suspend fun tell(said: String) {
        withTimeoutOrNull(COVER_ANSWER) { while (view.value.reach != Reach.CONNECTED) delay(50) }
        val node = phone
        if (view.value.reach != Reach.CONNECTED || node == null) return show("The phone doesn't answer.")
        val before = answers
        if (!line.send(node, Paths.SAY, said.toByteArray())) return show("The phone can't be reached.")
        withTimeoutOrNull(COVER_ANSWER) { while (answers == before) delay(50) }
        if (answers == before) show("No answer. Is TuneLink on the phone up to date?")
    }

    /** A message from the phone. */
    fun heard(node: String, path: String, data: ByteArray) {
        if (node != phone) return
        when (path) {
            Paths.NOW -> Now.from(data)?.let { new ->
                val time = clock()
                nowAt = time
                heardAt = time
                view.update { old ->
                    val mine = old.now
                    fun isHeld(act: Act) = mine != null && mine.player?.id == new.player?.id && held[act]?.let { time - it < HOLD } == true
                    val now = new.copy(
                        volume = if (isHeld(Act.VOLUME)) mine!!.volume else new.volume,
                        isPlaying = if (isHeld(Act.PLAY)) mine!!.isPlaying else new.isPlaying,
                    )
                    RemoteView(
                        Reach.CONNECTED, now, old.words?.takeIf { it.songId == new.song?.id && new.song.words != null },
                        coverOf(new.song)?.takeIf { it.isNotEmpty() },
                    )
                }
            }
            Paths.SAID -> show(data.toString(Charsets.UTF_8))
            Paths.LYRICS -> Words.from(data)?.let { words ->
                view.update { if (it.now?.song?.id == words.songId) it.copy(words = words) else it }
            }
            Paths.COVER -> Cover.from(data)?.let { cover ->
                synchronized(covers) { covers[cover.number] = cover.jpeg }
                if (cover.jpeg.isNotEmpty()) {
                    view.update { if (it.now?.song?.cover == cover.number) it.copy(cover = cover.jpeg) else it }
                }
            }
        }
    }

    /** Asks for each cover that isn't here yet. The phone may have to load it first, or never get it. */
    private suspend fun fetchCovers() {
        synchronized(covers) { covers.values.removeAll { it.isEmpty() } } // perhaps it can by now
        var last: Long? = null
        var tries = 0
        while (true) {
            val song = view.value.now?.song
            if (song?.cover != last) {
                last = song?.cover
                tries = 0
            }
            val node = phone
            if (song?.cover != null && node != null && coverOf(song) == null && tries < 3) {
                tries++
                line.send(node, Paths.PICTURE, song.id.toByteArray())
                withTimeoutOrNull(COVER_ANSWER) { while (coverOf(song) == null && view.value.now?.song?.cover == last) delay(50) }
            } else {
                delay(200)
            }
        }
    }

    /** Asks for the lyrics of each song that has some, and again if they changed or didn't come. */
    private suspend fun fetchWords() {
        var have: Pair<String, Long>? = null
        while (true) {
            val song = view.value.now?.song
            val want = song?.words?.let { song.id to it }
            if (want == null) {
                have = null
            } else if (want != have || view.value.words == null) {
                val node = phone
                if (node != null) line.send(node, Paths.WORDS, want.first.toByteArray())
                have = want
                withTimeoutOrNull(ANSWER) { while (view.value.words == null) delay(50) }
            }
            withTimeoutOrNull(ANSWER) { while (view.value.now?.song.let { s -> s?.words?.let { s.id to it } } == have) delay(100) }
        }
    }

    /** Where the song is now. */
    fun positionMs(): Long {
        val now = view.value.now ?: return 0
        val ran = if (now.isPlaying && !now.isWaiting) clock() - nowAt else 0
        return (now.positionMs + ran).let { if (now.durationMs > 0) it.coerceAtMost(now.durationMs) else it }
    }

    // --- buttons ---------------------------------------------------------------------------------
    // The watch shows the result at once, and the phone's answer puts it right if it differs.

    fun toggle() {
        val at = positionMs()
        val plays = view.value.now?.isPlaying == true
        nowAt = clock()
        held[Act.PLAY] = clock()
        change { it.copy(isPlaying = !plays, positionMs = at) }
        press(if (plays) Act.PAUSE else Act.PLAY)
    }

    fun next() = press(Act.NEXT)

    /** Changes to this one of [Now.others]. */
    fun control(player: Player) {
        presses.trySend(Press(Act.PLAYER, player = player.id))
    }

    fun previous() = press(Act.PREVIOUS)
    fun like() = press(Act.LIKE)
    fun dislike() = press(Act.DISLIKE)
    fun save() = press(Act.SAVE)
    fun toggleSmart() = press(Act.SMART, if (view.value.now?.isSmart == true) 0 else 1)

    /** Off, all, one, as on the phone. */
    fun nextRepeat() {
        val now = view.value.now?.repeat ?: return
        press(Act.REPEAT, ((now.ordinal + 1) % Repeat.entries.size).toLong())
    }

    fun seekTo(positionMs: Long) {
        nowAt = clock()
        change { it.copy(positionMs = positionMs) }
        press(Act.SEEK, positionMs)
    }

    /** Louder by so many steps, or quieter if below 0. False if it can't. */
    fun turn(steps: Int): Boolean {
        val now = view.value.now ?: return false
        val volume = (now.volume + steps).coerceIn(0, now.loudest)
        if (volume == now.volume) return false
        held[Act.VOLUME] = clock()
        change { it.copy(volume = volume) }
        volumes.trySend(volume to now.player?.id)
        return true
    }

    private fun change(edit: (Now) -> Now) = view.update { it.copy(now = it.now?.let(edit)) }

    private fun press(act: Act, value: Long = 0) {
        val now = view.value.now
        presses.trySend(Press(act, now?.song?.id, value, now?.player?.id))
    }

    private suspend fun send(press: Press) {
        val node = phone
        if (node == null || !line.send(node, Paths.DO, press.toBytes())) view.update { it.copy(reach = Reach.NO_PHONE) }
    }

    private companion object {
        const val HELLO_EVERY = 10_000L
        const val ANSWER = 4_000L
        const val AGAIN = 2_000L
        const val COVER_ANSWER = 15_000L
        const val COVERS = 8
        const val HOLD = 1_200L
        const val VOLUME_EVERY = 80L
    }
}
