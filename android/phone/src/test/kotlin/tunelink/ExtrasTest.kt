package tunelink

import java.lang.reflect.Proxy
import java.nio.file.Path
import java.util.concurrent.CopyOnWriteArrayList
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.flow.MutableStateFlow
import org.junit.jupiter.api.AfterEach
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test
import org.junit.jupiter.api.io.TempDir
import tunelink.core.AudioFolder
import tunelink.core.Lyrics
import tunelink.core.Store
import tunelink.core.Track
import tunelink.media.Extras
import tunelink.media.Found
import tunelink.media.MediaFailed
import tunelink.media.YouTube

/** The filler that works through the library. A second lasts 10 ms here. */
class ExtrasTest {
    @TempDir lateinit var folder: Path
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
    private val store = Store(TestDatabase())
    private val active = MutableStateFlow(true)
    private val asked = CopyOnWriteArrayList<Pair<String, Set<String>>>()
    @Volatile private var isOnline = true

    private val nothing = Proxy.newProxyInstance(javaClass.classLoader, arrayOf(YouTube::class.java)) { _, method, _ ->
        error("not expected: ${method.name}")
    } as YouTube

    private val youtube = object : YouTube by nothing {
        override suspend fun extras(track: Track, need: Set<String>, lrclib: Boolean): Found {
            asked += track.id to need
            if (!isOnline) throw MediaFailed("offline")
            val lyrics = if (lrclib) Lyrics("Words") else null
            return Found(track.copy(album = "LP", year = 2000), JPEG.takeIf { Extras.COVER in need }, lyrics, need)
        }
    }

    private val extras by lazy {
        val audio = AudioFolder(folder.toFile(), store)
        Extras(scope, store, audio.covers, youtube, testSettings(), active, second = 10) {}
    }

    @AfterEach fun stop() = scope.cancel()

    @Test fun `fills every song once, and lyrics again when LRCLIB is switched on`() {
        extras.setLrclib(false)
        (1..3).forEach { store.addTrack(song(it)) }
        store.addTrack(Track("file:x", "Mine"))
        extras.start()
        waitFor("three covers") { extras.pictures.value.size == 3 }
        assertTrue(extras.pictures.value.values.all { it.startsWith("file:///") })
        assertEquals(2000, store.track(song(2).id)!!.year)
        Thread.sleep(200)
        assertEquals((1..3).map { song(it).id }.toSet(), asked.map { it.first }.toSet())
        assertEquals(3, asked.size)

        extras.setLrclib(true)
        waitFor("lyrics") { store.songsWithLyrics().size == 3 }
        assertEquals(setOf(setOf(Extras.LYRICS)), asked.drop(3).map { it.second }.toSet())

        store.addTrack(song(4))
        extras.lookAgain()
        waitFor("the new song") { song(4).id in extras.pictures.value }
    }

    @Test fun `lyrics without times are looked up once more, and only times replace them`() {
        val track = song(1)
        store.addTrack(track)
        store.setLyrics(track.id, Lyrics("Mine"))
        store.setLooked(track.id, setOf(Extras.LYRICS))
        extras.start()
        waitFor("a second look") { asked.any { it == track.id to setOf(Extras.DETAILS, Extras.COVER, Extras.LYRICS) } }
        waitFor("the cover") { track.id in extras.pictures.value }
        assertEquals(Lyrics("Mine"), store.lyrics(track.id))
        extras.keep(Found(track, null, Lyrics("[00:01.00]Words", true), emptySet()))
        assertTrue(store.lyrics(track.id)!!.timed)
    }

    @Test fun `offline it stops asking, and the playing song goes first`() {
        isOnline = false
        (1..20).forEach { store.addTrack(song(it)) }
        extras.start()
        waitFor("three tries") { asked.size == 3 }
        Thread.sleep(200) // less than the pause of 60 seconds
        assertEquals(3, asked.size)
        extras.ask(song(15))
        waitFor("the playing song") { asked.size == 4 }
        assertEquals(song(15).id, asked.last().first)
        isOnline = true
        waitFor("all of them") { extras.pictures.value.size >= 16 }
        assertTrue(extras.finding.value.size <= 1)
    }

    @Test fun `rests while the app is out of sight`() {
        active.value = false
        store.addTrack(song(1))
        extras.start()
        Thread.sleep(300)
        assertTrue(asked.isEmpty())
        active.value = true
        waitFor("the cover") { extras.pictures.value.size == 1 }
    }

    private companion object {
        val JPEG = byteArrayOf(-1, -40, -1, -64, 0, 17, 8, 0, 64, 0, 64, 1, 2, 3)
    }
}
