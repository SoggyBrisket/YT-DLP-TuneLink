package tunelink

import java.io.File
import java.nio.file.Path
import java.util.concurrent.ConcurrentHashMap
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.runBlocking
import org.junit.jupiter.api.AfterEach
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertNull
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test
import org.junit.jupiter.api.assertThrows
import org.junit.jupiter.api.io.TempDir
import tunelink.core.AudioFolder
import tunelink.core.Lyrics
import tunelink.core.Store
import tunelink.core.Track
import tunelink.media.AccountInfo
import tunelink.media.Download
import tunelink.media.Downloads
import tunelink.media.Extras
import tunelink.media.Helper
import tunelink.media.HelperYouTube
import tunelink.media.Kind
import tunelink.media.MediaFailed
import tunelink.media.SignInExpired
import tunelink.media.safePicture
import tunelink.media.Source

/** The Kotlin side against the real Python helper. Only YouTube itself is made up. */
class MediaTest {
    @TempDir lateinit var folder: Path
    private val kept = ConcurrentHashMap<String, String>()
    private var starts = 0

    private val helper = Helper(
        launch = {
            starts++
            ProcessBuilder(System.getProperty("tunelink.python"), "$repo/android/phone/src/test/python/fake_helper.py")
                .apply { environment()["PYTHONPATH"] = "$repo/pc/src:$repo/android/python" }
                .start()
        },
        settings = { mapOf("ytdlp" to listOf("none")) + kept },
        keep = { name, value -> if (value == null) kept.remove(name) else kept[name] = value },
    )
    private val youtube = HelperYouTube(helper)

    @AfterEach fun close() = helper.close()

    @Test fun `searches both and opens an album`() = runBlocking {
        val song = youtube.search("words", Source.YOUTUBE_MUSIC).single()
        assertEquals(Track("yt:abcdefghijk", "A song", listOf("Ann"), "LP", 100_000, "https://x/1"), song)
        val video = youtube.search("é \"quoted\"\nline", Source.YOUTUBE).single()
        assertEquals(listOf("Vidéo for ytsearch30:é \"quoted\"\nline", 61_500L), listOf(video.title, video.durationMs))
        val card = youtube.shelves("words").single().cards.single()
        assertEquals(Kind.ALBUM, card.kind)
        assertEquals("Ann", card.subtitle)
        assertEquals("A song", youtube.open(card, own = true).content.tracks.single().title)
        assertEquals(1, starts)
    }

    @Test fun `pictures only come from YouTube`() {
        for (good in listOf("https://i.ytimg.com/vi/x.jpg", "https://lh3.googleusercontent.com/a")) assertEquals(good, safePicture(good))
        for (bad in listOf("http://i.ytimg.com/x", "https://ytimg.com.evil.com/x", "https://evil.com/ytimg.com/", "https://a@evil.com/")) {
            assertNull(safePicture(bad))
        }
    }

    @Test fun `answers find their questions`() = runBlocking {
        val titles = (1..30).map { n -> async(Dispatchers.IO) { youtube.search("$n", Source.YOUTUBE).single().title } }
        assertEquals((1..30).map { "Vidéo for ytsearch30:$it" }, titles.awaitAll())
    }

    @Test fun `starts again after a crash`() = runBlocking {
        assertThrows<MediaFailed> { runBlocking { youtube.search("crash", Source.YOUTUBE) } }
        youtube.search("fine", Source.YOUTUBE)
        helper.renew()
        youtube.search("fine", Source.YOUTUBE)
        assertEquals(3, starts)
    }

