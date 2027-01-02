package tunelink.ui

import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.slideInVertically
import androidx.compose.animation.slideOutVertically
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.Orientation
import androidx.compose.foundation.gestures.detectHorizontalDragGestures
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.gestures.draggable
import androidx.compose.foundation.gestures.rememberDraggableState
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.FilledIconButton
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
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
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.semantics.ProgressBarRangeInfo
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.progressBarRangeInfo
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.setProgress
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.delay
import tunelink.App
import tunelink.core.Track
import tunelink.media.Download
import tunelink.play.Meanwhile
import tunelink.play.PlayerState
import tunelink.play.Repeat

/** The place of the playing song, asked again and again while it moves. */
@Composable
internal fun position(app: App, state: PlayerState, everyMillis: Long = 500): Long {
    var at by remember(state.track?.id, state.index) { mutableStateOf(app.player.positionMs) }
    LaunchedEffect(state) {
        while (true) {
            at = app.player.positionMs
            if (!state.isPlaying) break
            delay(everyMillis)
        }
    }
    return at
}

/** Calls [onSwipe] when the finger moved far enough up, or down. */
@Composable
private fun Modifier.onSwipe(up: Boolean, onSwipe: () -> Unit): Modifier {
    var moved by remember { mutableStateOf(0f) }
    val far = with(LocalDensity.current) { 40.dp.toPx() }
    return draggable(
        rememberDraggableState { moved += it }, Orientation.Vertical,
        onDragStarted = { moved = 0f },
        onDragStopped = { if (if (up) moved < -far else moved > far) onSwipe() },
    )
}

@Composable
private fun TitleAndArtist(track: Track, detail: String, modifier: Modifier) {
    Column(modifier.padding(horizontal = 12.dp)) {
        Text(
            track.title, maxLines = 1, overflow = TextOverflow.Ellipsis,
            style = MaterialTheme.typography.bodyLarge, color = look.text,
        )
        Text(
            detail, maxLines = 1, overflow = TextOverflow.Ellipsis,
            style = MaterialTheme.typography.bodySmall, color = look.muted,
        )
    }
}

