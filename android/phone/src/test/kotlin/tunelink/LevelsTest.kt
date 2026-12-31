package tunelink

import java.io.File
import java.io.IOException
import java.nio.file.Path
import kotlin.math.PI
import kotlin.math.pow
import kotlin.math.sin
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.runBlocking
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertFalse
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test
import org.junit.jupiter.api.io.TempDir
import tunelink.core.AudioFolder
import tunelink.core.Store
import tunelink.core.Track
import tunelink.media.Downloads
import tunelink.media.Extras
import tunelink.media.Helper
import tunelink.media.HelperYouTube
import tunelink.play.Levels
import tunelink.play.Listening
import tunelink.play.Meter
import tunelink.play.PlayedSongs
import tunelink.play.Songs

class LevelsTest {
    @TempDir lateinit var folder: Path

    /** Low, middle and high tones, loud and quiet, and silence. ffmpeg's ebur128 filter says -12.6 LUFS. */
    private fun music(rate: Int, channels: Int) = Meter(rate, channels).apply {
        for ((level, seconds) in listOf(0.5 to 3, 0.02 to 4, 0.0 to 2, 0.2 to 3)) {
            for (n in 0 until rate * seconds) {
                val value = level * listOf(60, 1000, 6000).sumOf { sin(2 * PI * it * n / rate) } / 3
                repeat(channels) { add(value) }
            }
        }
    }

    @Test fun `measures like ffmpeg`() {
        assertEquals(-12.6, music(48_000, 2).loudness, 0.1)
        assertEquals(-12.6, music(44_100, 1).loudness, 0.1)
        assertEquals(Meter.SILENCE, Meter(48_000, 2).loudness)
    }

    @Test fun `measures each song once, also after a restart`() {
        val store = Store(TestDatabase())
        val audio = AudioFolder(folder.resolve("audio").toFile(), store)
        val scope = CoroutineScope(Dispatchers.Default)
        val web = HelperYouTube(Helper({ error("not used") }, { emptyMap() }, { _, _ -> }))
        val downloads = Downloads(scope, web, audio, Extras(scope, store, audio.covers, web, testSettings(), MutableStateFlow(true)) {}) {}
        val songs = Songs(audio, downloads, PlayedSongs(scope, folder.resolve("played").toFile()) { _, _, _ -> error("not used") }) { null }
        val (good, bad) = listOf(Track("file:a", "Good"), Track("file:b", "Bad"))
        for (track in listOf(good, bad)) {
            store.addTrack(track)
            audio.adopt(track.id, File(audio.root, "new").apply { writeText(track.title) }, "audio/wav")
        }
        var asked = 0
        val listening = Listening { song ->
            asked++
            if (song.size == 3L) throw IOException("damaged")
            music(48_000, 2)
        }
        val file = folder.resolve("loudness.txt").toFile()
        val levels = Levels(file, { songs }, listening)
        assertEquals(10.0.pow(-6 / 20.0).toFloat(), levels.gain(good.id), 0.001f) // a guess
        runBlocking { repeat(2) { for (track in listOf(good, bad)) levels.measure(track) } }
        assertEquals(2, asked)
        assertFalse(levels.needs(bad.id))

        file.appendText("cut o")
        val again = Levels(file, { songs }, listening)
        assertFalse(again.needs(good.id))
        assertTrue(again.needs(bad.id))
        assertEquals(10.0.pow((12.6 - 16) / 20).toFloat(), again.gain(good.id), 0.02f)
        file.writeText("${good.id}\t-30.0\n")
        assertEquals(1f, Levels(file, { songs }, listening).gain(good.id)) // never louder than its file
    }
}
