package tunelink.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.compositionLocalOf
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Shape
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.delay
import tunelink.core.Track
import tunelink.media.Card
import tunelink.media.Download
import tunelink.media.Kind
import tunelink.media.picture
import tunelink.media.otherStillOf
import tunelink.media.stillOf

/** The covers saved on this phone, by track id. */
val LocalPictures = compositionLocalOf<Map<String, String>> { emptyMap() }

/** The song's saved cover, or else where it is on the web. */
@Composable
fun pictureOf(track: Track): String? = LocalPictures.current[track.id] ?: track.picture

/**
 * The song's or album's picture over a colour of its own, so that a missing one still looks fine. One that
 * can't be loaded is asked for again after a while. [seed] is the id: a song also has a still from its video.
 */
@Composable
fun Picture(url: String?, seed: String, modifier: Modifier, shape: Shape = Corners.card) {
    val colors = remember(seed) { coverColors(seed).toList() }
    Box(modifier.clip(shape).background(Brush.linearGradient(colors)), Alignment.Center) {
        Icon(Icons.Music, null, Modifier.fillMaxSize(0.4f), tint = Color.White.copy(alpha = 0.75f))
        val places = remember(url, seed) { (listOfNotNull(url) + stills(seed)).distinct() }
        if (url == null) return@Box
        var failures by remember(places) { mutableStateOf(0) }
        var tried by remember(places) { mutableStateOf(0) } // is behind the failures while it waits
        LaunchedEffect(places, failures) {
            if (failures > 0 && failures % places.size == 0) delay(pauseAfter(failures / places.size))
            tried = failures
        }
        if (tried == failures) key(places, tried) {
            LocalPlatform.current.WebPicture(places[tried % places.size], Modifier.fillMaxSize()) { failures = tried + 1 }
        }
    }
}

private fun stills(id: String) = Track(id, "").videoId?.let { listOf(stillOf(it), otherStillOf(it)) }.orEmpty()

/** Milliseconds until a picture is asked for again, once all its addresses failed so many times. */
internal fun pauseAfter(rounds: Int): Long = listOf(2_000L, 10_000L, 30_000L).getOrElse(rounds - 1) { 60_000L }

fun timeText(ms: Long): String {
    val seconds = ms / 1000
    val rest = "%02d".format(seconds % 60)
    return if (seconds < 3600) "${seconds / 60}:$rest" else "${seconds / 3600}:${"%02d".format(seconds / 60 % 60)}:$rest"
}

fun scoreText(score: Int) = if (score > 0) "+$score" else "$score".replace('-', '−')

fun songsText(n: Int) = if (n == 1) "1 song" else "$n songs"

fun Track.by(): String = listOfNotNull(artists.joinToString(", ").ifEmpty { null }, album).joinToString(" · ")

/** One thing in a song's menu. */
class Action(val name: String, val icon: ImageVector, val run: () -> Unit)

/** Where a song's audio is, shown beside it. */
enum class Whereabouts { HERE, ON_PC, YOUTUBE }

