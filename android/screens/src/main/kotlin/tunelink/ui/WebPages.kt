package tunelink.ui

import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyListScope
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import java.time.Instant
import java.time.ZonedDateTime
import java.time.format.DateTimeFormatter
import java.time.format.FormatStyle
import kotlinx.coroutines.launch
import tunelink.App
import tunelink.media.AccountInfo
import tunelink.media.Dated
import tunelink.media.Kind
import tunelink.media.MediaFailed
import tunelink.media.Page
import tunelink.media.Shelf
import tunelink.media.SignInExpired
import tunelink.media.Source
import tunelink.media.safePicture
import tunelink.play.Place

/** Something from the web: what there is of it, and what is going on. */
internal class WebState<T> {
    var now by mutableStateOf<Dated<T>?>(null)
    var problem by mutableStateOf<String?>(null)
    var hasExpired by mutableStateOf(false)
    var isLoading by mutableStateOf(false)
}

/**
 * Shows the last copy first, then what [ask] gives. It goes on when the person leaves the page, so that
 * coming back doesn't ask again.
 */
@Composable
private fun <T> web(
    app: App, nav: Nav, route: Route, saved: suspend () -> Dated<T>?, ask: suspend (refresh: Boolean) -> Dated<T>,
): Pair<WebState<T>, (Boolean) -> Unit> {
    @Suppress("UNCHECKED_CAST")
    val state = remember(route) { nav.loaded.getOrPut(route) { WebState<T>() } as WebState<T> }
    fun load(refresh: Boolean) {
        if (state.isLoading) return
        state.isLoading = true
        app.scope.launch {
            try {
                if (state.now == null) state.now = saved()
                state.now = ask(refresh)
                state.problem = null
                state.hasExpired = false
            } catch (e: MediaFailed) {
                state.problem = e.message
                state.hasExpired = e is SignInExpired
                if (state.hasExpired) app.lookAtAccount()
            } finally {
                state.isLoading = false
            }
        }
    }
    // Pages from the account are asked for again, which costs nothing while the copy is new enough.
    LaunchedEffect(route) { if (state.now.let { it == null || it.atMillis != null }) load(refresh = false) }
    return state to ::load
}

/** An album, artist, playlist or mix. */
@Composable
fun CardPage(app: App, nav: Nav, route: Route.CardPage) {
    val card = route.card
    val (state, load) = web(
        app, nav, route,
        saved = { app.youtube.savedPage(card, route.own) }, ask = { app.youtube.open(card, route.own, it) },
    )
    val facts = rememberFacts(app)
    var picks by remember { mutableStateOf(false) }
    val page = state.now?.content ?: Page(card.title, card.subtitle, card.thumbnailUrl)
    val picture = safePicture(page.thumbnailUrl)
    val hasSongList = card.kind == Kind.ARTIST || card.kind == Kind.ALBUM
    Column(Modifier.fillMaxSize().tinted(rememberTint(picture, card.id)).padding(top = room.top)) {
        PageBar(nav, "") {
            if (page.tracks.isNotEmpty() && card.kind != Kind.ARTIST) {
                val actions = listOfNotNull(
                    Action("Add all to a playlist", Icons.Playlist) { picks = true },
                    Action("Save as playlist", Icons.Library) { app.createPlaylist(page.title, page.tracks) },
                    // Albums have a button for it, which shows the songs first.
                    Action("Download all", Icons.Download) { app.downloadInTurn(page.tracks) }.takeIf { !hasSongList },
                )
                Menu("More for ${page.title}", actions)
            }
        }
        LazyColumn {
            item {
                val kind = card.kind.name.lowercase().replaceFirstChar { it.uppercase() }
                val detail = page.subtitle.removePrefix("$kind · ").let { if (it == kind) "" else it }
                PageHead(page.title, kind, detail, picture, card.id, card.kind == Kind.ARTIST)
            }
            status(nav, state, load)
            if (state.now != null) {
                val place = Place(null, page.title, page.tracks)
                if (page.tracks.isNotEmpty()) item { PlayButtons(app, page.tracks, place) }
                if (hasSongList) {
                    item {
                        Box(Modifier.padding(start = room.margin, end = room.margin, bottom = 12.dp)) {
                            SideButton("Download all songs", Icons.Download) { nav.open(Route.SongListPage(card)) }
                        }
                    }
                }
                item { BatchLine(app, nav) }
                itemsIndexed(page.tracks) { i, t -> Song(app, facts, t, { app.player.play(page.tracks, i, place) }) }
                shelves(app, nav, facts, page.shelves, own = false)
                if (page.tracks.isEmpty() && page.shelves.isEmpty()) item { Message("Nothing here", "YouTube shows no songs on this page.") }
            }
        }
    }
    if (picks) PlaylistPicker(app, page.tracks) { picks = false }
}

