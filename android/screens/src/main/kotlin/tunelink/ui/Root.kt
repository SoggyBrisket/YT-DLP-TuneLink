package tunelink.ui

import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.slideInVertically
import androidx.compose.animation.slideOutVertically
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.calculateEndPadding
import androidx.compose.foundation.layout.calculateStartPadding
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveableStateHolder
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.platform.LocalLayoutDirection
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.selected
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.delay
import tunelink.App
import tunelink.media.Source

/** The whole app. Folded it has a menu at the bottom; unfolded, a rail on the left and the queue on the right. */
@Composable
fun Root(app: App, platform: Platform, nav: Nav = remember { Nav() }) {
    val theme by app.settings.theme.state.collectAsState()
    val pictures by app.extras.pictures.collectAsState()
    CompositionLocalProvider(LocalPlatform provides platform, LocalPictures provides pictures) {
        val look = lookFor(theme)
        platform.SystemBars(look.isDark)
        Themed(look) {
            Surface(Modifier.fillMaxSize(), color = look.panel) {
                BoxWithConstraints { Frame(app, nav, isWide = maxWidth >= 600.dp, hasQueue = maxWidth >= 840.dp) }
            }
        }
    }
    platform.OnBack(nav.canGoBack) { nav.back() }
}

@Composable
private fun Frame(app: App, nav: Nav, isWide: Boolean, hasQueue: Boolean) {
    val safe = LocalPlatform.current.safeArea()
    val direction = LocalLayoutDirection.current
    val top = safe.calculateTopPadding()
    val bottom = safe.calculateBottomPadding()
    val state by app.player.state.collectAsState()
    Box(Modifier.fillMaxSize()) {
        Column(
            Modifier.fillMaxSize()
                .padding(start = safe.calculateStartPadding(direction), end = safe.calculateEndPadding(direction)),
        ) {
            Row(Modifier.weight(1f)) {
                if (isWide) Rail(nav, top)
                BoxWithConstraints(Modifier.weight(1f).fillMaxHeight().background(look.background)) {
                    CompositionLocalProvider(LocalRoom provides roomFor(maxWidth, isWide, top)) { Page(app, nav) }
                    if (!nav.isPlayerOpen) NoteBar(app, Modifier.align(Alignment.BottomCenter))
                }
                if (hasQueue && state.track != null) {
                    Queue(app, state, Modifier.width(300.dp).padding(top = top))
                }
            }
            if (state.track != null) {
                ComingLine(app, state)
                if (isWide) PlayerBar(app) { nav.isPlayerOpen = true } else MiniPlayer(app) { nav.isPlayerOpen = true }
            }
            if (isWide) Spacer(Modifier.height(bottom)) else BottomMenu(nav, bottom)
        }
        AnimatedVisibility(
            nav.isPlayerOpen && state.track != null,
            enter = slideInVertically { it }, exit = slideOutVertically { it },
        ) {
            NowPlaying(app, isWide, safe) { nav.isPlayerOpen = false }
        }
        if (nav.isPlayerOpen) NoteBar(app, Modifier.align(Alignment.TopCenter).padding(top = top + 40.dp)) // clear of the buttons
    }
}

@Composable
private fun Page(app: App, nav: Nav) {
    // Keeps what was typed and how far each page was scrolled, for Back and for folding.
    rememberSaveableStateHolder().SaveableStateProvider(nav.page.toString()) {
        when (val page = nav.page) {
            is Route.PlaylistPage -> PlaylistPage(app, nav, page.id)
            is Route.CardPage -> CardPage(app, nav, page)
            is Route.SongListPage -> SongListPage(app, nav, page.card)
            else -> Box(Modifier.fillMaxSize().padding(top = room.top)) {
                when (page) {
                    Route.Home -> HomePage(app, nav)
                    Route.Search -> SearchPage(app, nav)
                    Route.Library -> LibraryPage(app, nav)
                    Route.Devices -> DevicesPage(app, nav)
                    Route.Settings -> SettingsPage(app, nav)
                    Route.SignIn -> SignInPage(app, nav)
                    Route.Scan -> ScanPage(app, nav)
                    Route.Licences -> LicencesPage(nav)
                    is Route.AccountPage -> AccountPage(app, nav, page.source)
                    is Route.PlaylistPage, is Route.CardPage -> Unit // above
                }
            }
        }
    }
}

private class Entry(val name: String, val icon: ImageVector, val route: Route)

private val BOTTOM = listOf(
    Entry("Home", Icons.Home, Route.Home),
    Entry("Search", Icons.Search, Route.Search),
    Entry("Library", Icons.Library, Route.Library),
    Entry("Devices", Icons.Devices, Route.Devices),
)

private val RAIL = BOTTOM + Source.entries.map { Entry(it.label, it.icon, Route.AccountPage(it)) } +
    Entry("Settings", Icons.Settings, Route.Settings)

val Source.icon: ImageVector
    get() = if (this == Source.YOUTUBE_MUSIC) Icons.Music else Icons.Video

@Composable
private fun BottomMenu(nav: Nav, bottom: Dp) {
    val here = nav.main(BOTTOM.map { it.route })
    Row(Modifier.fillMaxWidth().background(look.panel).padding(bottom = bottom).height(60.dp)) {
        for (entry in BOTTOM) MenuEntry(entry, entry.route == here, Modifier.weight(1f).fillMaxHeight()) { nav.open(entry.route) }
    }
}

@Composable
private fun Rail(nav: Nav, top: Dp) {
    val here = nav.main(RAIL.map { it.route })
    Column(Modifier.width(92.dp).fillMaxHeight().verticalScroll(rememberScrollState()).padding(top = top + 8.dp)) {
        for (entry in RAIL) MenuEntry(entry, entry.route == here, Modifier.fillMaxWidth().height(68.dp)) { nav.open(entry.route) }
    }
}

@Composable
private fun MenuEntry(entry: Entry, isHere: Boolean, modifier: Modifier, onOpen: () -> Unit) {
    val color = if (isHere) look.accent else look.muted
    Column(
        modifier.semantics { selected = isHere }.clickable(role = Role.Tab, onClick = onOpen),
        Arrangement.Center, Alignment.CenterHorizontally,
    ) {
        Box(
            Modifier.clip(CircleShape).background(if (isHere) look.raised else look.panel).padding(horizontal = 18.dp, vertical = 3.dp),
        ) { Icon(entry.icon, null, Modifier.size(24.dp), tint = color) }
        Text(entry.name, Modifier.padding(top = 3.dp), maxLines = 1, style = MaterialTheme.typography.labelMedium, color = color)
    }
}

/** A short message with a way to undo. Goes away by itself. */
@Composable
private fun NoteBar(app: App, modifier: Modifier) {
    val note by app.note.collectAsState()
    val now = note ?: return
    LaunchedEffect(now) {
        delay(if (now.undo == null) 5_000 else 12_000)
        app.noteShown(now)
    }
    Surface(
        modifier.padding(16.dp).widthIn(max = 520.dp), Corners.panel,
        color = look.text, contentColor = look.background, shadowElevation = 6.dp,
    ) {
        Row(Modifier.padding(start = 16.dp, end = 8.dp), verticalAlignment = Alignment.CenterVertically) {
            Text(now.text, Modifier.weight(1f, fill = false).padding(vertical = 14.dp), style = MaterialTheme.typography.bodySmall)
            now.undo?.let { undo ->
                TextButton({
                    app.noteShown(now)
                    undo()
                }) { Text("Undo", color = look.background, style = MaterialTheme.typography.labelLarge) }
            }
        }
    }
}
