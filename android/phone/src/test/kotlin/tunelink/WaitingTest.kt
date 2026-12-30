package tunelink

import java.io.IOException
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.job
import kotlinx.coroutines.cancelChildren
import kotlinx.coroutines.runBlocking
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertFalse
import org.junit.jupiter.api.Assertions.assertNull
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test
import tunelink.core.Track
import tunelink.media.MediaFailed
import tunelink.media.Refused
import tunelink.play.Coming
import tunelink.play.Deck
import tunelink.play.Entry
import tunelink.play.Meanwhile
import tunelink.play.Origin
import tunelink.play.Place
import tunelink.play.Plan
import tunelink.play.Waiting

class WaitingTest {
    private val album = Place(null, "Album")

    /** ExoPlayer's part, and all around it. Songs come when a test says so. */
    private inner class Table(scope: CoroutineScope) : Deck, Waiting.Outside {
        override var entries = listOf<Entry>()
        override var index = 0
        override val current get() = entries.getOrNull(index)
        override var isOn = false
        override var stopsAfterThis = false
        override val isSounding get() = isOn && current?.let { canStart(it.track) } == true

        val here = HashSet<String>()
        val coming = HashMap<String, CompletableDeferred<Unit>>()
        val asked = ArrayList<String>()
        val said = ArrayList<String>()
        val draws = ArrayDeque<Track>()
        var saved: Track? = null
        var held = 0
        var first: String? = null
        var now = Plan(emptyList(), 0, Place.LIBRARY)
        val waiting = Waiting(scope, this, this, fillAfterMillis = 60)

        val plays get() = current!!.track.id
        val queue get() = entries.joinToString("") { it.track.id }

        fun list(ids: String, at: Int = 0, chosen: Boolean = true) =
            Plan(ids.map { Entry(Track("$it", "Song $it")) }, at, album, isChosen = chosen)

        /** Such a list plays, and all its songs are here. */
        fun playing(ids: String, at: Int = 0) = apply {
            ids.forEach { here += "$it" }
            waiting.pick(list(ids, at))
            assertTrue(isSounding)
        }

        suspend fun arrives(id: String) {
            here += id
            coming.getValue(id).complete(Unit)
            settle()
        }

        suspend fun fails(id: String, e: IOException = MediaFailed("gone.")) {
            coming.getValue(id).completeExceptionally(e)
            settle()
        }

        private fun moved() = waiting.loads(isOn && !isSounding)

        override fun start(plan: Plan, play: Boolean) {
            entries = plan.entries.toList()
            jump(plan.index, play)
        }

        override fun jump(index: Int, play: Boolean) {
            this.index = index
            isOn = play
            moved()
        }

        override fun follow(entries: List<Entry>) { this.entries = this.entries.take(index + 1) + entries }
        override fun add(index: Int, entry: Entry) { entries = entries.take(index) + entry + entries.drop(index) }
        override fun remove(index: Int) { entries = entries.filterIndexed { i, _ -> i != index } }
        override fun rest() { isOn = false }

        override fun canStart(track: Track) = track.id in here
        override suspend fun prepare(track: Track) {
            asked += track.id
            coming.getOrPut(track.id) { CompletableDeferred() }.await()
        }
        override fun goesFirst(track: Track?) { first = track?.id }
        override fun heldSeconds(track: Track) = held
        override suspend fun filler(before: Track) = saved
        override suspend fun draw() = draws.removeFirstOrNull()
        override fun current() = Plan(entries, index, now.place, now.isSmart, now.isChosen)
        override fun enters(plan: Plan) { now = plan }
        override fun changed() = Unit
        override fun say(text: String) { said += text }
    }

    private suspend fun settle() = delay(15)

    private fun table(test: suspend Table.() -> Unit) = runBlocking {
        coroutineScope {
            val scope = CoroutineScope(coroutineContext + kotlinx.coroutines.Job(coroutineContext.job))
            try {
                Table(scope).test()
            } finally {
                scope.coroutineContext.job.cancel()
                coroutineContext.cancelChildren()
            }
        }
    }