@Composable
fun SongRow(
    track: Track,
    onPlay: () -> Unit,
    actions: List<Action>,
    modifier: Modifier = Modifier,
    isPlaying: Boolean = false,
    score: Int? = null,
    where: Whereabouts = Whereabouts.YOUTUBE,
    download: Download? = null,
    leading: @Composable () -> Unit = {},
) {
    Row(
        modifier.fillMaxWidth().heightIn(min = 64.dp).clickable(onClickLabel = "Play", onClick = onPlay)
            .padding(start = room.margin, end = room.margin - 12.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        leading()
        Picture(pictureOf(track), track.id, Modifier.size(48.dp), Corners.row)
        Column(Modifier.weight(1f).padding(horizontal = 12.dp)) {
            Text(
                track.title, maxLines = 1, overflow = TextOverflow.Ellipsis,
                style = MaterialTheme.typography.bodyLarge, color = if (isPlaying) look.accent else look.text,
            )
            val problem = (download as? Download.Failed)?.reason
            Text(
                problem ?: track.by().ifEmpty { "Unknown artist" }, maxLines = 1, overflow = TextOverflow.Ellipsis,
                style = MaterialTheme.typography.bodySmall, color = look.muted,
            )
        }
        if (score != null && score != 0) {
            Text(
                scoreText(score), Modifier.padding(end = 8.dp).semantics { contentDescription = "Score $score" },
                style = MaterialTheme.typography.labelMedium, color = if (score > 0) look.accent else look.text,
            )
        }
        when (download) {
            is Download.Running -> Ring(download.total?.let { download.done.toFloat() / it })
            Download.Waiting -> Ring(null)
            is Download.Failed -> Mark(Icons.Warning, "Download failed")
            null -> when (where) {
                Whereabouts.HERE -> Mark(Icons.Check, "On this phone")
                Whereabouts.ON_PC -> Mark(Icons.Devices, "On the PC")
                Whereabouts.YOUTUBE -> Unit
            }
        }
        track.durationMs?.let {
            Text(
                timeText(it), Modifier.padding(start = 8.dp),
                style = MaterialTheme.typography.labelMedium, color = look.muted,
            )
        }
        Menu("More for ${track.title}", actions)
    }
}

@Composable
private fun Mark(icon: ImageVector, name: String) = Icon(icon, name, Modifier.size(18.dp), tint = look.muted)

@Composable
private fun Ring(share: Float?) {
    val modifier = Modifier.size(18.dp).semantics { contentDescription = "Downloading" }
    if (share == null) {
        CircularProgressIndicator(modifier, strokeWidth = 2.dp)
    } else {
        CircularProgressIndicator(progress = share.coerceIn(0f, 1f), modifier, strokeWidth = 2.dp)
    }
}

@Composable
fun Menu(name: String, actions: List<Action>, icon: ImageVector = Icons.More) {
    if (actions.isEmpty()) return Spacer(Modifier.width(12.dp))
    var isOpen by remember { mutableStateOf(false) }
    Box {
        IconButton({ isOpen = true }) { Icon(icon, name, tint = look.muted) }
        DropdownMenu(isOpen, { isOpen = false }, Modifier.background(look.surface)) {
            for (action in actions) {
                DropdownMenuItem(
                    text = { Text(action.name) },
                    leadingIcon = { Icon(action.icon, null) },
                    onClick = {
                        isOpen = false
                        action.run()
                    },
                )
            }
        }
    }
}

@Composable
fun Heading(text: String, modifier: Modifier = Modifier) {
    Text(
        text, modifier.padding(start = room.margin, end = room.margin, top = 24.dp, bottom = 12.dp),
        style = MaterialTheme.typography.titleLarge, color = look.text,
    )
}

/** A picture with two lines under it. Artists are round. */
@Composable
fun Tile(title: String, subtitle: String, url: String?, seed: String, isRound: Boolean = false, onClick: () -> Unit) {
    Column(Modifier.width(room.card).clip(Corners.card).clickable(onClick = onClick)) {
        Picture(url, seed, Modifier.fillMaxWidth().aspectRatio(1f), if (isRound) CircleShape else Corners.card)
        val align = if (isRound) TextAlign.Center else TextAlign.Start
        Text(
            title, Modifier.fillMaxWidth().padding(top = 8.dp), maxLines = 1, overflow = TextOverflow.Ellipsis,
            textAlign = align, style = MaterialTheme.typography.bodyLarge, color = look.text,
        )
        Text(
            subtitle, Modifier.fillMaxWidth(), maxLines = 1, overflow = TextOverflow.Ellipsis,
            textAlign = align, style = MaterialTheme.typography.bodySmall, color = look.muted,
        )
    }
}

@Composable
fun CardRow(cards: List<Card>, onOpen: (Card) -> Unit) {
    LazyRow(contentPadding = PaddingValues(horizontal = room.margin), horizontalArrangement = Arrangement.spacedBy(GAP)) {
        items(cards) { card ->
            Tile(card.title, card.subtitle, card.picture, card.id, card.kind == Kind.ARTIST) { onOpen(card) }
        }
    }
}

@Composable
fun TrackTiles(tracks: List<Track>, onPlay: (Int) -> Unit) {
    LazyRow(contentPadding = PaddingValues(horizontal = room.margin), horizontalArrangement = Arrangement.spacedBy(GAP)) {
        items(tracks.size) { i ->
            val t = tracks[i]
            Tile(t.title, t.artists.joinToString(", "), pictureOf(t), t.id) { onPlay(i) }
        }
    }
}

@Composable
fun MainButton(text: String, icon: ImageVector?, isEnabled: Boolean = true, onClick: () -> Unit) {
    Button(onClick, enabled = isEnabled) { ButtonContent(text, icon) }
}

@Composable
fun SideButton(text: String, icon: ImageVector?, isEnabled: Boolean = true, onClick: () -> Unit) {
    Button(
        onClick, enabled = isEnabled,
        colors = ButtonDefaults.buttonColors(containerColor = look.surface, contentColor = look.text),
    ) { ButtonContent(text, icon) }
}

@Composable
internal fun ButtonContent(text: String, icon: ImageVector?) {
    if (icon != null) Icon(icon, null, Modifier.padding(end = 6.dp).size(18.dp))
    Text(text, maxLines = 1)
}

/** For a page with nothing on it: why, and what to do. */
@Composable
fun Message(title: String, text: String, modifier: Modifier = Modifier, action: @Composable () -> Unit = {}) {
    Column(
        modifier.fillMaxWidth().padding(32.dp),
        Arrangement.spacedBy(12.dp), Alignment.CenterHorizontally,
    ) {
        Text(title, textAlign = TextAlign.Center, style = MaterialTheme.typography.titleMedium, color = look.text)
        Text(text, textAlign = TextAlign.Center, style = MaterialTheme.typography.bodyMedium, color = look.muted)
        action()
    }
}

@Composable
fun Loading(modifier: Modifier = Modifier) {
    Box(modifier.fillMaxWidth().padding(48.dp), Alignment.Center) { CircularProgressIndicator() }
}
