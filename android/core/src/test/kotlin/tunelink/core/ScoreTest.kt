package tunelink.core

import java.util.Random
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertNull
import org.junit.jupiter.api.Assertions.assertThrows
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test
import tunelink.TestDatabase
import tunelink.repo
import tunelink.song

class ScoreTest {
    private val vectors = Json.parse(repo.resolve("protocol/score-vectors.json").readText()).asObject()!!
    private var now = 1000L
    private val store = Store(TestDatabase()) { now }

    private fun Any?.number() = (this as? Long)?.toDouble() ?: (this as JsonNumber).text.toDouble()

    @Test
    fun `scores and picks match the shared vectors`() {
        val scores = (vectors["scores"] as List<*>).map { it.asObject()!! }
        val picks = (vectors["picks"] as List<*>).map { it.asObject()!! }
        assertTrue(scores.isNotEmpty() && picks.isNotEmpty())
        for (v in scores) {
            // Through the store, which reads votes back in order.
            val votes = (v["points"] as List<*>).mapIndexed { i, points ->
                val fields = mapOf("track_id" to "t", "points" to points)
                // Ids count down, so only the stamps give the right order.
                Record("vote", "v${99 - i}", fields, i + 1L, "a", mapOf("a" to 1L), emptyMap(), mapOf("a" to 1L))
            }
            val fresh = Store(TestDatabase())
            fresh.merge(votes.reversed(), Known(mapOf("a" to 1L)))
            assertEquals((v["score"] as Long).toInt(), fresh.score("t"), "$v")
            assertEquals(if (votes.isEmpty()) emptyMap() else mapOf("t" to fresh.score("t")), fresh.scores())
        }
        for (v in picks) {
            val songs = v["scores"].asObject()!!.mapValues { (it.value as Long).toInt() }
            assertEquals(v["pick"], Score.pick(songs, (v["recent"] as List<*>).map { it as String }, v["r"].number()), "$v")
        }
    }

    @Test
    fun `votes stop at the limits and write nothing there`() {
        val id = song(1).id
        store.addTrack(song(1))
        assertEquals(0, store.score(id))
        repeat(10) { store.like(id) }
        val before = store.known()
        assertEquals(100, store.like(id))
        assertEquals(before, store.known())
        assertEquals(90, store.dislike(id))
        assertEquals(mapOf(id to 90), store.scores())
        assertThrows(NoSuchElementException::class.java) { store.like(song(2).id) }
    }

    @Test
    fun `a removed song keeps its score for when it comes back`() {
        val id = song(1).id
        store.addTrack(song(1))
        store.dislike(id)
        store.removeTrack(id)
        assertThrows(NoSuchElementException::class.java) { store.like(id) }
        store.addTrack(song(1))
        assertEquals(-10, store.score(id))
    }

    @Test
    fun `shuffle prefers liked songs, skips recent and banned ones, and hears of votes at once`() {
        val songs = (0..5).map { song(it).also(store::addTrack).id }
        repeat(10) { store.like(songs[0]) }
        repeat(10) { store.dislike(songs[1]) }
        val shuffle = SmartShuffle(store, Random(4))
        assertNull(shuffle.next(emptyList()))
        assertNull(shuffle.next(listOf(songs[1])))
        val drawn = List(1000) { shuffle.next(songs)!!.also(shuffle::played) }
        assertTrue(drawn.zipWithNext().none { (a, b) -> a == b })
        assertEquals(0, drawn.count { it == songs[1] })
        assertTrue(drawn.count { it == songs[0] } > 2 * drawn.count { it == songs[2] })
        store.like(songs[1])
        assertTrue(List(2000) { shuffle.next(songs) }.contains(songs[1]))
    }
}
