package tunelink.play

import java.io.IOException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import tunelink.core.Track
import tunelink.media.Refused

/** One song in a queue. The same song can be there twice, so entries are told apart by which object they are. */
class Entry(val track: Track, val origin: Origin = Origin.LIST)

enum class Origin {
    LIST,

    /** Put there by hand. */
    QUEUED,

    /** Drawn by smart shuffle. */
    DRAWN,

    /** A saved song that fills the silence. */
    FILLER,
}

/** A queue, and where in it to go on. */
class Plan(
    entries: List<Entry>,
    var index: Int,
    val place: Place,
    var isSmart: Boolean = false,
    /** The person picked this very song, so another one doesn't do. */
    val isChosen: Boolean = false,
) {
    val entries = entries.toMutableList()
    val track: Track get() = entries[index].track

    fun at(index: Int, isChosen: Boolean = false) = Plan(entries, index, place, isSmart, isChosen)
}

/** What plays the queue. */
interface Deck {
    val entries: List<Entry>
    val index: Int
    val current: Entry?

    /** Music can be heard now. */
    val isSounding: Boolean

    /** It would go on by itself: nobody paused it. */
    val isOn: Boolean

    /** Doesn't go on to the next song. */
    var stopsAfterThis: Boolean

    /** Takes this queue, and starts there. */
    fun start(plan: Plan, play: Boolean)

    /** Goes to another song of its queue. */
    fun jump(index: Int, play: Boolean)

    /** Puts these in place of all that comes after this song. */
    fun follow(entries: List<Entry>)
    fun add(index: Int, entry: Entry)
    fun remove(index: Int)

    /** Stays on this song, in silence. Play tries again. */
    fun rest()
}

/**
 * No silence while a song is on its way: what plays goes on until the picked song can start. If nothing plays, a
 * saved song fills in. The PC's twin is in ui/player.py.
 *
 * Until then the picked song waits in a queue of its own, the [plan]. Call everything on the main thread, which is
 * also where [scope] has to work.
 */
