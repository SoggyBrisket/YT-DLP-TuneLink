package tunelink.ui

import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.animateScrollBy
import androidx.compose.foundation.interaction.DragInteraction
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyListState
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.produceState
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.selected
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import tunelink.App
import tunelink.core.Lyrics
import tunelink.core.Track
import tunelink.play.PlayerState

/** After scrolling by hand, before it follows the music again. */
private const val READING_MILLIS = 5_000

private class Words(val trackId: String, val lyrics: Lyrics?)

/** The words of the playing song. With times, they follow the music, and a press on a line goes there. */
@Composable
fun LyricsPane(app: App, state: PlayerState, track: Track, modifier: Modifier = Modifier) {
    val rev by app.extras.rev.collectAsState()
    val finding by app.extras.finding.collectAsState()
    val loaded by produceState<Words?>(null, track.id, rev) { value = Words(track.id, app.extras.lyrics(track.id)) }
    val words = loaded?.takeIf { it.trackId == track.id } ?: return Box(modifier)
    val lyrics = words.lyrics
    if (lyrics == null) {
        Box(modifier.fillMaxSize(), Alignment.Center) {
            Text(
                if (track.id in finding) "Looking for lyrics" else "No lyrics for this song.",
                textAlign = TextAlign.Center, style = MaterialTheme.typography.bodyMedium, color = look.muted,
            )
        }
        return
    }
    val lines = remember(lyrics) { lyrics.lines() }
    val list = remember(lyrics) { LazyListState() }
    val at = position(app, state, everyMillis = 200)
    val now = if (lyrics.timed) lines.indexOfLast { (it.startMs ?: 0) <= at } else -1
    Follow(list, now)
    LazyColumn(modifier.fillMaxSize(), list, PaddingValues(vertical = 16.dp)) {
        itemsIndexed(lines) { i, line ->
            val start = line.startMs
            if (start == null) {
                Text(line.words, Modifier.fillMaxWidth().padding(vertical = 3.dp), style = MaterialTheme.typography.bodyLarge, color = look.text)
            } else {
                Text(
                    line.words.ifEmpty { "♪" },
                    Modifier.fillMaxWidth().clickable(onClickLabel = "Play from here") { app.player.seekTo(start) }
                        .semantics { selected = i == now }.padding(vertical = 8.dp),
                    style = MaterialTheme.typography.titleLarge, color = if (i == now) look.text else look.muted,
                )
            }
        }
        if (lyrics.source.isNotEmpty()) {
            item {
                Text(
                    "Lyrics from ${lyrics.source}", Modifier.padding(top = 20.dp),
                    style = MaterialTheme.typography.bodySmall, color = look.muted,
                )
            }
        }
    }
}

/** Keeps the line that is sung in the middle. */
@Composable
private fun Follow(list: LazyListState, now: Int) {
    var touched by remember(list) { mutableStateOf(0L) }
    LaunchedEffect(list) {
        list.interactionSource.interactions.collect { if (it is DragInteraction) touched = System.nanoTime() }
    }
    LaunchedEffect(list, now) {
        val isReading = touched != 0L && System.nanoTime() - touched < READING_MILLIS * 1_000_000L
        if (now < 0 || isReading) return@LaunchedEffect
        val view = list.layoutInfo
        val middle = (view.viewportStartOffset + view.viewportEndOffset) / 2
        val line = view.visibleItemsInfo.find { it.index == now }
        if (line != null) list.animateScrollBy((line.offset + line.size / 2 - middle).toFloat())
        else list.scrollToItem(now, -middle)
    }
}
