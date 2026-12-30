package tunelink.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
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
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Job
import kotlinx.coroutines.launch
import tunelink.App
import tunelink.core.Track
import tunelink.media.Card
import tunelink.media.Download
import tunelink.media.Kind
import tunelink.media.MediaFailed
import tunelink.media.SongList

/** The songs of an artist or an album, and which of them the person doesn't want. */
internal class SongListState {
    var found by mutableStateOf<SongList?>(null)
        private set
    var problem by mutableStateOf<String?>(null)
        private set

    /** Albums read, and of how many. */
    var progress by mutableStateOf<Pair<Long, Long>?>(null)
        private set
    private var leftOut by mutableStateOf(emptySet<String>())
    private var job: Job? = null

    /** Goes on when the person leaves the page, but not after [cancel]. */
    fun load(app: App, card: Card) {
        if (job?.isActive == true) return
        found = null
        problem = null
        progress = null
        job = app.scope.launch {
            try {
                found = app.youtube.allSongs(card) { read, total -> progress = total?.let { read to it } }
            } catch (e: MediaFailed) {
                problem = e.message ?: "Please try again."
            } catch (e: CancellationException) {
                throw e
            }
        }
    }

    /** The next time starts with the whole list again. */
    fun cancel() {
        job?.cancel()
        leftOut = emptySet()
    }

    /** What isn't here in any copy, nor on its way. */
    fun needed(here: Set<String>, downloads: Map<String, Download>): List<Track> =
        found?.songs.orEmpty().filter { s ->
            (s.others + s.track.id).none { it in here || downloads[it].let { d -> d != null && d !is Download.Failed } }
        }.map { it.track }

    fun wanted(needed: List<Track>): List<Track> = needed.filter { it.id !in leftOut }

    fun wanted(app: App) = wanted(needed(app.library.view.value.here, app.downloads.state.value))

    fun leaveOut(app: App, tracks: List<Track>) {
        val gone = tracks.map { it.id }.toSet()
        leftOut = leftOut + gone
        app.say(if (tracks.size == 1) "Removed “${tracks[0].title}” from this list" else "Removed ${songsText(tracks.size)} from this list") {
            leftOut = leftOut - gone
        }
    }
}

/** YouTube's m4a has about 128 kbit/s. */
internal fun sizeText(tracks: List<Track>): String? {
    val megabytes = tracks.sumOf { it.durationMs ?: 0 } * 16 / 1_000_000
    return when {
        megabytes < 1 -> null
        megabytes < 1000 -> "about $megabytes MB"
        else -> "about ${megabytes / 1000}.${megabytes % 1000 / 100} GB"
    }
}

