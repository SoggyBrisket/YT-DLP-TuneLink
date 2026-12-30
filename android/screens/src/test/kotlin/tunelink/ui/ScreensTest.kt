package tunelink.ui

import androidx.compose.ui.ImageComposeScene
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.luminance
import androidx.compose.ui.graphics.toArgb
import androidx.compose.ui.input.pointer.PointerEventType
import androidx.compose.ui.unit.Density
import androidx.compose.ui.unit.dp
import java.io.File
import java.nio.file.Path
import java.time.ZoneOffset
import java.time.ZonedDateTime
import java.util.concurrent.ConcurrentLinkedQueue
import kotlin.coroutines.CoroutineContext
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.Runnable
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.runBlocking
import org.junit.jupiter.api.AfterEach
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.BeforeEach
import org.junit.jupiter.api.Test
import org.junit.jupiter.api.io.TempDir
import tunelink.core.Lyrics
import tunelink.media.AccountInfo
import tunelink.media.Card
import tunelink.media.Chosen
import tunelink.media.ChosenFile
import tunelink.media.Kind
import tunelink.media.Source
import tunelink.play.Coming
import tunelink.play.Meanwhile
import tunelink.play.Place
import tunelink.play.Repeat

/** Draws every page as on the folded and the unfolded phone. The pictures are in build/pictures. */
class ScreensTest {
    @TempDir lateinit var folder: Path
    private lateinit var stage: Stage
    private val nav = Nav()
    private var time = 0L

    /** As on a phone, nothing changes what is on screen in the middle of drawing it. */
    private val screenThread = object : CoroutineDispatcher() {
        private val waiting = ConcurrentLinkedQueue<Runnable>()
        override fun dispatch(context: CoroutineContext, block: Runnable) { waiting += block }
        fun run() { while (true) (waiting.poll() ?: return).run() }
    }

    @BeforeEach fun setUp() {
        stage = Stage(folder.toFile())
    }

    @AfterEach fun tearDown() = stage.close()

    private fun scene(wide: Boolean) = ImageComposeScene(
        (if (wide) 852 else 411) * 2, (if (wide) 883 else 923) * 2, Density(2f), screenThread,
    ) { Root(stage.app, stage.platform, nav) }

    /** Lets it work until nothing moves any more, then takes a picture. */
    private fun ImageComposeScene.settle(name: String? = null) {
        repeat(6) {
            screenThread.run()
            render(time)
            time += 200_000_000
            Thread.sleep(15)
        }
        screenThread.run()
        val picture = render(time)
        if (name == null) return
        val file = File(System.getProperty("pictures"), "$name.png").apply { parentFile.mkdirs() }
        file.writeBytes(picture.encodeToData()!!.bytes)
    }

    private fun both(draw: ImageComposeScene.(shape: String) -> Unit) {
        for (wide in listOf(false, true)) scene(wide).run {
            try {
                draw(if (wide) "unfolded" else "folded")
            } finally {
                close()
            }
        }
    }

    @Test fun `the licences are in the app and can be read`() {
        val all = licences()
        for (name in listOf("GNU General Public License 3", "Apache License 2.0", "Mozilla Public License 2.0", "Python")) {
            assertTrue("# $name" in all, name)
        }
        assertTrue(all.any { "END OF TERMS AND CONDITIONS" in it })
        assertTrue(all.any { "Copyright (c) 2026 sigma67" == it })
    }

    @Test fun `an empty app`() = both { shape ->
        for ((name, route) in mapOf("home" to Route.Home, "search" to Route.Search, "library" to Route.Library, "devices" to Route.Devices)) {
            nav.open(route)
            settle("$shape-empty-$name")
        }
    }

    @Test fun `importing music`() {
        stage.addSongs(folder.toFile())
        nav.open(Route.Library)
        val files = listOf("Lighthouse.mp3", "bad one.mp3").map { name ->
            object : ChosenFile {
                override val name = name
                override val size = 4_200_000L
                override fun open() = name.byteInputStream()
            }
        }
        val chosen = object : Chosen {
            override val folder = "Old music"
            override fun files() = files
        }
        both { shape ->
            stage.app.imports.start(chosen)
            while (stage.app.imports.state.value?.question == null) Thread.sleep(5)
            settle("$shape-import-question")
            stage.app.imports.answer(true)
            while (stage.app.imports.state.value?.end == null) Thread.sleep(5)
            settle("$shape-import-done")
            stage.app.imports.forget()
        }
        assertTrue(stage.store.tracks().any { it.title == "Lighthouse" })
    }

