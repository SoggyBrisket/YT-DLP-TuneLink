package tunelink.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.detectDragGesturesAfterLongPress
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.produceState
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.zIndex
import kotlin.math.roundToInt
import tunelink.App
import tunelink.core.Playlist
import tunelink.core.Track
import tunelink.media.Source
import tunelink.play.Place

private enum class Order(val label: String) { TITLE("Title"), ARTIST("Artist"), ALBUM("Album"), SCORE("Score") }

private enum class Tab(val label: String) {
    SONGS("Songs"),
    TEMP("Temp"),
    PLAYLISTS("Playlists"),
    MUSIC(Source.YOUTUBE_MUSIC.label),
    YOUTUBE(Source.YOUTUBE.label),
}

@Composable
fun LibraryPage(app: App, nav: Nav) {
    var tab by rememberSaveable { mutableStateOf(Tab.SONGS) }
    Column {
        Row(Modifier.padding(start = room.margin, end = room.margin, top = 12.dp, bottom = 2.dp), verticalAlignment = Alignment.CenterVertically) {
            Text("Library", Modifier.weight(1f), style = MaterialTheme.typography.headlineMedium, color = look.text)
            ImportButton(app)
        }
        LazyRow(contentPadding = PaddingValues(horizontal = room.margin), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            items(Tab.entries) { Chip(it.label, tab == it) { tab = it } }
        }
        when (tab) {
            Tab.SONGS -> AllSongs(app, nav)
            Tab.TEMP -> TempSongs(app)
            Tab.PLAYLISTS -> Playlists(app, nav)
            Tab.MUSIC -> AccountShelves(app, nav, Source.YOUTUBE_MUSIC)
            Tab.YOUTUBE -> AccountShelves(app, nav, Source.YOUTUBE)
        }
    }
}

@Composable
private fun AllSongs(app: App, nav: Nav) {
    val facts = rememberFacts(app)
    val library = facts.library
    var words by rememberSaveable { mutableStateOf("") }
    var order by rememberSaveable { mutableStateOf(Order.TITLE) }
    val songs = remember(library, words, order) {
        val found = library.tracks.filter { t ->
            words.isBlank() || (listOfNotNull(t.title, t.album) + t.artists).any { it.contains(words.trim(), ignoreCase = true) }
        }
        when (order) {
            Order.TITLE -> found
            Order.ARTIST -> found.sortedBy { it.artists.firstOrNull().orEmpty().lowercase() }
            Order.ALBUM -> found.sortedWith(compareBy({ it.album == null }, { it.album?.lowercase() }))
            Order.SCORE -> found.sortedByDescending { library.score(it.id) }
        }
    }
    LazyColumn {
        item { ImportLine(app) }
        if (library.tracks.isEmpty()) {
            if (library.isLoaded) item { Message("No songs yet", "Songs that you add, download, import or sync from your PC appear here.") }
            return@LazyColumn
        }
        item { PlayButtons(app, songs, Place.LIBRARY) }
        item { BatchLine(app, nav) }
        item { SearchField(words, { words = it }, "Find in ${songsText(library.tracks.size)}") {} }
        item {
            Row(Modifier.padding(horizontal = room.margin), Arrangement.spacedBy(8.dp), Alignment.CenterVertically) {
                Text("Sort", style = MaterialTheme.typography.bodySmall, color = look.muted)
                for (o in Order.entries) Chip(o.label, order == o) { order = o }
            }
        }
        if (songs.isEmpty()) item { Message("Nothing found", "Try other words.") }
        itemsIndexed(songs, { _, t -> t.id }) { i, track -> Song(app, facts, track, { app.player.play(songs, i, Place.LIBRARY) }) }
    }
}