private fun LazyListScope.shelves(app: App, nav: Nav, facts: SongFacts, shelves: List<Shelf>, own: Boolean) {
    for (shelf in shelves) {
        item { Heading(shelf.title) }
        if (shelf.cards.isNotEmpty()) item { CardRow(shelf.cards) { nav.open(Route.CardPage(it, own)) } }
        val place = Place(null, shelf.title, shelf.tracks)
        itemsIndexed(shelf.tracks) { i, t -> Song(app, facts, t, { app.player.play(shelf.tracks, i, place) }) }
    }
}

internal fun updatedText(atMillis: Long, now: ZonedDateTime = ZonedDateTime.now()): String {
    val at = Instant.ofEpochMilli(atMillis).atZone(now.zone)
    val time = DateTimeFormatter.ofLocalizedTime(FormatStyle.SHORT).format(at)
    return when (at.toLocalDate()) {
        now.toLocalDate() -> "Updated today at $time"
        now.toLocalDate().minusDays(1) -> "Updated yesterday at $time"
        else -> "Updated ${DateTimeFormatter.ofPattern("d MMMM").format(at)}"
    }
}

/** Above the content: how old it is, or why there is none. */
private fun LazyListScope.status(nav: Nav, state: WebState<*>, load: (refresh: Boolean) -> Unit) {
    val now = state.now
    when {
        state.hasExpired -> item {
            Message("Your YouTube sign-in has ended", state.problem.orEmpty()) {
                MainButton("Sign in again", null) { nav.open(Route.SignIn) }
            }
        }
        state.problem != null -> item {
            Message(if (now == null) "That page didn't open" else "That couldn't be refreshed", state.problem.orEmpty()) {
                SideButton("Try again", null) { load(now != null) }
            }
        }
        now == null -> item { Loading() }
        now.atMillis != null -> item {
            Row(Modifier.fillMaxWidth().padding(start = room.margin, end = room.margin - 12.dp), verticalAlignment = Alignment.CenterVertically) {
                Text(updatedText(now.atMillis!!), Modifier.weight(1f), style = MaterialTheme.typography.bodySmall, color = look.muted)
                TextButton({ load(true) }, enabled = !state.isLoading) { Text(if (state.isLoading) "Loading" else "Refresh") }
            }
        }
    }
}

/** The person's own mixes and playlists, with YouTube Music and YouTube kept apart. */
@Composable
fun AccountPage(app: App, nav: Nav, source: Source) = Column {
    if (room.isWide) {
        Text(
            source.label, Modifier.padding(start = room.margin, top = 16.dp, bottom = 6.dp),
            style = MaterialTheme.typography.headlineMedium, color = look.text,
        )
    } else {
        PageBar(nav, source.label)
    }
    AccountShelves(app, nav, source)
}

@Composable
fun AccountShelves(app: App, nav: Nav, source: Source) {
    val account by app.account.collectAsState()
    LaunchedEffect(source) { if (app.account.value == null) app.lookAtAccount() }
    val a = account ?: return Loading()
    if (a.state == AccountInfo.State.SIGNED_OUT) {
        Message("Not signed in", "Sign in to see your own mixes and playlists from ${source.label} here.") {
            MainButton("Sign in", null) { nav.open(Route.SignIn) }
        }
        return
    }
    val facts = rememberFacts(app)
    val (state, load) = web(
        app, nav, Route.AccountPage(source),
        saved = { app.youtube.savedHome(source) }, ask = { app.youtube.home(source, it) },
    )
    LazyColumn {
        status(nav, state, load)
        val shelves = state.now?.content ?: return@LazyColumn
        if (shelves.isEmpty()) item { Message("Nothing here", "Your ${source.label} account has no mixes or playlists yet.") }
        shelves(app, nav, facts, shelves, own = true)
        item { Spacer(Modifier.height(24.dp)) }
    }
}