    @Test fun `an excluded playlist stays out of what is picked from the library`() {
        stage.addSongs(folder.toFile())
        val app = stage.app
        val gym = stage.store.playlists().last()
        val excluded = SONGS[3].id // the only song in it that is on the phone
        fun drawn(place: Place) = (1..60).mapNotNull { app.dealer.start(place)?.also { app.dealer.played(it.id) }?.id }.toSet()
        assertTrue(excluded in drawn(Place.LIBRARY))
        both { shape ->
            nav.open(Route.PlaylistPage(gym.id))
            settle("$shape-exclude-off")
            app.excludePlaylist(gym.id, true)
            while (app.library.view.value.playlists.last().isExcluded != true) Thread.sleep(5)
            settle("$shape-exclude-on")
            assertEquals(SONGS.take(3).map { it.id }.toSet(), drawn(Place.LIBRARY))
            assertEquals(setOf(excluded), drawn(Place(gym.id, gym.name)))
            assertTrue((1..60).none { app.filler(SONGS[6])!!.id == excluded })
            app.excludePlaylist(gym.id, false)
            while (app.library.view.value.playlists.last().isExcluded != false) Thread.sleep(5)
        }
    }

    @Test fun `every page with music`() {
        stage.addSongs(folder.toFile())
        both { shape ->
            stage.youtube.info = AccountInfo(AccountInfo.State.SIGNED_IN, "Ann")
            stage.app.lookAtAccount()
            stage.player.play(SONGS, 1, Place.LIBRARY)
            stage.player.positionMs = 63_000
            val list = stage.store.playlists().first().id
            nav.search.words = "lanterns"
            nav.search.search(stage.app)
            val pages = mapOf(
                "home" to Route.Home, "search" to Route.Search, "library" to Route.Library, "settings" to Route.Settings,
                "playlist" to Route.PlaylistPage(list), "album" to Route.CardPage(Card(Kind.ALBUM, "x", "Harbour Lights"), false),
                "account" to Route.AccountPage(Source.YOUTUBE_MUSIC), "sign-in" to Route.SignIn, "scan" to Route.Scan,
                "licences" to Route.Licences,
            )
            for ((name, route) in pages) {
                nav.open(route)
                settle("$shape-$name")
            }
            nav.search.words = "offline"
            nav.search.search(stage.app)
            nav.open(Route.Search)
            settle("$shape-search-offline")
            nav.isPlayerOpen = true
            stage.player.setRepeat(Repeat.ONE)
            stage.player.toggleSmart()
            stage.app.say("Removed “Slow Tide”") {}
            settle("$shape-playing")
            stage.app.noteShown(stage.app.note.value!!)
            stage.platform.fold = Fold(440.dp, 440.dp)
            settle("$shape-playing-on-a-table")
            stage.platform.fold = null
            nav.isPlayerOpen = false
        }
    }

    @Test fun `a song that isn't saved offers to be`() {
        stage.addSongs(folder.toFile())
        val songs = listOf(SONGS[0], SONGS[4].copy(id = "yt:unsaved0001"))
        both { shape ->
            stage.app.played.open(stage.app.played.get(songs[1])).close()
            stage.player.play(songs, 1, Place("x", "Search"))
            nav.open(Route.Home)
            settle("$shape-unsaved")
            nav.isPlayerOpen = true
            settle("$shape-unsaved-playing")
            nav.isPlayerOpen = false
            assertTrue(stage.app.isUnsaved(songs[1].id))
            assertTrue(!stage.app.isUnsaved(songs[0].id))
        }
    }