    @Test fun `keeps the sign-in, and says when it has ended`() = runBlocking {
        assertEquals(AccountInfo(), youtube.account())
        assertEquals("Ann", youtube.signIn("SID=a; __Secure-3PAPISID=b").name)
        assertTrue(kept.getValue("sign_in").isNotEmpty())
        helper.renew()
        assertEquals(AccountInfo.State.SIGNED_IN, youtube.account().state)
        assertNull(youtube.savedHome(Source.YOUTUBE_MUSIC))
        suspend fun mix(refresh: Boolean = false) = youtube.home(Source.YOUTUBE_MUSIC, refresh).content.first().cards.first().title
        assertEquals(listOf("Mix 1", "Mix 1", "Mix 2"), listOf(mix(), mix(), mix(refresh = true)))
        helper.renew() // a new start of the app asks nothing either
        val saved = youtube.savedHome(Source.YOUTUBE_MUSIC)!!
        assertEquals("Mix 2", saved.content.first().cards.first().title)
        assertTrue(System.currentTimeMillis() - saved.atMillis!! in 0..60_000)
        assertEquals("Mix 2", mix())
        repeat(2) { mix(refresh = true) } // the made-up account answers twice in each run
        assertThrows<SignInExpired> { mix(refresh = true) }
        assertEquals(AccountInfo.State.EXPIRED, youtube.account().state)
        youtube.signOut()
        assertTrue(kept.isEmpty())
        val problem = assertThrows<MediaFailed> { runBlocking { youtube.signIn("nothing useful") } }
        assertTrue("copied YouTube request" in problem.message!!, problem.message)
    }

    @Test fun `finds what a song lacks`() = runBlocking {
        val song = Track("yt:abcdefghijk", "A song", listOf("Ann"))
        val all = setOf(Extras.DETAILS, Extras.COVER, Extras.LYRICS)
        val found = youtube.extras(song, all, lrclib = true)
        assertEquals(song.copy(album = "LP", year = 1999), found.track.copy(thumbnailUrl = null))
        assertEquals(PICTURE_SIZE, found.cover!!.size.toLong())
        assertEquals("Words of A song", found.lyrics!!.text)
        assertEquals(all, found.looked)
        val less = youtube.extras(song, setOf(Extras.LYRICS), lrclib = false)
        assertEquals(listOf(null, null, setOf(Extras.LYRICS)), listOf(less.cover, less.lyrics, less.looked))
        assertTrue(youtube.extras(song.copy(id = "yt:unreachable"), setOf(Extras.DETAILS), false).looked.isEmpty())
    }

    private companion object {
        const val PICTURE_SIZE = 11L + 256
    }

    @Test fun `downloads, joins and cancels`(): Unit = runBlocking {
        val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
        val store = Store(TestDatabase())
        val audio = AudioFolder(folder.toFile(), store)
        File(audio.root, ".download-old").mkdir()
        val done = ArrayList<Track>()
        val extras = Extras(scope, store, audio.covers, youtube, testSettings(), MutableStateFlow(true)) {}
        val downloads = Downloads(scope, youtube, audio, extras) { done += it }
        downloads.cleanUp()

        val track = Track("yt:abcdefghijk", "A song", listOf("Ann"))
        val both = listOf(downloads.start(track), downloads.start(track))
        assertEquals("0123456789", both.awaitAll().toSet().single().readText())
        assertEquals(listOf(track), done)
        assertEquals(PICTURE_SIZE, audio.covers.find(track.id)!!.length())
        assertEquals(Lyrics("Words of A song", source = "LRCLIB"), store.lyrics(track.id))
        waitFor("no state left") { downloads.state.value.isEmpty() }

        val slow = Track("yt:slowslowslo", "Slow")
        downloads.start(slow)
        waitFor("progress") { downloads.state.value[slow.id] == Download.Running(1, null) }
        downloads.cancel(slow.id)
        assertTrue(downloads.state.value.isEmpty())
        waitFor("nothing left behind") { audio.root.list()!!.none { it.startsWith(".download") } }

        assertThrows<MediaFailed> { runBlocking { downloads.start(Track("file:x", "Mine")).await() } }
        assertTrue(downloads.state.value["file:x"] is Download.Failed)
        downloads.cancel("file:x")
        assertTrue(downloads.state.value.isEmpty())
    }
}
