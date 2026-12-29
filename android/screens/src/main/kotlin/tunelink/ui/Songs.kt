package tunelink.ui

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import tunelink.App
import tunelink.LibraryView
import tunelink.core.Track
import tunelink.devices.DeviceView
import tunelink.media.Download
import tunelink.play.PlayerState

/** What every list of songs shows beside each song. */
class SongFacts(
    val library: LibraryView,
    private val devices: List<DeviceView>,
    private val downloads: Map<String, Download>,
    val player: PlayerState,
) {
    fun where(trackId: String) = when {
        trackId in library.here -> Whereabouts.HERE
        deviceWith(trackId) != null -> Whereabouts.ON_PC
        else -> Whereabouts.YOUTUBE
    }

    fun deviceWith(trackId: String) = devices.find { trackId in it.files }

    fun download(trackId: String) = downloads[trackId]
}

@Composable
fun rememberFacts(app: App): SongFacts {
    val library by app.library.view.collectAsState()
    val devices by app.devices.view.collectAsState()
    val downloads by app.downloads.state.collectAsState()
    val player by app.player.state.collectAsState()
    return SongFacts(library, devices, downloads, player)
}

/** A song with the usual menu. [more] adds what only makes sense on that page. */
@Composable
fun Song(
    app: App,
    facts: SongFacts,
    track: Track,
    onPlay: () -> Unit,
    modifier: Modifier = Modifier,
    more: List<Action> = emptyList(),
    leading: @Composable () -> Unit = {},
) {
    var picks by remember { mutableStateOf(false) }
    val isKept = track.id in facts.library.trackIds
    val where = facts.where(track.id)
    val download = facts.download(track.id)
    val actions = buildList {
        add(Action("Play next", Icons.Next) { app.player.playNext(track) })
        add(Action("Add to queue", Icons.Queue) { app.player.addToQueue(track) })
        add(Action("Add to playlist", Icons.Playlist) { picks = true })
        if (!isKept) add(Action("Add to library", Icons.Library) { app.keep(track) })
        add(Action("Like", Icons.Like) { app.vote(track, like = true) })
        if (isKept) add(Action("Dislike", Icons.Dislike) { app.vote(track, like = false) })
        val pc = facts.deviceWith(track.id)
        when {
            download is Download.Running || download == Download.Waiting ->
                add(Action("Stop the download", Icons.Download) { app.downloads.cancel(track.id) })
            where == Whereabouts.HERE -> Unit
            pc != null && isKept -> add(
                Action("Copy from ${pc.peer.name}", Icons.Devices) { app.devices.copy(pc.peer, setOf(track.id)) },
            )
            track.videoId != null -> add(Action("Download", Icons.Download) { app.download(listOf(track)) })
        }
        addAll(more)
        if (isKept) add(Action("Remove from library", Icons.Delete) { app.remove(track) })
    }
    SongRow(
        track, onPlay, actions, modifier,
        isPlaying = facts.player.track?.id == track.id,
        score = if (isKept) facts.library.score(track.id) else null,
        where = where, download = download, leading = leading,
    )
    if (picks) PlaylistPicker(app, listOf(track)) { picks = false }
}

@Composable
fun PlaylistPicker(app: App, tracks: List<Track>, onClose: () -> Unit) {
    val library by app.library.view.collectAsState()
    var isNew by remember { mutableStateOf(false) }
    if (isNew) return NameDialog("New playlist", "", "Create", onClose) { app.createPlaylist(it, tracks) }
    AlertDialog(
        onDismissRequest = onClose,
        containerColor = look.surface,
        title = { Text("Add to playlist", style = MaterialTheme.typography.titleLarge) },
        text = {
            LazyColumn(Modifier.heightIn(max = 360.dp)) {
                item { PickerRow("New playlist", "") { isNew = true } }
                items(library.playlists, { it.id }) { p ->
                    PickerRow(p.name, songsText(p.trackCount)) {
                        app.addToPlaylist(p.id, p.name, tracks)
                        onClose()
                    }
                }
            }
        },
        confirmButton = { TextButton(onClose) { Text("Cancel") } },
    )
}

@Composable
private fun PickerRow(name: String, detail: String, onClick: () -> Unit) {
    Row(Modifier.fillMaxWidth().clickable(onClick = onClick).padding(vertical = 14.dp), verticalAlignment = Alignment.CenterVertically) {
        Icon(if (detail.isEmpty()) Icons.Plus else Icons.Queue, null, Modifier.padding(end = 14.dp), tint = look.accent)
        Column {
            Text(name, style = MaterialTheme.typography.bodyLarge, color = look.text)
            if (detail.isNotEmpty()) Text(detail, style = MaterialTheme.typography.bodySmall, color = look.muted)
        }
    }
}

@Composable
fun NameDialog(title: String, first: String, button: String, onClose: () -> Unit, onDone: (String) -> Unit) {
    var name by remember { mutableStateOf(first) }
    AlertDialog(
        onDismissRequest = onClose,
        containerColor = look.surface,
        title = { Text(title, style = MaterialTheme.typography.titleLarge) },
        text = { OutlinedTextField(name, { name = it.take(200) }, singleLine = true, label = { Text("Name") }) },
        confirmButton = {
            TextButton(
                {
                    onDone(name)
                    onClose()
                },
                enabled = name.isNotBlank(),
            ) { Text(button) }
        },
        dismissButton = { TextButton(onClose) { Text("Cancel") } },
    )
}

/** The line at the top of a page that isn't a main one. */
@Composable
fun PageBar(nav: Nav, title: String, actions: @Composable () -> Unit = {}) {
    Row(Modifier.fillMaxWidth().padding(horizontal = room.margin - 12.dp, vertical = 4.dp), verticalAlignment = Alignment.CenterVertically) {
        IconButton({ nav.back() }) { Icon(Icons.Back, "Back", tint = look.text) }
        Text(title, Modifier.weight(1f).padding(start = 4.dp), maxLines = 1, style = MaterialTheme.typography.titleMedium, color = look.text)
        actions()
        Spacer(Modifier.padding(2.dp))
    }
}