class Waiting(
    private val scope: CoroutineScope,
    private val deck: Deck,
    private val outside: Outside,
    private val fillAfterMillis: Long = 2_000,
) {
    interface Outside {
        /** It can start now, without asking YouTube. */
        fun canStart(track: Track): Boolean

        /** Gets the song, until it can start. */
        suspend fun prepare(track: Track)

        /** This song goes before all others on their way, or none does. */
        fun goesFirst(track: Track?)

        /** For how long YouTube still holds the song back, or 0. */
        fun heldSeconds(track: Track): Int

        /** A saved song to fill the silence before that one. Null if there is none, or the person doesn't want it. */
        suspend fun filler(before: Track): Track?

        /** Another song of smart shuffle, or null. */
        suspend fun draw(): Track?

        /** The queue that plays, as a plan. */
        fun current(): Plan

        /** The queue is about to be this one. */
        fun enters(plan: Plan)

        /** [coming] or what follows has changed. */
        fun changed()
        fun say(text: String)
    }

    /** What to play once its song can start. */
    var plan: Plan? = null
        private set
    var isFilling = false
        private set
    val isOn get() = plan != null

    private var job: Job? = null
    private var filling: Job? = null
    private var loads: Entry? = null

    /** Something else than the person stopped the music, such as headphones that were pulled out. */
    private var isSilenced = false
    private var failures = 0

    /** For the screens. */
    val coming: Coming?
        get() = plan?.let { Coming(it.track, if (isFilling) Meanwhile.SAVED_SONG else Meanwhile.THIS_SONG) }
            ?: loads?.let { Coming(it.track, Meanwhile.NOTHING) }

    /** The person picked this. */
    fun pick(plan: Plan) = pick(plan, play = true)

    private fun pick(plan: Plan, play: Boolean) {
        failures = 0
        go(plan, play)
    }

    /** Paused means silence, also after Next. But a song that only filled in is paused to get rid of it. */
    private val goesOn get() = if (isFilling) !isSilenced else deck.isOn

    private fun go(plan: Plan, play: Boolean) {
        if (!deck.isSounding || outside.canStart(plan.track)) return enter(plan, play)
        await(plan) { if (isFilling) showWhatFollows(plan) }
    }

    /** [meanwhile] changes what plays until then. */
    private fun await(plan: Plan, meanwhile: () -> Unit) {
        this.plan = plan
        loads = null
        outside.goesFirst(plan.track)
        meanwhile()
        deck.stopsAfterThis = true
        job?.cancel()
        job = scope.launch {
            try {
                outside.prepare(plan.track)
            } catch (e: IOException) {
                return@launch if (this@Waiting.plan === plan) failed(plan, e) else Unit
            }
            if (this@Waiting.plan === plan) enter(plan, goesOn)
        }
        outside.changed()
    }

    private fun showWhatFollows(plan: Plan) = deck.follow(plan.entries.drop(plan.index))

    private fun enter(plan: Plan, play: Boolean) {
        end()
        outside.enters(plan)
        if (deck.entries == plan.entries) deck.jump(plan.index, play) else deck.start(plan, play)
        outside.goesFirst(null) // only now, or the song would be stopped if it isn't all here
        outside.changed()
    }

    private fun end() {
        job?.cancel()
        filling?.cancel()
        plan = null
        loads = null
        isFilling = false
        isSilenced = false
        deck.stopsAfterThis = false
    }

    /** What plays goes on. If nothing does, the song stays, and Play tries again. */
    fun cancel() {
        val wasLoading = loads != null
        val wasFilling = isFilling
        end()
        if (wasFilling) {
            deck.follow(emptyList())
            outside.enters(Plan(deck.entries, deck.index, outside.current().place))
        }
        if (wasLoading) deck.rest()
        outside.goesFirst(null)
        outside.changed()
    }

    private fun failed(plan: Plan, e: IOException) {
        outside.say("Couldn't get “${plan.track.title}”: ${e.message ?: "it couldn't be played."}")
        val after = if (plan.isChosen || e is Refused || ++failures >= MAX_FAILURES) null else plan.following(false)
        if (after != null) return go(plan.at(after), goesOn)
        if (isFilling) deck.follow(plan.entries.drop(plan.index + 1)) // these can still come
        end()
        outside.goesFirst(null)
        outside.changed()
    }

    private fun Plan.following(repeats: Boolean) = when {
        index + 1 < entries.size -> index + 1
        repeats -> 0
        else -> null
    }

    /** The song after the one that is waited for, or else after the one that plays. */
    fun next(repeats: Boolean) {
        val now = plan ?: outside.current().also { if (it.entries.isEmpty()) return }
        now.following(repeats && !now.isSmart)?.let { return pick(now.at(it), goesOn) }
        if (!now.isSmart) return
        val before = plan
        scope.launch {
            // Until now it wasn't played, so it could be drawn again.
            val drawn = (1..DRAWS).firstNotNullOfOrNull { _ -> outside.draw()?.takeIf { it.id != now.track.id } }
            if (drawn == null || plan !== before) return@launch
            val entries = now.entries + Entry(drawn, Origin.DRAWN)
            pick(Plan(entries, entries.lastIndex, now.place, isSmart = true), goesOn)
        }
    }

    /** The one before. While this song still plays, that is the song to go back to. */
    fun previous() {
        val now = plan ?: return
        when {
            !isFilling -> cancel() // back to it
            now.index > 0 -> pick(now.at(now.index - 1, isChosen = true), goesOn)
        }
    }

    /** A song by its place in the player's queue. */
    fun jumpTo(index: Int, play: Boolean = true) {
        val entry = deck.entries.getOrNull(index) ?: return
        if (entry === plan?.let { it.entries[it.index] }) return
        val now = plan?.takeIf { isFilling } ?: outside.current()
        val at = now.entries.indexOf(entry)
        if (at >= 0) pick(now.at(at, isChosen = true), play)
    }

    /** By hand, right after the song or after the others added by hand. */
    fun add(track: Track, last: Boolean) {
        val entry = Entry(track, Origin.QUEUED)
        val now = plan
        now?.entries?.let { it.add(it.placeAfter(now.index, last), entry) }
        if (now != null && isFilling) showWhatFollows(now)
        else deck.add(deck.entries.placeAfter(deck.index, last), entry)
    }

    private fun List<Entry>.placeAfter(index: Int, last: Boolean) =
        index + 1 + if (last) drop(index + 1).takeWhile { it.origin == Origin.QUEUED }.size else 0

    fun removeAt(index: Int) {
        val entry = deck.entries.getOrNull(index) ?: return
        val now = plan
        val at = now?.entries?.indexOf(entry) ?: -1
        if (now != null && at == now.index) {
            cancel()
            return deck.entries.indexOf(entry).let { if (it >= 0) deck.remove(it) }
        }
        deck.remove(index)
        if (now == null || at < 0) return
        now.entries.removeAt(at)
        if (at < now.index) now.index--
    }

    /** Smart shuffle was switched. What the person queued by hand still comes first. */
    fun setSmart(isSmart: Boolean) {
        val now = plan ?: return
        now.isSmart = isSmart
        if (!isSmart) return
        val end = now.entries.placeAfter(now.index, last = true)
        now.entries.subList(end, now.entries.size).clear()
        if (isFilling) showWhatFollows(now)
    }

    // --- what the deck tells ---------------------------------------------------------------------

    /** The song ended, or can't go on, so its successor is waited for in silence. */
    fun ended() {
        enter(plan ?: return, play = true)
    }

    /** The music was stopped or started, by the person or by something else. */
    fun turned(isOn: Boolean, byPerson: Boolean) {
        isSilenced = !isOn && !byPerson
    }

    /** Tell it often: whether the deck waits in silence for its song. */
    fun loads(isLoading: Boolean) {
        if (isOn) return
        val entry = deck.current?.takeIf { isLoading && !outside.canStart(it.track) }
        if (entry === loads) return
        loads = entry
        filling?.cancel()
        outside.changed()
        if (entry != null) filling = scope.launch { fill(entry) }
    }

    private suspend fun fill(entry: Entry) {
        delay(fillAfterMillis)
        if (outside.heldSeconds(entry.track) in 1 until FILL_AT_LEAST) return
        val song = outside.filler(entry.track) ?: return
        if (loads !== entry || outside.canStart(entry.track)) return
        val now = outside.current()
        if (now.entries.getOrNull(now.index) !== entry) return
        isFilling = true
        isSilenced = false
        await(now) {
            deck.start(Plan(listOf(Entry(song, Origin.FILLER)) + now.entries.drop(now.index), 0, now.place), play = true)
        }
    }

    private companion object {
        const val MAX_FAILURES = 3
        const val DRAWS = 5

        /** YouTube gives the song within so many seconds, so nothing needs to fill in. */
        const val FILL_AT_LEAST = 4
    }
}