/** Songs that were played without being saved, the one played last first. Each has its button to keep it. */
@Composable
private fun TempSongs(app: App) {
    val facts = rememberFacts(app)
    val played by app.played.state.collectAsState()
    val kept by app.settings.playedSongs.state.collectAsState()
    val songs = played.values.filter { it.id !in facts.library.here }.asReversed()
    LazyColumn {
        if (songs.isEmpty()) {
            item { Message("No temp songs", "Songs you play without saving show up here.") }
            return@LazyColumn
        }
        item {
            Text(
                "The last $kept songs you played without saving are kept for a while. Press Save to keep one.",
                Modifier.padding(horizontal = room.margin, vertical = 12.dp),
                style = MaterialTheme.typography.bodySmall, color = look.muted,
            )
        }
        itemsIndexed(songs, { _, t -> t.id }) { i, track ->
            Row(verticalAlignment = Alignment.CenterVertically) {
                Song(app, facts, track, { app.player.play(songs, i, Place(null, "Temp songs", songs)) }, Modifier.weight(1f))
                SaveButton(app, track, Modifier.padding(end = room.margin))
            }
        }
    }
}

@Composable
private fun Playlists(app: App, nav: Nav) {
    val library by app.library.view.collectAsState()
    var isNew by remember { mutableStateOf(false) }
    LazyColumn {
        item {
            Box(Modifier.padding(horizontal = room.margin, vertical = 12.dp)) { SideButton("New playlist", Icons.Plus) { isNew = true } }
        }
        items(library.playlists, { it.id }) { p -> PlaylistRow(p, library.songs(p.id)) { nav.open(Route.PlaylistPage(p.id)) } }
    }
    if (isNew) NameDialog("New playlist", "", "Create", { isNew = false }) { app.createPlaylist(it) }
}

@Composable
fun PlayButtons(app: App, songs: List<Track>, place: Place) {
    Row(Modifier.padding(horizontal = room.margin, vertical = 16.dp), Arrangement.spacedBy(10.dp), Alignment.CenterVertically) {
        MainButton("Play", Icons.Play, songs.isNotEmpty()) { app.player.play(songs, 0, place) }
        SideButton("Smart shuffle", Icons.Shuffle, songs.isNotEmpty()) { app.player.playSmart(place) }
    }
}