/** Which song is on its way, when it starts, and what plays until then. */
@Composable
fun ComingLine(app: App, state: PlayerState, modifier: Modifier = Modifier.background(look.panel)) {
    val coming = state.coming ?: return
    val left by produceState(app.played.heldSeconds(coming.track.id), coming.track.id) {
        while (true) {
            value = app.played.heldSeconds(coming.track.id)
            delay(500)
        }
    }
    val whenever = if (left > 0) "in $left s (YouTube ads)" else "as soon as it’s here"
    Row(
        modifier.fillMaxWidth().padding(start = 16.dp, end = 4.dp, top = 6.dp, bottom = 6.dp).heightIn(min = 48.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Column(Modifier.weight(1f)) {
            val title = coming.track.title
            Text(
                if (coming.meanwhile == Meanwhile.NOTHING) title else "Next: $title", maxLines = 1,
                overflow = TextOverflow.Ellipsis, style = MaterialTheme.typography.bodyMedium, color = look.text,
            )
            Text(
                when (coming.meanwhile) {
                    Meanwhile.NOTHING -> "Starts $whenever"
                    Meanwhile.THIS_SONG -> "Starts $whenever. This song plays until then"
                    Meanwhile.SAVED_SONG -> "Starts $whenever. A saved song plays until then"
                },
                maxLines = 2, overflow = TextOverflow.Ellipsis, style = MaterialTheme.typography.bodySmall, color = look.muted,
            )
        }
        TextButton({ app.player.stopWaiting() }) { Text("Cancel", color = look.accent) }
    }
}

@Composable
fun MiniPlayer(app: App, onOpen: () -> Unit) {
    val state by app.player.state.collectAsState()
    val track = state.track ?: return
    val share = if (state.durationMs > 0) position(app, state).toFloat() / state.durationMs else 0f
    Column(Modifier.fillMaxWidth().background(look.panel).onSwipe(up = true, onOpen)) {
        Box(Modifier.fillMaxWidth().height(2.dp).background(look.line)) {
            Box(Modifier.fillMaxWidth(share.coerceIn(0f, 1f)).fillMaxHeight().background(look.accent))
        }
        Row(
            Modifier.fillMaxWidth().clickable(onClickLabel = "Open the player", onClick = onOpen)
                .padding(start = 16.dp, end = 4.dp).height(64.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Picture(pictureOf(track), track.id, Modifier.size(44.dp), Corners.row)
            TitleAndArtist(track, state.problem ?: track.artists.joinToString(", "), Modifier.weight(1f))
            SaveButton(app, track, Modifier.padding(end = 8.dp))
            PlayButton(app, state, 40.dp)
            IconButton({ app.player.next() }) { Icon(Icons.Next, "Next song", tint = look.text) }
        }
    }
}

/** Below everything on the unfolded phone. */
@Composable
fun PlayerBar(app: App, onOpen: () -> Unit) {
    val state by app.player.state.collectAsState()
    val track = state.track ?: return
    Row(
        Modifier.fillMaxWidth().background(look.panel).onSwipe(up = true, onOpen).height(96.dp).padding(horizontal = 16.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Row(
            Modifier.weight(1f).clip(Corners.card).clickable(onClickLabel = "Open the player", onClick = onOpen),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Picture(pictureOf(track), track.id, Modifier.size(56.dp), Corners.row)
            TitleAndArtist(track, state.problem ?: track.artists.joinToString(", "), Modifier.weight(1f))
        }
        Column(Modifier.weight(1.25f), horizontalAlignment = Alignment.CenterHorizontally) {
            Controls(app, state, Modifier.widthIn(max = 300.dp), 40.dp)
            Timeline(app, state, 24.dp)
        }
        Row(Modifier.weight(1f), Arrangement.End, Alignment.CenterVertically) {
            SaveButton(app, track)
            Votes(app, state)
            IconButton(onOpen) { Icon(Icons.Expand, "Open the player", Modifier.size(20.dp), tint = look.muted) }
        }
    }
}

@Composable
private fun PlayButton(app: App, state: PlayerState, size: Dp) {
    Box(contentAlignment = Alignment.Center) {
        FilledIconButton({ app.player.toggle() }, Modifier.size(size)) {
            Icon(
                if (state.isPlaying) Icons.Pause else Icons.Play,
                if (state.isPlaying) "Pause" else "Play", Modifier.size(size * 0.55f),
            )
        }
        if (state.isWaiting) CircularProgressIndicator(Modifier.size(size + 6.dp), strokeWidth = 3.dp)
    }
}

/** Only for a song that would be gone again after a while. */
@Composable
internal fun SaveButton(app: App, track: Track, modifier: Modifier = Modifier) {
    val library by app.library.view.collectAsState()
    val played by app.played.state.collectAsState()
    val downloads by app.downloads.state.collectAsState()
    if (track.id !in played || track.id in library.here) return
    val isSaving = downloads[track.id].let { it is Download.Running || it == Download.Waiting }
    OutlinedButton(
        { app.save(track) }, modifier, enabled = !isSaving,
        colors = ButtonDefaults.outlinedButtonColors(contentColor = look.accent, disabledContentColor = look.muted),
        border = BorderStroke(1.dp, if (isSaving) look.line else look.accent),
        contentPadding = PaddingValues(horizontal = 14.dp),
    ) { Text(if (isSaving) "Saving…" else "Save", maxLines = 1, style = MaterialTheme.typography.labelLarge) }
}

/** Dislike, score and like of the playing song. */
@Composable
private fun Votes(app: App, state: PlayerState, modifier: Modifier = Modifier) {
    val library by app.library.view.collectAsState()
    val track = state.track ?: return
    val score = library.score(track.id)
    val isKept = track.id in library.trackIds
    Row(modifier, Arrangement.Center, Alignment.CenterVertically) {
        // A song that isn't in the library can be liked, which keeps it, but not disliked.
        IconButton({ app.vote(track, like = false) }, enabled = isKept) {
            Icon(Icons.Dislike, "Dislike", tint = if (isKept) look.text else look.muted.copy(alpha = 0.5f))
        }
        val color = if (score > 0) look.accent else if (score < 0) look.text else look.muted
        Text(
            scoreText(score), Modifier.widthIn(min = 40.dp).semantics { contentDescription = "Score $score" },
            textAlign = TextAlign.Center, style = MaterialTheme.typography.titleMedium, color = color,
        )
        IconButton({ app.vote(track, like = true) }) { Icon(Icons.Like, "Like", tint = look.text) }
    }
}

@Composable
private fun Timeline(app: App, state: PlayerState, height: Dp) {
    val at = position(app, state)
    val length = state.durationMs.coerceAtLeast(1)
    var dragged by remember(state.track?.id) { mutableStateOf<Float?>(null) }
    val share = dragged ?: (at.toFloat() / length).coerceIn(0f, 1f)
    val seek by rememberUpdatedState { to: Float -> app.player.seekTo((to * length).toLong()) }
    val colors = look
    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
        val time = @Composable { ms: Long, align: TextAlign ->
            Text(timeText(ms), Modifier.widthIn(min = 34.dp), textAlign = align, style = MaterialTheme.typography.labelMedium, color = look.muted)
        }
        time((share * length).toLong(), TextAlign.Start)
        Box(
            Modifier.weight(1f).height(height).padding(horizontal = 10.dp)
                .semantics {
                    contentDescription = "Position in the song"
                    progressBarRangeInfo = ProgressBarRangeInfo(share, 0f..1f)
                    setProgress {
                        seek(it.coerceIn(0f, 1f))
                        true
                    }
                }
                .pointerInput(state.track?.id) { detectTapGestures { seek((it.x / size.width).coerceIn(0f, 1f)) } }
                .pointerInput(state.track?.id) {
                    detectHorizontalDragGestures(
                        onDragStart = { dragged = (it.x / size.width).coerceIn(0f, 1f) },
                        onDragEnd = {
                            dragged?.let(seek)
                            dragged = null
                        },
                        onDragCancel = { dragged = null },
                    ) { change, _ ->
                        change.consume()
                        dragged = (change.position.x / size.width).coerceIn(0f, 1f)
                    }
                }
                .drawBehind {
                    val y = center.y
                    val x = size.width * share
                    val thick = 4.dp.toPx()
                    drawLine(colors.line, center.copy(x = 0f), center.copy(x = size.width), thick, StrokeCap.Round)
                    drawLine(colors.accent, center.copy(x = 0f), center.copy(x = x), thick, StrokeCap.Round)
                    drawCircle(colors.accent, (if (dragged == null) 6.dp else 9.dp).toPx(), Offset(x, y))
                },
        )
        time(state.durationMs, TextAlign.End)
    }
}

@Composable
private fun Controls(app: App, state: PlayerState, modifier: Modifier, playSize: Dp) {
    Row(modifier.fillMaxWidth(), Arrangement.SpaceBetween, Alignment.CenterVertically) {
        ToggleIcon(Icons.Shuffle, if (state.isSmart) "Smart shuffle is on" else "Smart shuffle is off", state.isSmart) {
            app.player.toggleSmart()
        }
        val side = playSize * 0.5f
        IconButton({ app.player.previous() }) { Icon(Icons.Previous, "Previous song", Modifier.size(side), tint = look.text) }
        PlayButton(app, state, playSize)
        IconButton({ app.player.next() }) { Icon(Icons.Next, "Next song", Modifier.size(side), tint = look.text) }
        val next = Repeat.entries[(state.repeat.ordinal + 1) % Repeat.entries.size]
        val name = when (state.repeat) {
            Repeat.OFF -> "Repeat is off"
            Repeat.ALL -> "Repeats the queue"
            Repeat.ONE -> "Repeats this song"
        }
        ToggleIcon(Icons.Repeat, name, state.repeat != Repeat.OFF, if (state.repeat == Repeat.ONE) "1" else null) {
            app.player.setRepeat(next)
        }
    }
}

/** On, it has a dot below it, so that it doesn't show by colour alone. */
@Composable
private fun ToggleIcon(icon: ImageVector, name: String, isOn: Boolean, mark: String? = null, onClick: () -> Unit) {
    val color = if (isOn) look.accent else look.muted
    IconButton(onClick) {
        Box(Modifier.size(40.dp), Alignment.Center) {
            Icon(icon, name, tint = color)
            if (isOn) Box(Modifier.align(Alignment.BottomCenter).size(4.dp).clip(CircleShape).background(color))
            if (mark != null) {
                // Inside the arrows, so it has to fit there whatever the size of the phone's text is.
                val size = with(LocalDensity.current) { 9.dp.toSp() }
                Text(mark, style = MaterialTheme.typography.titleMedium.copy(fontSize = size, lineHeight = size), color = color)
            }
        }
    }
}

@Composable
private fun Names(app: App, state: PlayerState, modifier: Modifier = Modifier) {
    val playing = state.track ?: return
    val library by app.library.view.collectAsState()
    // Its details may have been filled in since it was put into the queue.
    val track = remember(library, playing) { library.tracks.find { it.id == playing.id } ?: playing }
    Column(modifier.fillMaxWidth(), horizontalAlignment = Alignment.CenterHorizontally) {
        Text(
            track.title, maxLines = 2, overflow = TextOverflow.Ellipsis, textAlign = TextAlign.Center,
            style = MaterialTheme.typography.headlineMedium, color = look.text,
        )
        Text(
            state.problem ?: listOfNotNull(track.by().ifEmpty { null }, track.year).joinToString(" · "), Modifier.padding(top = 4.dp), maxLines = 1, overflow = TextOverflow.Ellipsis,
            style = MaterialTheme.typography.bodyMedium, color = look.muted,
        )
    }
}

@Composable
fun Queue(app: App, state: PlayerState, modifier: Modifier = Modifier) {
    LazyColumn(modifier.fillMaxWidth()) {
        item {
            Column(Modifier.padding(16.dp)) {
                Text("Up next", style = MaterialTheme.typography.titleLarge, color = look.text)
                Text(from(state), maxLines = 1, overflow = TextOverflow.Ellipsis, style = MaterialTheme.typography.bodySmall, color = look.muted)
            }
        }
        val coming = state.queue.drop(state.index + 1)
        if (coming.isEmpty()) {
            item {
                Text(
                    "Nothing after this song.", Modifier.padding(horizontal = 16.dp),
                    style = MaterialTheme.typography.bodySmall, color = look.muted,
                )
            }
        }
        itemsIndexed(coming) { i, track ->
            val index = state.index + 1 + i
            Row(
                Modifier.fillMaxWidth().clickable { app.player.jumpTo(index) }.padding(start = 16.dp, end = 4.dp).height(64.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Picture(pictureOf(track), track.id, Modifier.size(48.dp), Corners.row)
                TitleAndArtist(track, track.artists.joinToString(", "), Modifier.weight(1f))
                IconButton({ app.player.removeAt(index) }) {
                    Icon(Icons.Close, "Take ${track.title} out of the queue", Modifier.size(18.dp), tint = look.muted)
                }
            }
        }
    }
}

private fun from(state: PlayerState) =
    if (state.isSmart) "Smart shuffle in ${state.place.name}" else "From ${state.place.name}"

/** The full player. Unfolded, the queue stands beside it; folded, it comes up from below. */
@Composable
fun NowPlaying(app: App, isWide: Boolean, safe: PaddingValues, onClose: () -> Unit) {
    val state by app.player.state.collectAsState()
    val track = state.track ?: return
    var showsQueue by remember { mutableStateOf(false) }
    val fold = LocalPlatform.current.fold()
    var showsLyrics by rememberSaveable { mutableStateOf(false) }
    val tint = rememberTint(pictureOf(track), track.id)
    Box(Modifier.fillMaxSize().background(Brush.verticalGradient(listOf(tint, look.background))).blockTouches()) {
        Row(Modifier.fillMaxSize().padding(safe)) {
            Column(Modifier.weight(1.4f).fillMaxHeight()) {
                val cover = @Composable { modifier: Modifier ->
                    Column(modifier) {
                        PlayerTop(state, onClose, showsLyrics, { showsLyrics = !showsLyrics }, if (isWide) null else ({ showsQueue = true }))
                        Box(Modifier.weight(1f).fillMaxWidth().padding(horizontal = 28.dp, vertical = 12.dp), Alignment.Center) {
                            if (showsLyrics) LyricsPane(app, state, track)
                            else Picture(pictureOf(track), track.id, Modifier.aspectRatio(1f), Corners.large)
                        }
                    }
                }
                val rest = @Composable { modifier: Modifier ->
                    Column(modifier.padding(horizontal = 28.dp), Arrangement.SpaceEvenly, Alignment.CenterHorizontally) {
                        ComingLine(app, state, Modifier)
                        Names(app, state)
                        Row(Modifier.padding(top = 4.dp), verticalAlignment = Alignment.CenterVertically) {
                            SaveButton(app, track, Modifier.padding(end = 8.dp))
                            Votes(app, state)
                        }
                        Timeline(app, state, 48.dp)
                        Controls(app, state, Modifier.widthIn(max = 420.dp).padding(bottom = 20.dp), 68.dp)
                    }
                }
                if (fold != null) {
                    // On a table: nothing to press on the fold itself.
                    cover(Modifier.height(fold.above - safe.calculateTopPadding()))
                    rest(Modifier.weight(1f).padding(top = 12.dp))
                } else {
                    // The cover takes what is left, so that the buttons are always on the screen.
                    cover(Modifier.weight(1f).onSwipe(up = false, onClose))
                    rest(Modifier)
                }
            }
            if (isWide) Queue(app, state, Modifier.weight(1f))
        }
        if (!isWide) QueueSheet(app, state, showsQueue, safe) { showsQueue = false }
    }
}

@Composable
private fun PlayerTop(
    state: PlayerState, onClose: () -> Unit, showsLyrics: Boolean, onLyrics: () -> Unit, onQueue: (() -> Unit)?,
) {
    Row(Modifier.fillMaxWidth().padding(4.dp), Arrangement.SpaceBetween, Alignment.CenterVertically) {
        IconButton(onClose) { Icon(Icons.Down, "Close the player", tint = look.text) }
        if (onQueue != null) Box(Modifier.size(48.dp)) // as much as on the other side, so the text is in the middle
        Text(
            from(state), Modifier.weight(1f), maxLines = 1, overflow = TextOverflow.Ellipsis, textAlign = TextAlign.Center,
            style = MaterialTheme.typography.bodySmall, color = look.muted,
        )
        ToggleIcon(Icons.Lyrics, if (showsLyrics) "Show the cover" else "Show the lyrics", showsLyrics, onClick = onLyrics)
        if (onQueue != null) IconButton(onQueue) { Icon(Icons.Queue, "Up next", tint = look.text) }
    }
}

@Composable
private fun QueueSheet(app: App, state: PlayerState, isOpen: Boolean, safe: PaddingValues, onClose: () -> Unit) {
    LocalPlatform.current.OnBack(isOpen, onClose)
    AnimatedVisibility(isOpen, enter = fadeIn(), exit = fadeOut()) {
        Box(
            Modifier.fillMaxSize().background(Color.Black.copy(alpha = 0.5f))
                .clickable(remember { MutableInteractionSource() }, null, onClickLabel = "Close the queue", onClick = onClose),
        )
    }
    AnimatedVisibility(isOpen, enter = slideInVertically { it }, exit = slideOutVertically { it }) {
        Column(
            Modifier.fillMaxSize().padding(top = safe.calculateTopPadding() + 96.dp)
                .clip(RoundedCornerShape(topStart = 14.dp, topEnd = 14.dp)).background(look.panel).blockTouches(),
        ) {
            Box(Modifier.fillMaxWidth().onSwipe(up = false, onClose).height(28.dp), Alignment.Center) {
                Box(Modifier.width(36.dp).height(4.dp).clip(CircleShape).background(look.line))
            }
            Queue(app, state, Modifier.padding(bottom = safe.calculateBottomPadding()))
        }
    }
}

/** So that nothing behind it can be pressed through it. */
private fun Modifier.blockTouches() = pointerInput(Unit) { detectTapGestures { } }