    @Test fun `the songs to download can be looked through first`() {
        stage.addSongs(folder.toFile()) // the first four are here
        val artist = Card(Kind.ARTIST, "x", "Mira Vale")
        both { shape ->
            nav.open(Route.CardPage(artist, false))
            settle("$shape-artist")
            nav.open(Route.SongListPage(artist))
            settle("$shape-song-list")
            val list = nav.songLists[artist]!!
            assertEquals(SONGS.drop(4), list.wanted(stage.app))
            list.leaveOut(stage.app, SONGS.drop(6))
            settle()
            assertEquals(SONGS.subList(4, 6), list.wanted(stage.app))
            stage.app.note.value!!.undo!!()
            settle()
            assertEquals(3, list.wanted(stage.app).size)
            nav.open(Route.SongListPage(artist.copy(id = "slow")))
            settle("$shape-song-list-loading")
            nav.songLists.clear()
        }
    }

    @Test fun `lyrics follow the music, and saved covers are used`() {
        stage.addSongs(folder.toFile())
        val sung = (1..30).joinToString("\n") { n ->
            val words = listOf("The lights went out along the shore", "And every window held a star, as far as anyone could see from here", "")[n % 3]
            "[%02d:%02d.00]%s".format(n * 4 / 60, n * 4 % 60, words)
        }
        val cover = byteArrayOf(-1, -40, -1, -64, 0, 17, 8, 0, 64, 0, 64)
        runBlocking {
            stage.app.library.edit {
                setLyrics(SONGS[0].id, Lyrics(sung, true, "Somebody"))
                setLyrics(SONGS[1].id, Lyrics("Words without times\nAnd a second line"))
                stage.audio.covers.adopt(SONGS[0].id, cover)
                amendTrack(SONGS[0].copy(year = 2024))
            }
            stage.app.extras.refresh()
        }
        both { shape ->
            stage.player.play(SONGS, 0, Place.LIBRARY)
            stage.player.positionMs = 62_500
            nav.isPlayerOpen = true
            settle("$shape-playing-saved-cover")
            click(if (shape == "folded") 411 - 24 - 48 - 4 else 465)
            repeat(3) { settle() }
            settle("$shape-lyrics")
            stage.player.jumpTo(1)
            settle("$shape-lyrics-without-times")
            stage.player.jumpTo(2)
            settle("$shape-no-lyrics")
            nav.isPlayerOpen = false
        }
        assertTrue(stage.platform.pictures.any { it.startsWith("file:///") && it.endsWith(".jpg") })
    }

    @Test fun `a song that is on its way`() = both { shape ->
        stage.player.play(SONGS, 0, Place.LIBRARY)
        settle()
        for (meanwhile in Meanwhile.entries) {
            stage.player.state.update { it.copy(coming = Coming(SONGS[4], meanwhile)) }
            settle("$shape-coming-${meanwhile.name.lowercase()}")
        }
        nav.isPlayerOpen = true
        settle("$shape-coming-now-playing")
        nav.isPlayerOpen = false
    }

    /** On the button that far from the left, in the top row of the player. */
    private fun ImageComposeScene.click(x: Int) {
        val at = Offset(x * 2f, (32 + 4 + 24) * 2f)
        sendPointerEvent(PointerEventType.Press, at)
        sendPointerEvent(PointerEventType.Release, at)
    }

    @Test fun `the link of a playlist`() {
        for (id in listOf("PLpublic", "PLprivate")) {
            nav.search.words = "https://youtube.com/playlist?list=$id"
            nav.search.search(stage.app)
            scene(true).run {
                nav.open(Route.Search)
                settle("folded-pasted-$id")
                close()
            }
            assertEquals(id == "PLprivate", nav.search.shelfProblem != null)
        }
    }

    @Test fun `settings of someone who is signed in`() {
        stage.youtube.info = AccountInfo(AccountInfo.State.SIGNED_IN, "Ann")
        stage.app.lookAtAccount()
        for ((most, isOn) in listOf(30 to true, 100 to true, 100 to false)) {
            stage.app.settings.accountSongsAnHour.set(most)
            stage.app.settings.accountForSongs.set(isOn)
            assertEquals(if (isOn) most else 0, stage.app.settings.accountLimit)
            ImageComposeScene(411 * 2, 2400 * 2, Density(2f), screenThread) { Root(stage.app, stage.platform, nav) }.run {
                try {
                    nav.open(Route.Settings)
                    settle("folded-settings-account-$most-$isOn")
                } finally {
                    close()
                }
            }
        }
    }

