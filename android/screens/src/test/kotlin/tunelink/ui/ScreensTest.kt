package tunelink.ui

import androidx.compose.ui.ImageComposeScene
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.luminance
import androidx.compose.ui.graphics.toArgb
import androidx.compose.ui.unit.Density
import androidx.compose.ui.unit.dp
import java.io.File
import java.nio.file.Path
import java.time.ZoneOffset
import java.time.ZonedDateTime
import kotlinx.coroutines.Dispatchers
import org.junit.jupiter.api.AfterEach
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.BeforeEach
import org.junit.jupiter.api.Test
import org.junit.jupiter.api.io.TempDir
import tunelink.media.AccountInfo
import tunelink.media.Card
import tunelink.media.Kind
import tunelink.media.Source
import tunelink.play.Place
import tunelink.play.Repeat

/** Draws every page as on the folded and the unfolded phone. The pictures are in build/pictures. */
class ScreensTest {
    @TempDir lateinit var folder: Path
    private lateinit var stage: Stage
    private val nav = Nav()
    private var time = 0L

    @BeforeEach fun setUp() {
        stage = Stage(folder.toFile())
    }

    @AfterEach fun tearDown() = stage.close()

    private fun scene(wide: Boolean) = ImageComposeScene(
        (if (wide) 852 else 411) * 2, (if (wide) 883 else 923) * 2, Density(2f), Dispatchers.Unconfined,
    ) { Root(stage.app, stage.platform, nav) }

    /** Lets it work until nothing moves any more, then takes a picture. */
    private fun ImageComposeScene.settle(name: String? = null) {
        repeat(6) {
            render(time)
            time += 200_000_000
            Thread.sleep(15)
        }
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