    private fun coming(id: String, meanwhile: Meanwhile) = Coming(Track(id, "Song $id"), meanwhile)

    @Test fun `what plays goes on until the picked song can start`() = table {
        playing("ab")
        waiting.pick(list("xyz", 1))
        settle()
        assertEquals("a" to "ab", plays to queue)
        assertTrue(isSounding && stopsAfterThis)
        assertEquals("y", first)
        assertEquals(coming("y", Meanwhile.THIS_SONG), waiting.coming)
        arrives("y")
        assertEquals("y" to "xyz", plays to queue)
        assertTrue(isSounding && !stopsAfterThis)
        assertNull(first)
        assertNull(waiting.coming)
        assertEquals(album, now.place)
    }

    @Test fun `a song that is here starts at once`() = table {
        playing("ab")
        here += "x"
        waiting.pick(list("x"))
        assertEquals("x", plays)
        assertEquals(emptyList<String>(), asked)
    }

    @Test fun `cancel leaves everything as it was`() = table {
        playing("ab")
        waiting.pick(list("xyz"))
        settle()
        waiting.cancel()
        arrives("x")
        assertEquals("a" to "ab", plays to queue)
        assertTrue(isSounding && !stopsAfterThis && !waiting.isOn)
        assertNull(first)
    }

    @Test fun `a second pick replaces the first`() = table {
        playing("a")
        waiting.pick(list("x"))
        settle()
        waiting.pick(list("y"))
        settle()
        arrives("x")
        assertEquals("a", plays)
        arrives("y")
        assertEquals("y", plays)
    }

    @Test fun `next counts from the song that is waited for, and previous goes back`() = table {
        playing("a")
        waiting.pick(list("xyz"))
        settle()
        waiting.next(repeats = false)
        settle()
        assertEquals("y", first)
        waiting.previous()
        assertFalse(waiting.isOn)
        assertEquals("a", plays)
    }

    @Test fun `next waits too, and keeps the queue`() = table {
        playing("a")
        waiting.pick(list("axb"))
        waiting.next(repeats = false)
        settle()
        assertEquals("a", plays)
        val before = entries
        waiting.add(Track("n", "Song n"), last = false)
        arrives("x")
        assertEquals("x", plays)
        assertEquals("axnb", queue)
        assertTrue(entries.containsAll(before))
        waiting.pick(list("a"))
        waiting.next(repeats = false) // there is none
        assertEquals("a", plays)
    }

    @Test fun `a pause also counts for the song that comes`() = table {
        playing("a")
        waiting.pick(list("x"))
        settle()
        isOn = false
        arrives("x")
        assertEquals("x", plays)
        assertFalse(isOn)
        waiting.pick(list("xa"))
        isOn = false
        waiting.next(repeats = false)
        assertEquals("a", plays)
        assertFalse(isOn) // as before: Next doesn't end a pause
    }

    @Test fun `the song ends before the next can start`() = table {
        playing("ab")
        waiting.pick(list("x"))
        settle()
        waiting.ended()
        assertEquals("x", plays)
        assertEquals(coming("x", Meanwhile.NOTHING), waiting.coming)
        waiting.cancel()
        assertFalse(isOn)
        assertEquals("x", plays) // Play tries again
        assertNull(waiting.coming)
    }

    @Test fun `a picked song that fails changes nothing`() = table {
        playing("a")
        waiting.pick(list("xy"))
        settle()
        fails("x")
        assertEquals(listOf("Couldn't get “Song x”: gone."), said)
        assertEquals("a", plays)
        assertFalse(waiting.isOn || stopsAfterThis)
    }

