package tunelink.core

import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertNull
import org.junit.jupiter.api.Test
import tunelink.repo

class LyricsTest {
    private val vectors = Json.parse(repo.resolve("protocol/lyrics-vectors.json").readText()).asObject()!!

    private fun cases(name: String) = (vectors[name] as List<*>).map { it.asObject()!! }

    @Test
    fun `lyrics are read as in the shared vectors`() {
        for (case in cases("timed")) {
            val lines = Lyrics(case["text"] as String, true).lines().map { listOf(it.startMs, it.words) }
            assertEquals(case["lines"], lines)
        }
        for (case in cases("accepted")) {
            val lyrics = Lyrics(case["text"] as String, case["timed"] as Boolean, case["source"] as String)
            assertEquals(lyrics.takeIf { case["ok"] as Boolean }, lyrics.checked(), "$case")
        }
        for (case in cases("english")) assertEquals(case["ok"], Lyrics(case["text"] as String).isEnglish, "$case")
    }

    @Test
    fun `too long is refused`() {
        assertNull(Lyrics("é".repeat(10 * 1024 + 1)).checked())
        assertNull(Lyrics("words", source = "x".repeat(101)).checked())
        assertEquals(100, Lyrics("words", source = "🎵".repeat(100)).checked()!!.source.characters)
    }
}