/** All songs, to choose from before they are downloaded. The button stays in place above the list. */
@Composable
fun SongListPage(app: App, nav: Nav, card: Card) {
    val state = remember(card) { nav.songLists.getOrPut(card) { SongListState() } }
    LaunchedEffect(Unit) { app.lookAtAccount() }
    val account by app.account.collectAsState()
    LaunchedEffect(card) { if (state.found == null) state.load(app, card) }
    val library by app.library.view.collectAsState()
    val downloads by app.downloads.state.collectAsState()
    val found = state.found
    val needed = remember(found, library.here, downloads) { state.needed(library.here, downloads) }
    val tracks = state.wanted(needed)

    fun leave() {
        state.cancel()
        nav.back()
    }
    Column(Modifier.fillMaxSize().padding(top = room.top)) {
        PageBar(nav, "Download all songs")
        Column(Modifier.padding(horizontal = room.margin)) {
            Text(card.title, maxLines = 2, overflow = TextOverflow.Ellipsis, style = MaterialTheme.typography.headlineMedium, color = look.text)
            if (tracks.isNotEmpty()) Small(listOfNotNull(lengthText(tracks), sizeText(tracks)).joinToString(" · "))
            Row(Modifier.padding(vertical = 12.dp), Arrangement.spacedBy(10.dp)) {
                MainButton(if (tracks.isEmpty()) "Download" else "Download ${songsText(tracks.size)}", Icons.Download, tracks.isNotEmpty()) {
                    app.downloadInTurn(tracks)
                    leave()
                }
                SideButton("Cancel", null) { leave() }
            }
        }
        val problem = state.problem
        when {
            problem != null -> Message("The songs couldn't be listed", problem) {
                SideButton("Try again", null) { state.load(app, card) }
            }
            found == null -> {
                Loading()
                Text(
                    state.progress?.let { (read, total) -> "Reading album ${read + 1} of $total" } ?: "Loading the songs",
                    Modifier.align(Alignment.CenterHorizontally), style = MaterialTheme.typography.bodyMedium, color = look.muted,
                )
            }
            else -> LazyColumn {
                if (found.unread.isNotEmpty()) {
                    item {
                        Column(Modifier.padding(horizontal = room.margin)) {
                            val more = if (found.unread.size > 4) " and ${found.unread.size - 4} more" else ""
                            Text(
                                "These couldn't be read, so their songs are missing: ${found.unread.take(4).joinToString()}$more.",
                                style = MaterialTheme.typography.bodyMedium, color = look.text,
                            )
                            TextButton({ state.load(app, card) }) { Text("Try again") }
                        }
                    }
                }
                item {
                    val here = found.songs.size - needed.size
                    val lines = listOfNotNull(
                        if (tracks.isNotEmpty()) "Press ✕ to remove what you don't want."
                        else if (found.songs.isEmpty()) "YouTube Music shows no songs here." else "Nothing is left to download.",
                        "A song that is on several albums is listed once.".takeIf { card.kind == Kind.ARTIST && tracks.isNotEmpty() },
                        "${songsText(here)} ${if (here == 1) "is" else "are"} on this phone already, or being downloaded.".takeIf { here > 0 },
                        app.mayUse(account, app.settings.accountLimit).takeIf { tracks.isNotEmpty() },
                    )
                    Small(lines.joinToString(" "), Modifier.padding(horizontal = room.margin, vertical = 4.dp))
                }
                // By album, so that a whole one can be removed at once.
                for ((album, songs) in tracks.groupBy { it.album }) {
                    if (card.kind == Kind.ARTIST) item { AlbumRow(album ?: "Other songs", songs) { state.leaveOut(app, songs) } }
                    items(songs, { it.id }) { t -> ChoiceRow(t) { state.leaveOut(app, listOf(t)) } }
                }
            }
        }
    }
}

@Composable
private fun Small(text: String, modifier: Modifier = Modifier) =
    Text(text, modifier, style = MaterialTheme.typography.bodySmall, color = look.muted)

@Composable
private fun AlbumRow(title: String, songs: List<Track>, onRemove: () -> Unit) {
    Row(
        Modifier.fillMaxWidth().padding(start = room.margin, end = room.margin - 12.dp, top = 12.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Column(Modifier.weight(1f)) {
            Text(title, maxLines = 1, overflow = TextOverflow.Ellipsis, style = MaterialTheme.typography.titleMedium, color = look.text)
            Small(songsText(songs.size))
        }
        TextButton(onRemove) { Text("Remove all") }
    }
}

@Composable
private fun ChoiceRow(track: Track, onRemove: () -> Unit) {
    Row(
        Modifier.fillMaxWidth().heightIn(min = 64.dp).padding(start = room.margin, end = room.margin - 12.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Picture(pictureOf(track), track.id, Modifier.size(48.dp), Corners.row)
        Column(Modifier.weight(1f).padding(horizontal = 12.dp)) {
            Text(track.title, maxLines = 1, overflow = TextOverflow.Ellipsis, style = MaterialTheme.typography.bodyLarge, color = look.text)
            Text(
                track.artists.joinToString(", ").ifEmpty { "Unknown artist" }, maxLines = 1, overflow = TextOverflow.Ellipsis,
                style = MaterialTheme.typography.bodySmall, color = look.muted,
            )
        }
        track.durationMs?.let { Text(timeText(it), style = MaterialTheme.typography.labelMedium, color = look.muted) }
        IconButton(onRemove) { Icon(Icons.Close, "Remove ${track.title} from this list", tint = look.muted) }
    }
}

/** How far the downloads are that were asked for together, or how they went. */
@Composable
fun BatchLine(app: App, nav: Nav) {
    val batch by app.downloads.batch.collectAsState()
    val b = batch ?: return
    Row(
        Modifier.fillMaxWidth().padding(start = room.margin, end = room.margin - 12.dp, bottom = 8.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(
            b.text, Modifier.weight(1f), style = MaterialTheme.typography.bodyMedium, color = look.text,
        )
        if (b.end != null && b.signIn) TextButton({ nav.open(Route.SignIn) }) { Text("Sign in") }
        if (b.end == null) TextButton({ app.downloads.stopAll() }) { Text("Stop") }
        else TextButton({ app.downloads.forgetBatch() }) { Text("OK") }
    }
}
