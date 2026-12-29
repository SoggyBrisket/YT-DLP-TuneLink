package tunelink.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyListScope
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import java.time.LocalTime
import tunelink.App
import tunelink.core.Track
import tunelink.play.Place

private fun greeting(hour: Int) = when (hour) {
    in 5..11 -> "Good morning"
    in 12..17 -> "Good afternoon"
    else -> "Good evening"
}

@Composable
fun HomePage(app: App, nav: Nav) {
    val library by app.library.view.collectAsState()
    val recent by app.recent.collectAsState()
    val played by app.played.state.collectAsState()
    val last = remember(library, recent, played) {
        val byId = played + library.tracks.associateBy { it.id }
        recent.mapNotNull(byId::get).take(12)
    }
    val liked = remember(library) {
        library.tracks.filter { library.score(it.id) > 0 }.sortedByDescending { library.score(it.id) }.take(12)
    }
    LazyColumn {
        item {
            Row(
                Modifier.fillMaxWidth().padding(start = room.margin, end = room.margin - 12.dp, top = 12.dp).heightIn(min = 48.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text(
                    greeting(LocalTime.now().hour), Modifier.weight(1f),
                    style = MaterialTheme.typography.headlineLarge, color = look.text,
                )
                // The rail has its own.
                if (!room.isWide) IconButton({ nav.open(Route.Settings) }) { Icon(Icons.Settings, "Settings", tint = look.text) }
            }
        }
        app.updates?.let { item { UpdateNotice(app, it) } }
        if (library.isLoaded && library.tracks.isEmpty() && library.playlists.isEmpty()) {
            item {
                Message("Your library is empty", "Search for a song, or connect your PC in Devices to bring its library here.") {
                    MainButton("Search", Icons.Search) { nav.open(Route.Search) }
                }
            }
        }
        songs("Recently played", last, app)
        songs("Songs you like most", liked, app)
        if (library.playlists.isNotEmpty()) {
            item { Heading("Your playlists") }
            item {
                LazyRow(contentPadding = PaddingValues(horizontal = room.margin), horizontalArrangement = Arrangement.spacedBy(GAP)) {
                    items(library.playlists, { it.id }) { p ->
                        Tile(p.name, songsText(p.trackCount), library.songs(p.id).firstOrNull()?.let { pictureOf(it) }, p.id) {
                            nav.open(Route.PlaylistPage(p.id))
                        }
                    }
                }
            }
        }
        if (last.isEmpty() && library.tracks.isNotEmpty()) {
            item {
                Message("Ready to play", "Smart shuffle plays your songs, and more often the ones you like.") {
                    MainButton("Smart shuffle", Icons.Shuffle) { app.player.playSmart(Place.LIBRARY) }
                }
            }
        }
        item { Spacer(Modifier.height(24.dp)) }
    }
}

private fun LazyListScope.songs(title: String, songs: List<Track>, app: App) {
    if (songs.isEmpty()) return
    item { Heading(title) }
    item { TrackTiles(songs) { app.player.play(songs, it, Place(null, title, songs)) } }
}