    @Test fun `the whole settings page, and an update`() {
        ImageComposeScene(411 * 2, 2000 * 2, Density(2f), screenThread) { Root(stage.app, stage.platform, nav) }.run {
            try {
                nav.open(Route.Settings)
                settle("folded-settings-whole")
                stage.app.updates!!.install() // Android wants the person's permission first
                settle("folded-settings-update-not-allowed")
            } finally {
                close()
            }
        }
        val updates = stage.app.updates!!
        updates.later()
        assertEquals("0.2.0", stage.app.settings.updateLater.state.value)
    }

    @Test fun `every theme`() {
        stage.addSongs(folder.toFile())
        stage.player.play(SONGS, 0, Place.LIBRARY)
        scene(false).run {
            nav.open(Route.Library)
            for (look in LOOKS) {
                stage.app.settings.theme.set(look.id)
                settle("theme-${look.id}")
            }
            close()
        }
    }

    @Test fun `the account is asked only when its page opens, and again only for a refresh`() {
        stage.youtube.info = AccountInfo(AccountInfo.State.SIGNED_IN, "Ann")
        scene(true).run {
            for (route in listOf(Route.Home, Route.Library, Route.Settings, Route.Search)) {
                nav.open(route)
                settle()
            }
            assertEquals(0, stage.youtube.homes)
            nav.open(Route.AccountPage(Source.YOUTUBE_MUSIC))
            settle()
            assertEquals(1, stage.youtube.homes)
            assertEquals(0, stage.youtube.refreshes)
            close()
        }
    }

    @Test fun `Back leads through the pages and ends at home`() {
        nav.open(Route.Library)
        nav.open(Route.PlaylistPage("a"))
        nav.open(Route.Settings)
        nav.isPlayerOpen = true
        val seen = generateSequence { if (nav.canGoBack) nav.run { back(); page } else null }.toList()
        assertEquals(listOf(Route.Settings, Route.PlaylistPage("a"), Route.Library, Route.Home), seen)
    }

    @Test fun `says when a page was read`() {
        val now = ZonedDateTime.of(2026, 1, 1, 9, 0, 0, 0, ZoneOffset.UTC)
        fun text(hoursAgo: Long) = updatedText(now.minusHours(hoursAgo).toInstant().toEpochMilli(), now)
        assertTrue(text(1).startsWith("Updated today at 8:00"), text(1))
        assertTrue(text(10).startsWith("Updated yesterday at 11:00"), text(10))
        assertEquals("Updated 30 December", text(40))
    }

    @Test fun `text stays readable on every theme and over every cover`() {
        for (look in LOOKS) {
            for (behind in listOf(look.background, look.panel, look.surface, look.raised)) {
                assertTrue(contrast(look.text, behind) >= 7, look.id)
                assertTrue(contrast(look.muted, behind) >= 4.5, look.id)
            }
            assertTrue(contrast(look.onAccent, look.accent) >= 4.5, look.id)
            for (rgb in 0 until 1000) {
                val cover = Color(rgb / 100 / 9f, rgb / 10 % 10 / 9f, rgb % 10 / 9f)
                val c = contrast(look.muted, look.tinted(cover))
                assertTrue(c >= 4.5, "${look.id} $cover $c")
            }
        }
    }

    private fun contrast(a: Color, b: Color): Float {
        val (dark, light) = listOf(a.luminance(), b.luminance()).sorted()
        return (light + 0.05f) / (dark + 0.05f)
    }

    /** The table is in docs/design.md, and the PC's test compares it with the PC's own colours. */
    @Test fun `has the themes of the design guide`() {
        val lines = File(System.getProperty("tunelink.repo"), "docs/design.md").readLines().filter { it.count { c -> c == '#' } == 9 }
        val guide = lines.map { line -> line.split('|').map { it.trim(' ', '`') }.filter { it.isNotEmpty() } }
        val ours = LOOKS.map { l ->
            val colors = listOf(l.background, l.panel, l.surface, l.raised, l.line, l.text, l.muted, l.accent, l.onAccent)
            listOf(l.name, l.id, if (l.isDark) "dark" else "light") + colors.map { "#%06X".format(it.toArgb() and 0xFFFFFF) }
        }
        assertEquals(guide, ours)
    }
}
