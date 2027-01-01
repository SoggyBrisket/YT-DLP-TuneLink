package tunelink

import java.io.File
import java.nio.file.Path
import java.util.Locale
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.CopyOnWriteArrayList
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
import tunelink.media.Batch
import tunelink.media.Card
import tunelink.media.Download
import tunelink.media.Downloads
import tunelink.media.Extras
import tunelink.media.Helper
import tunelink.media.HelperYouTube
import tunelink.media.KeptBrowser
import tunelink.media.Kind
import tunelink.media.MediaFailed
import tunelink.media.Refused
import tunelink.media.Renewal
import tunelink.media.SignInExpired
import tunelink.media.Source
import tunelink.media.Translations
import tunelink.media.largePicture
import tunelink.media.picture
import tunelink.media.safePicture
import tunelink.play.PlayedSongs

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
        for (good in listOf("https://i.ytimg.com/vi/x.jpg", "https://lh3.googleusercontent.com/a", "https://music.youtube.com/image/radioart?r=x")) assertEquals(good, safePicture(good))
        for (bad in listOf("http://i.ytimg.com/x", "https://ytimg.com.evil.com/x", "https://evil.com/ytimg.com/", "https://a@evil.com/", "https://music.youtube.com/logout")) {
            assertNull(safePicture(bad))
        }
    }

    @Test fun `pictures are small until the song is played`() {
        val id = "abcdefghijk"
        val still = "https://i.ytimg.com/vi/$id/mqdefault.jpg"
        val cover = "https://lh3.googleusercontent.com/a_b-c"
        for ((given, small, large) in listOf(
            Triple(null, still, still),
            Triple("https://evil.com/x", still, still),
            Triple("https://i.ytimg.com/vi/$id/hq720.jpg?sqp=x&rs=y", still, "https://i.ytimg.com/vi/$id/hq720.jpg?sqp=x&rs=y"),
            Triple("$cover=w544-h544-l90-rj", "$cover=w226-h226-l90-rj", "$cover=w544-h544-l90-rj"),
            Triple("$cover=w120-h120-l90-rj", "$cover=w120-h120-l90-rj", "$cover=w544-h544-l90-rj"),
            Triple("https://i.ytimg.com/pl_c/x/y.jpg", "https://i.ytimg.com/pl_c/x/y.jpg", "https://i.ytimg.com/pl_c/x/y.jpg"),
        )) {
            val track = Track("yt:$id", "A song", thumbnailUrl = given)
            assertEquals(small to large, track.picture to track.largePicture)
        }
        fun card(url: String) = Card(Kind.PLAYLIST, "x", "A list", thumbnailUrl = url).picture
        assertEquals("$cover=w320-h320-l90-rj", card("$cover=w544-h544-l90-rj"))
        assertEquals("$cover=s320", card("$cover=s1200"))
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

    @Test fun `the browser renews an ended sign-in once`(): Unit = runBlocking {
        val answers = ArrayDeque(
            listOf(Renewal.Unclear("slow"), Renewal.Done("SID=a; __Secure-3PAPISID=new"), Renewal.Ended("Google asks")),
        )
        var asked = 0
        var forgotten = 0
        val browser = object : KeptBrowser {
            override suspend fun renew(): Renewal = answers.removeFirst().also { asked++ }
            override suspend fun forget() { forgotten++ }
        }
        val web = HelperYouTube(helper, browser)
        web.signIn("SID=a; __Secure-3PAPISID=b")
        suspend fun mix() = web.home(Source.YOUTUBE_MUSIC, refresh = true).content.first().cards.first().title
        repeat(2) { mix() } // the made-up account answers twice for each sign-in
        assertEquals(0, asked)
        val slow = assertThrows<MediaFailed> { runBlocking { mix() } } // no reason to sign in again, or to rest
        assertTrue(slow !is SignInExpired && !slow.signIn)
        assertEquals(AccountInfo.State.SIGNED_IN, web.account().state)
        assertEquals("Mix 1", mix())
        assertEquals(2 to AccountInfo.State.SIGNED_IN, asked to web.account().state)
        mix()
        assertThrows<SignInExpired> { runBlocking { mix() } }
        assertThrows<SignInExpired> { runBlocking { web.home(Source.YOUTUBE) } } // rests now
        assertEquals(3, asked)
        assertTrue("Google asks" in web.account().history.last().what)
        web.signOut()
        assertEquals(1, forgotten)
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

    @Test fun `lists all songs of an artist`() = runBlocking {
        val seen = ArrayList<Pair<Long, Long?>>()
        val found = youtube.allSongs(Card(Kind.ARTIST, "UC1", "Ann")) { read, total -> seen += read to total }
        assertEquals(listOf("A song"), found.songs.map { it.track.title })
        assertEquals("LP", found.songs.single().track.album)
        assertEquals(listOf("Lost"), found.unread)
        assertEquals(listOf<Pair<Long, Long?>>(0L to 2L, 1L to 2L), seen)
    }

    @Test fun `many downloads take turns, and one that fails doesn't stop the rest`(): Unit = runBlocking {
        val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
        val audio = AudioFolder(folder.toFile(), Store(TestDatabase()))
        val extras = Extras(scope, Store(TestDatabase()), audio.covers, youtube, testSettings(), MutableStateFlow(true)) {}
        val turns = java.util.concurrent.CopyOnWriteArrayList<String>()
        fun songs(vararg ids: String) = ids.map { Track("yt:$it", it) }
        val quick = Downloads(scope, youtube, audio, extras, 1L..2L, { turns += it.title }) {}
        assertEquals(3, quick.startAll(songs("aaaaaaaaaaa", "failsfailsf", "ccccccccccc", "aaaaaaaaaaa")))
        waitFor("the end") { quick.batch.value?.end != null }
        assertEquals("2 of 3 songs downloaded. These didn't work: “failsfailsf”.", quick.batch.value!!.end)
        assertEquals(listOf("aaaaaaaaaaa", "failsfailsf", "ccccccccccc"), turns)
        assertEquals(0, quick.startAll(songs("aaaaaaaaaaa"))) // it is here

        quick.startAll(songs("refusedrefu", "ddddddddddd"))
        waitFor("the refusal") { quick.batch.value?.end != null }
        assertTrue(quick.batch.value!!.end!!.startsWith("Stopped. Too many. 0 of 2"))
        assertTrue("yt:ddddddddddd" !in quick.state.value)

        // A song that is played doesn't wait for the others.
        val resting = Downloads(scope, youtube, audio, extras, 60_000L..60_001L) {}
        resting.startAll(songs("eeeeeeeeeee", "fffffffffff", "ggggggggggg", "hhhhhhhhhhh"))
        waitFor("the first") { resting.batch.value?.done == 1 }
        assertEquals("0123456789", resting.start(songs("ggggggggggg").single()).await().readText())
        resting.cancel("yt:hhhhhhhhhhh")
        assertEquals(Batch(2, 1), resting.batch.value)
        resting.stopAll()
        assertEquals("Stopped. 1 of 2 songs downloaded.", resting.batch.value!!.end)
        assertTrue(resting.state.value.isEmpty())
        // Nor does one that was picked by hand wait for a long list, but it rests like the others.
        assertEquals(1, resting.startAll(songs("iiiiiiiiiii"), first = true))
        assertEquals(Download.Waiting, resting.state.value["yt:iiiiiiiiiii"])
        resting.cancel("yt:iiiiiiiiiii")
        assertEquals(null, resting.batch.value)
        val slow = Downloads(scope, youtube, audio, extras) {}
        slow.startAll(songs("slowslowslo", "jjjjjjjjjjj"))
        waitFor("progress") { slow.state.value["yt:slowslowslo"] is Download.Running }
        slow.startAll(songs("kkkkkkkkkkk", "jjjjjjjjjjj"), first = true)
        assertEquals(false to 3, slow.batch.value!!.let { it.isSmall to it.total })
        slow.stopAll()
        waitFor("nothing left behind") { audio.root.list()!!.none { it.startsWith(".download") } }
        slow.forgetBatch()
        assertEquals(null, slow.batch.value)
    }

    @Test fun `uses the account for a song that needs it, and rests when it was used enough`(): Unit = runBlocking {
        val song = Track("yt:wantssignin", "Guarded")
        suspend fun fetch(account: Int = 30) =
            youtube.download(song, java.nio.file.Files.createTempDirectory(folder, "song").toFile(), false, account) { _, _ -> }
        fun refusal(account: Int = 30) =
            assertThrows<Refused> { runBlocking { fetch(account) } }.message!!
        assertTrue("sign in under Settings" in refusal())
        val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
        val audio = AudioFolder(folder.toFile(), Store(TestDatabase()))
        val extras = Extras(scope, Store(TestDatabase()), audio.covers, youtube, testSettings(), MutableStateFlow(true)) {}
        var limit = 10
        val queue = Downloads(scope, youtube, audio, extras, 1L..2L, accountLimit = { limit }) {}
        val songs = (1..9).map { Track("yt:wantssign0$it", "Song $it") }
        queue.startAll(songs)
        waitFor("the refusal") { queue.batch.value?.end != null }
        assertEquals(true to 1, queue.batch.value!!.let { it.signIn to it.failed.size }) // told once
        youtube.signIn("SID=a; __Secure-3PAPISID=b")
        assertEquals("0123456789", fetch().file.readText())
        assertTrue("switched off" in refusal(account = 0))

        // One use is gone, and 3 of 10 are left for playing.
        queue.startAll(songs)
        waitFor("the pause") { queue.batch.value?.pausedUntil != null }
        val paused = queue.batch.value!!
        assertTrue(paused.text.startsWith("6 of 9 songs downloaded. It goes on by itself at "), paused.text)
        assertTrue(paused.pausedUntil!! - System.currentTimeMillis() in 3_500_000L..3_600_000L)
        assertEquals(listOf<Any?>(emptyList<Track>(), Download.Waiting), listOf(paused.failed, queue.state.value[songs[6].id]))
        val sound = java.nio.file.Files.createTempDirectory(folder, "played").toFile()
        assertEquals("0123456789", youtube.fetchToPlay(song, sound, 10, NOTHING).readText())
        limit = 20 // the person allows more
        waitFor("the end") { queue.batch.value?.end != null }
        assertEquals("9 of 9 songs downloaded.", queue.batch.value!!.end)
    }

    @Test fun `saving a song that was played doesn't fetch it again`(): Unit = runBlocking {
        val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
        val store = Store(TestDatabase())
        val audio = AudioFolder(folder.toFile(), store)
        val extras = Extras(scope, store, audio.covers, youtube, testSettings(), MutableStateFlow(true)) {}
        var fetched = 0
        val waits = CopyOnWriteArrayList<Long>()
        val played = PlayedSongs(scope, folder.resolve("played").toFile(), 0) { track, folder, onProgress ->
            fetched++
            youtube.fetchToPlay(track, folder, 30, object : PlayedSongs.Arrival by onProgress {
                override fun held(millis: Long) { waits += millis }
            })
        }
        val downloads = Downloads(scope, youtube, audio, extras, played = played) {}
        val track = Track("yt:abcdefghijk", "A song", listOf("Ann"))
        played.open(played.get(track)).close()
        waitFor("the song") { played.isHere(track.id) }
        assertEquals(listOf(5_500L), waits.toList())
        assertEquals(null, audio.find(track.id)) // playing puts nothing into the library
        val sound = played.find(track.id)!!.let { copy -> played.open(copy).use { it.size } }
        // Longer than what YouTube would answer now, so it shows where the file came from.
        folder.resolve("played").toFile().walk().single { it.name == "audio.m4a" }.writeText("the copy here")
        assertEquals("the copy here", downloads.start(track).await().readText())
        assertEquals(10L to 1, sound to fetched)
        assertEquals("Words of A song", store.lyrics(track.id)!!.text)

        // One that is skipped is stopped in the helper too.
        val slow = Track("yt:slowslowslo", "Slow")
        played.get(slow)
        waitFor("its folder") { folder.resolve("played").toFile().listFiles { f -> f.isDirectory }!!.size == 2 }
        played.only(emptySet())
        waitFor("the end") { played.find(slow.id) == null }
        waitFor("nothing left behind") { folder.resolve("played").toFile().listFiles { f -> f.isDirectory }!!.size == 1 }
    }

    private companion object {
        const val PICTURE_SIZE = 11L + 256
        val NOTHING = object : PlayedSongs.Arrival {
            override fun invoke(done: Long, total: Long?) = Unit
            override fun held(millis: Long) = Unit
        }
    }

    @Test fun `lyrics are translated once`(): Unit = runBlocking {
        val store = Store(TestDatabase())
        val translations = Translations(store, youtube)
        val lyrics = Lyrics("[00:01.00]Hola\n[00:02.00]", true)
        assertEquals(null, translations.kept("yt:1", lyrics, "de"))
        assertEquals(listOf("de: Hola", ""), translations.make("yt:1", lyrics, "de"))
        assertEquals(listOf("de: Hola", ""), translations.kept("yt:1", Lyrics("Hola\n"), "de"))
        assertEquals(null, translations.kept("yt:1", Lyrics("Adiós"), "de"))
        val e = assertThrows<MediaFailed> { runBlocking { translations.make("yt:1", Lyrics("fail"), "de") } }
        assertEquals("Google wants a break.", e.message)
        val pc = repo.resolve("pc/src/tunelink/media/translate.py").readText().substringAfter("LANGUAGES = {").substringBefore("}")
        val theirs = Regex("\"([^\"]+)\": \"([^\"]+)\"").findAll(pc).map { it.groupValues[1] to it.groupValues[2] }.toList()
        assertEquals(theirs, Translations.LANGUAGES.toList())
        for ((system, want) in listOf("en-US" to "en", "pt-BR" to "pt", "nb-NO" to "no", "he-IL" to "iw", "zh-TW" to "zh-TW", "zh-CN" to "zh-CN", "ca" to "en"))
            assertEquals(want, Translations.language("", Locale.forLanguageTag(system)))
        assertEquals("fr", Translations.language("fr", Locale.ENGLISH))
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