@Composable
private fun PlaylistRow(playlist: Playlist, songs: List<Track>, onOpen: () -> Unit) {
    Row(
        Modifier.fillMaxWidth().clickable(onClick = onOpen).padding(horizontal = room.margin, vertical = 8.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Picture(songs.firstOrNull()?.let { pictureOf(it) }, playlist.id, Modifier.size(56.dp), Corners.row)
        Column(Modifier.padding(start = 14.dp)) {
            Text(playlist.name, maxLines = 1, overflow = TextOverflow.Ellipsis, style = MaterialTheme.typography.bodyLarge, color = look.text)
            Text(songsText(playlist.trackCount), style = MaterialTheme.typography.bodySmall, color = look.muted)
        }
    }
}

private val ROW = 64.dp

@Composable
fun PlaylistPage(app: App, nav: Nav, id: String) {
    val facts = rememberFacts(app)
    val playlist = facts.library.playlists.find { it.id == id }
    val items = facts.library.items[id].orEmpty()
    val songs = items.map { it.track }
    var isRenaming by remember { mutableStateOf(false) }

    // While a song is dragged: its place, and how far it was moved.
    var dragged by remember { mutableStateOf<String?>(null) }
    var moved by remember { mutableStateOf(0f) }
    val rowPixels = with(LocalDensity.current) { ROW.toPx() }

    val cover = songs.firstOrNull()?.let { pictureOf(it) }
    Column(Modifier.fillMaxSize().tinted(rememberTint(cover, id)).padding(top = room.top)) {
        PageBar(nav, "") {
            if (playlist != null) {
                Menu(
                    "More for ${playlist.name}",
                    listOf(
                        Action("Rename", Icons.Edit) { isRenaming = true },
                        Action("Download all", Icons.Download) { app.download(songs) },
                        Action("Delete playlist", Icons.Delete) {
                            app.deletePlaylist(id, playlist.name)
                            nav.back()
                        },
                    ),
                )
            }
        }
        if (playlist == null) {
            if (facts.library.isLoaded) Message("This playlist is gone", "It was deleted here or on the PC.")
            return@Column
        }
        LazyColumn {
            item {
                PageHead(playlist.name, "Playlist", lengthText(songs), cover, id)
            }
            val place = Place(id, playlist.name)
            item { PlayButtons(app, songs, place) }
            item {
                Toggle(
                    "Exclude from library shuffle", "Its songs still play from a playlist, or when you pick them.",
                    playlist.isExcluded, Modifier.padding(horizontal = room.margin).padding(bottom = 12.dp),
                ) { app.excludePlaylist(id, it) }
            }
            item { BatchLine(app, nav) }
            if (items.isEmpty()) item { Message("Nothing in here yet", "Use “Add to playlist” in a song's menu.") }
            itemsIndexed(items, { _, item -> item.id }) { i, item ->
                val index by rememberUpdatedState(i)
                val isDragged = dragged == item.id
                val remove = Action("Remove from playlist", Icons.Close) { app.removeItem(item.id, item.track.title) }
                Song(
                    app, facts, item.track, { app.player.play(songs, i, place) },
                    Modifier.height(ROW).zIndex(if (isDragged) 1f else 0f).graphicsLayer {
                        translationY = if (isDragged) moved else 0f
                        alpha = if (isDragged) 0.85f else 1f
                    },
                    listOf(remove),
                ) {
                    Icon(
                        Icons.Drag, "Hold and drag to move ${item.track.title}",
                        Modifier.padding(end = 10.dp).pointerInput(item.id) {
                            detectDragGesturesAfterLongPress(
                                onDragStart = {
                                    dragged = item.id
                                    moved = 0f
                                },
                                onDragEnd = {
                                    val steps = (moved / rowPixels).roundToInt()
                                    if (steps != 0) app.moveItem(item.id, (index + steps).coerceAtLeast(0))
                                    dragged = null
                                },
                                onDragCancel = { dragged = null },
                            ) { change, by ->
                                change.consume()
                                moved += by.y
                            }
                        },
                        tint = look.muted,
                    )
                }
            }
        }
    }
    if (isRenaming && playlist != null) {
        NameDialog("Rename playlist", playlist.name, "Rename", { isRenaming = false }) { app.renamePlaylist(id, it) }
    }
}

fun lengthText(songs: List<Track>): String {
    val minutes = songs.sumOf { it.durationMs ?: 0 } / 60_000
    val length = if (minutes < 60) "$minutes min" else "${minutes / 60} h ${minutes % 60} min"
    return if (minutes == 0L) songsText(songs.size) else "${songsText(songs.size)} · $length"
}

@Composable
fun PageHead(title: String, kind: String, detail: String, picture: String?, seed: String, isRound: Boolean = false) {
    Row(Modifier.fillMaxWidth().padding(horizontal = room.margin), Arrangement.spacedBy(16.dp), Alignment.CenterVertically) {
        Picture(picture, seed, Modifier.size(if (room.isWide) 160.dp else 120.dp), if (isRound) CircleShape else Corners.large)
        Column(Modifier.weight(1f)) {
            Text(kind, style = MaterialTheme.typography.bodySmall, color = look.muted)
            Text(title, maxLines = 3, overflow = TextOverflow.Ellipsis, style = MaterialTheme.typography.headlineLarge, color = look.text)
            if (detail.isNotEmpty()) {
                Text(detail, Modifier.padding(top = 4.dp), style = MaterialTheme.typography.bodySmall, color = look.muted)
            }
        }
    }
}

/** The colour that a page about one thing takes from its cover. */
@Composable
fun rememberTint(picture: String?, seed: String): Color {
    val platform = LocalPlatform.current
    val own = remember(seed) { coverColors(seed).let { mix(it.first, it.second, 0.5f) } }
    val average by produceState(own, picture, own) {
        value = own
        if (picture != null) platform.averageColor(picture)?.let { value = it }
    }
    return look.tinted(average)
}

/** [color] at the top, fading into the background. */
@Composable
fun Modifier.tinted(color: Color): Modifier {
    val end = with(LocalDensity.current) { 340.dp.toPx() }
    return background(Brush.verticalGradient(listOf(color, look.background), endY = end))
}