    @Test fun `after next, the one after a failed song is tried, three at most`() = table {
        playing("a")
        waiting.pick(list("avwxyz"))
        waiting.next(repeats = false)
        for (id in listOf("v", "w")) { settle(); fails(id) }
        assertEquals("x", first)
        fails("x")
        assertFalse(waiting.isOn)
        assertEquals(listOf("v", "w", "x"), asked)
        assertEquals("a", plays)

        waiting.next(repeats = false)
        settle()
        coming.remove("v")
        waiting.next(repeats = false)
        settle()
        assertTrue(waiting.isOn)
    }

    @Test fun `a refusal isn't followed by another question`() = table {
        playing("a")
        waiting.pick(list("axy"))
        waiting.next(repeats = false)
        settle()
        fails("x", Refused("no"))
        assertFalse(waiting.isOn)
        assertEquals(listOf("x"), asked)
    }

    @Test fun `a saved song fills the silence`() = table {
        saved = Track("s", "Saved")
        waiting.pick(list("wxyz", 1))
        assertEquals("x", plays)
        assertEquals(coming("x", Meanwhile.NOTHING), waiting.coming)
        here += "s"
        delay(120)
        assertEquals("s" to "sxyz", plays to queue)
        assertEquals(Origin.FILLER, current!!.origin)
        assertEquals(coming("x", Meanwhile.SAVED_SONG), waiting.coming)
        assertTrue(stopsAfterThis)
        waiting.add(Track("n", "Song n"), last = true)
        assertEquals("sxnyz", queue)
        isOn = false // to get rid of it
        waiting.turned(isOn = false, byPerson = true)
        arrives("x")
        assertEquals("x" to "wxnyz", plays to queue)
        assertTrue(isSounding)
    }

    @Test fun `pulled out headphones silence the coming song too`() = table {
        saved = Track("s", "Saved").also { here += "s" }
        waiting.pick(list("x"))
        delay(120)
        assertEquals("s", plays)
        isOn = false
        waiting.turned(isOn = false, byPerson = false)
        arrives("x")
        assertEquals("x", plays)
        assertFalse(isOn)
    }

    @Test fun `while a saved song plays`() = table {
        saved = Track("s", "Saved").also { here += "s" }
        waiting.pick(list("wxyz", 1))
        delay(120)
        waiting.jumpTo(3) // z
        settle()
        assertEquals("sz" to "z", queue to first)
        waiting.previous()
        settle()
        assertEquals("syz" to "y", queue to first)
        fails("y")
        assertEquals("sz" to "s", queue to plays) // z can still come
        assertFalse(waiting.isOn)
        waiting.pick(list("x"))
        settle()
        assertEquals(coming("x", Meanwhile.THIS_SONG), waiting.coming)
    }

    @Test fun `cancelling behind a saved song leaves only that`() = table {
        saved = Track("s", "Saved").also { here += "s" }
        waiting.pick(list("xyz"))
        delay(120)
        waiting.removeAt(2)
        assertEquals("sxz", queue)
        waiting.cancel()
        assertEquals("s", queue)
        assertTrue(isSounding && !stopsAfterThis)
    }

    @Test fun `nothing fills in without a saved song, or for a moment`() = table {
        waiting.pick(list("x"))
        delay(120)
        assertEquals("x", plays)
        saved = Track("s", "Saved").also { here += "s" }
        held = 2
        waiting.pick(list("y"))
        delay(120)
        assertEquals("y", plays)
        held = 20
        waiting.pick(list("z"))
        here += "z"
        jump(0, play = true)
        delay(120)
        assertEquals("z", plays)
        assertNull(waiting.coming)
    }

    @Test fun `smart shuffle draws another song after the one that is waited for`() = table {
        playing("a")
        waiting.pick(Plan(list("x").entries, 0, album, isSmart = true))
        settle()
        draws += listOf(Track("x", "Song x"), Track("y", "Song y"))
        waiting.next(repeats = false)
        settle()
        assertEquals("y", first)
        waiting.setSmart(false)
        arrives("y")
        assertEquals("xy" to false, queue to now.isSmart)
    }
}
