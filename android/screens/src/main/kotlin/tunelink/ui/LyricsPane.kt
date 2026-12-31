package tunelink.ui

import androidx.compose.animation.core.tween
import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.animateScrollBy
import androidx.compose.foundation.gestures.scrollBy
import androidx.compose.foundation.interaction.DragInteraction
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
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
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.produceState
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.runtime.withFrameNanos
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.selected
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.delay
import tunelink.App
import tunelink.core.Lyrics
import tunelink.core.Track
import tunelink.media.MediaFailed
import tunelink.media.Translations
import tunelink.play.PlayerState

/** After scrolling by hand, before it follows the music again. */
private const val READING_MILLIS = 5_000
private const val GLIDE_MILLIS = 350

private class Words(val trackId: String, val lyrics: Lyrics?)

/** What stands under the lines, and what to tell the person. */
private class Translated(val lines: List<String>? = null, val note: String = "")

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
    val chosen by app.settings.translateTo.state.collectAsState()
    val wanted by app.settings.translateLyrics.state.collectAsState()
    val to = remember(chosen) { Translations.language(chosen) }
    val isOffered = remember(lyrics, to) { Translations.isOffered(lyrics, to) }
    val under = if (isOffered && wanted) translated(app, track.id, lyrics, to) else Translated()
    Column(modifier.fillMaxSize()) {
        if (isOffered) {
            Row(Modifier.fillMaxWidth(), Arrangement.spacedBy(12.dp), Alignment.CenterVertically) {
                Text(under.note, Modifier.weight(1f), style = MaterialTheme.typography.bodySmall, color = look.muted)
                Chip("Translate", wanted) { app.settings.translateLyrics.set(!wanted) }
            }
        }
        Lines(app, state, lyrics, under.lines, Modifier.weight(1f))
    }
}

@Composable
private fun translated(app: App, trackId: String, lyrics: Lyrics, to: String): Translated =
    // By song, so that the last one's lines are never under these.
    key(trackId, lyrics, to) {
        produceState(Translated()) {
            value = try {
                val lines = app.translations.kept(trackId, lyrics, to) ?: run {
                    value = Translated(note = "Translating…")
                    app.translations.make(trackId, lyrics, to)
                }
                if (lines.any { it.isNotEmpty() }) Translated(lines)
                else Translated(note = "These lyrics are already in ${Translations.LANGUAGES[to]}.")
            } catch (e: MediaFailed) {
                Translated(note = e.message.orEmpty())
            }
        }.value
    }

@Composable
private fun Lines(app: App, state: PlayerState, lyrics: Lyrics, under: List<String>?, modifier: Modifier) = BoxWithConstraints(modifier) {
    val lines = remember(lyrics) { lyrics.lines() }
    val list = remember(lyrics) { LazyListState() }
    val at = position(app, state, everyMillis = 200)
    val now = if (lyrics.timed) lines.indexOfLast { (it.startMs ?: 0) <= at } else -1
    Follow(list, now, under)
    // Room below, so that the last line can be in the middle too.
    val room = PaddingValues(top = 16.dp, bottom = if (lyrics.timed) maxOf(16.dp, maxHeight / 2) else 16.dp)
    LazyColumn(Modifier.fillMaxSize(), list, room) {
        itemsIndexed(lines) { i, line ->
            val start = line.startMs
            val isSung = i == now
            val meaning = under?.getOrNull(i).orEmpty()
            if (start == null) {
                Column(Modifier.fillMaxWidth().padding(vertical = if (meaning.isEmpty()) 3.dp else 6.dp)) {
                    Text(line.words, style = MaterialTheme.typography.bodyLarge, color = look.text)
                    if (meaning.isNotEmpty()) Text(meaning, style = MaterialTheme.typography.bodyMedium, color = look.muted)
                }
            } else {
                Column(
                    Modifier.fillMaxWidth().clickable(onClickLabel = "Play from here") { app.player.seekTo(start) }
                        .semantics(mergeDescendants = true) { selected = isSung }.padding(vertical = 8.dp),
                ) {
                    val style = MaterialTheme.typography.titleLarge
                    Text(
                        line.words.ifEmpty { "♪" }, color = if (isSung) look.text else look.muted,
                        style = if (isSung) style.copy(fontSize = 21.sp, lineHeight = 27.sp, fontWeight = FontWeight.Bold) else style,
                    )
                    if (meaning.isNotEmpty()) {
                        val small = MaterialTheme.typography.bodyMedium
                        Text(
                            meaning, Modifier.padding(top = 2.dp), color = if (isSung) look.accent else look.muted,
                            style = if (isSung) small.copy(fontWeight = FontWeight.SemiBold) else small,
                        )
                    }
                }
            }
        }
        val by = listOfNotNull(
            lyrics.source.ifEmpty { null }?.let { "Lyrics from $it" }, if (under == null) null else "Translated by Google",
        )
        if (by.isNotEmpty()) {
            item {
                Text(
                    by.joinToString(" · "), Modifier.padding(top = 20.dp),
                    style = MaterialTheme.typography.bodySmall, color = look.muted,
                )
            }
        }
    }
}

/** When a finger last began or ended to scroll. */
private class Touch(val at: Long, val isHeld: Boolean)

/** Keeps the line that is sung in the middle, except for a while after scrolling by hand. */
@Composable
private fun Follow(list: LazyListState, now: Int, under: List<String>?) {
    var touched by remember(list) { mutableStateOf<Touch?>(null) }
    LaunchedEffect(list) {
        list.interactionSource.interactions.collect {
            if (it is DragInteraction) touched = Touch(System.nanoTime(), it is DragInteraction.Start)
        }
    }
    LaunchedEffect(list, now, touched, under) {
        if (now < 0 || touched?.isHeld == true) return@LaunchedEffect
        touched?.let { delay(READING_MILLIS - (System.nanoTime() - it.at) / 1_000_000) }
        withFrameNanos { } // the line that is sung is larger, and a translation moves them all
        fun away() = list.layoutInfo.run {
            visibleItemsInfo.find { it.index == now }?.let { it.offset + it.size / 2 - (viewportStartOffset + viewportEndOffset) / 2f }
        }
        val near = away()
        if (near != null) {
            list.animateScrollBy(near, tween(GLIDE_MILLIS))
        } else {
            list.scrollToItem(now, -list.layoutInfo.run { viewportStartOffset + viewportEndOffset } / 2)
            withFrameNanos { } // now its height is known
            away()?.let { list.scrollBy(it) }
        }
    }
}
