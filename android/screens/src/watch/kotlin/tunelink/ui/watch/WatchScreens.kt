package tunelink.ui.watch

import androidx.compose.animation.Crossfade
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.animation.core.tween
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.animateScrollBy
import androidx.compose.foundation.interaction.DragInteraction
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyListState
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.pager.HorizontalPager
import androidx.compose.foundation.pager.PagerState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material3.Icon
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.produceState
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.drawWithContent
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.BlendMode
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.CompositingStrategy
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.drawscope.DrawScope
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.graphics.lerp
import androidx.compose.ui.graphics.toPixelMap
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.selected
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Density
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.IntSize
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.withContext
import tunelink.headset.EarsState
import tunelink.headset.HandoffView
import tunelink.headset.Spot
import tunelink.headset.WatchEars
import tunelink.play.Repeat
import tunelink.ui.Icons
import tunelink.ui.LOOKS
import tunelink.ui.Themed
import tunelink.ui.coverColors
import tunelink.ui.look
import tunelink.ui.tinted
import tunelink.update.Step
import tunelink.update.UpdateView
import tunelink.update.Updates
import tunelink.watch.Now
import tunelink.watch.Reach
import tunelink.watch.Remote
import tunelink.watch.RemoteView
import tunelink.watch.Song

/** The pages are drawn for this width, the larger Pixel Watch, and scaled to the others. */
private const val WIDTH = 228f
private const val MOST_FONT_SCALE = 1.15f

const val PLAYER = 0
const val LYRICS = 1
const val MORE = 2
const val PAGES = 3

/**
 * The whole watch app. [size] is the screen in pixels, [turned] counts up with every turn of the crown, and
 * [decode] opens a JPEG.
 */
@OptIn(ExperimentalFoundationApi::class)
@Composable
fun WatchRoot(
    remote: Remote, updates: Updates?, version: String, pager: PagerState, size: IntSize, turned: Int,
    headset: WatchEars? = null, /** Asks for the permission that it needs. */ onAllow: () -> Unit = {},
    /** Listens for a command. Null where the watch can't. */ onSay: (() -> Unit)? = null,
    decode: (ByteArray) -> ImageBitmap?,
) {
    val view by remote.state.collectAsState()
    // A watch is always dark. A light theme on the phone is Midnight here.
    val look = LOOKS.find { it.id == view.now?.theme && it.isDark } ?: LOOKS.first()
    val font = LocalDensity.current.fontScale.coerceAtMost(MOST_FONT_SCALE)
    CompositionLocalProvider(LocalDensity provides Density(size.width / WIDTH, font)) {
        Themed(look) {
            val song = view.now?.song
            val top = if (song == null) look.background else look.tinted(coverColors(song.id).first)
            Box(Modifier.fillMaxSize().background(Brush.verticalGradient(listOf(top, look.background)))) {
                val now = view.now
                if (now == null || view.reach == Reach.NO_PHONE || view.reach == Reach.NO_ANSWER) {
                    Notice(view.reach, updates, version)
                } else if (now.isGone) {
                    Gone(remote, now)
                } else {
                    val behind = view.cover?.let { backdrop(it, decode) }
                    Behind(behind, pager.currentPage)
                    HorizontalPager(pager, Modifier.fillMaxSize()) { page ->
                        when (page) {
                            PLAYER -> PlayerPage(remote, now, if (behind == null) look.muted else lerp(look.muted, look.text, 0.85f))
                            LYRICS -> LyricsPage(remote, view)
                            else -> MorePage(remote, now, updates, version, headset, onAllow, onSay)
                        }
                    }
                    if (pager.currentPage != MORE) Ring(remote, now)
                    Dots(pager.currentPage, Modifier.align(Alignment.BottomCenter).padding(bottom = 9.dp))
                    Volume(now, turned)
                }
                Answered(remote)
            }
        }
    }
}

@Composable
private fun Words(text: String, size: Int, weight: Int = 400, color: Color = look.text, modifier: Modifier = Modifier, lines: Int = 1) = Text(
    text, modifier, color = color, fontSize = size.sp, lineHeight = (size * 1.25f).sp, fontWeight = FontWeight(weight),
    textAlign = TextAlign.Center, maxLines = lines, overflow = TextOverflow.Ellipsis,
)

@Composable
private fun Press(
    icon: ImageVector, name: String, onPress: () -> Unit, size: Dp = 48.dp, picture: Dp = 24.dp,
    back: Color = Color.Transparent, front: Color = look.text,
) = Box(
    Modifier.size(size).clip(CircleShape).background(back).clickable(onClickLabel = name, onClick = onPress)
        .semantics { contentDescription = name },
    Alignment.Center,
) { Icon(icon, null, Modifier.size(picture), front) }

@Composable
private fun PlayerPage(remote: Remote, now: Now, second: Color) = Box(Modifier.fillMaxSize()) {
    val song = now.song
    Column(
        Modifier.align(Alignment.TopCenter).padding(top = 29.dp).width(156.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
    ) {
        if (now.isEpisode && song != null) {
            Words(song.artist, 14, 600)
            Words("Podcast", 13, color = second)
        } else {
            Words(song?.title ?: "Nothing is playing", 16, 600)
            Words(if (song == null) "Play starts smart shuffle" else song.artist, 13, color = second)
        }
    }
    val player = now.player
    if (player != null && !player.isPhone) {
        Words(player.name, 11, 600, look.accent, Modifier.align(Alignment.TopCenter).padding(top = 14.dp).width(96.dp))
    }
    Row(Modifier.align(Alignment.TopCenter).padding(top = 75.dp), Arrangement.spacedBy(13.dp), Alignment.CenterVertically) {
        if (now.isEpisode) Press(Icons.Earlier, "10 seconds back", remote::previous, picture = 26.dp)
        else Press(Icons.Previous, "Previous", remote::previous, picture = 26.dp)
        Press(
            if (now.isPlaying) Icons.Pause else Icons.Play, if (now.isPlaying) "Pause" else "Play", remote::toggle, 62.dp, 30.dp,
            if (now.isWaiting) look.raised else look.accent, if (now.isWaiting) look.text else look.onAccent,
        )
        if (now.isEpisode) Press(Icons.Later, "30 seconds on", remote::next, picture = 26.dp)
        else Press(Icons.Next, "Next", remote::next, picture = 26.dp)
    }
    if (song == null) return@Box
    val below = Modifier.align(Alignment.TopCenter).padding(top = 142.dp)
    if (now.isEpisode) Words(song.title, 14, modifier = below.width(156.dp), lines = 3) // long, and it has no score
    else Votes(remote, song, second, below)
}

@Composable
private fun Votes(remote: Remote, song: Song, second: Color, modifier: Modifier) =
    Row(modifier.width(156.dp), Arrangement.SpaceBetween, Alignment.CenterVertically) {
        if (song.isUnsaved) {
            Row(
                Modifier.size(88.dp, 48.dp).clip(CircleShape).background(look.accent)
                    .clickable(onClickLabel = "Save", onClick = remote::save),
                Arrangement.spacedBy(6.dp, Alignment.CenterHorizontally), Alignment.CenterVertically,
            ) {
                Icon(Icons.Download, null, Modifier.size(20.dp), look.onAccent)
                Words("Save", 14, 600, look.onAccent)
            }
        } else {
            Press(Icons.Dislike, "Dislike", remote::dislike, picture = 22.dp, back = look.raised)
            Words(
                signed(song.score), 18, 700,
                if (song.score > 0) look.accent else if (song.score == 0) second else look.text,
            )
        }
        Press(Icons.Like, "Like", remote::like, picture = 22.dp, back = look.raised)
    }

private fun signed(score: Int) = if (score > 0) "+$score" else if (score < 0) "−${-score}" else "0"

@Composable
private fun LyricsPage(remote: Remote, view: RemoteView) {
    val song = view.now?.song
    val lyrics = view.words?.lyrics
    if (song == null || lyrics == null) {
        Box(Modifier.fillMaxSize(), Alignment.Center) {
            Words(
                if (view.now?.isEpisode == true) "Episodes have no lyrics."
                else if (song?.words != null) "Getting the lyrics" else "No lyrics for this song.", 14, color = look.muted,
                modifier = Modifier.width(150.dp), lines = 3,
            )
        }
        return
    }
    val lines = remember(lyrics) { lyrics.lines() }
    val list = remember(lyrics) { LazyListState() }
    var sung by remember(lyrics) { mutableStateOf(-1) }
    LaunchedEffect(lyrics, view.now) {
        while (lyrics.timed) {
            val at = remote.positionMs()
            sung = lines.indexOfLast { (it.startMs ?: 0) <= at }
            if (view.now?.isPlaying != true) break
            delay(150)
        }
    }
    Follow(list, sung)
    LazyColumn(Modifier.fillMaxSize().softEdges(), list, PaddingValues(horizontal = 26.dp, vertical = 96.dp), horizontalAlignment = Alignment.CenterHorizontally) {
        itemsIndexed(lines) { i, line ->
            val start = line.startMs
            val isSung = i == sung
            Words(
                line.words.ifEmpty { if (start == null) "" else "♪" }, if (isSung) 17 else 15, if (isSung) 700 else 400,
                if (isSung || start == null) look.text else look.muted,
                Modifier.fillMaxWidth()
                    .then(if (start == null) Modifier else Modifier.clickable(onClickLabel = "Play from here") { remote.seekTo(start) })
                    .semantics { selected = isSung }.padding(vertical = if (start == null) 2.dp else 7.dp),
                lines = 6,
            )
        }
        if (lyrics.source.isNotEmpty()) item { Words("Lyrics from ${lyrics.source}", 12, color = look.muted, modifier = Modifier.padding(top = 14.dp), lines = 3) }
    }
}

/** Keeps the line that is sung in the middle, except for a while after scrolling by hand. */
@Composable
private fun Follow(list: LazyListState, sung: Int) {
    var touched by remember(list) { mutableStateOf(0L) }
    LaunchedEffect(list) {
        list.interactionSource.interactions.collect { if (it is DragInteraction) touched = System.nanoTime() }
    }
    LaunchedEffect(list, sung) {
        if (sung < 0 || touched != 0L && System.nanoTime() - touched < 5_000_000_000L) return@LaunchedEffect
        val room = list.layoutInfo
        val middle = (room.viewportStartOffset + room.viewportEndOffset) / 2
        val line = room.visibleItemsInfo.find { it.index == sung }
        if (line != null) list.animateScrollBy((line.offset + line.size / 2 - middle).toFloat())
        else list.scrollToItem(sung)
    }
}

@Composable
private fun MorePage(
    remote: Remote, now: Now, updates: Updates?, version: String, headset: WatchEars?, onAllow: () -> Unit,
    onSay: (() -> Unit)?,
) = LazyColumn(
    Modifier.fillMaxSize().softEdges(), contentPadding = PaddingValues(horizontal = 22.dp, vertical = 37.dp),
    verticalArrangement = Arrangement.spacedBy(5.dp), horizontalAlignment = Alignment.CenterHorizontally,
) {
    if (onSay != null) item { Line(Icons.Mic, "Say it", "“Next”, “play” and a name", false, onSay) }
    now.player?.let { player ->
        val other = now.others.firstOrNull()
        item {
            Line(
                Icons.Devices, "On ${player.name}", if (other == null) "The only device now" else "Change to ${other.name}", !player.isPhone,
                other?.let { { remote.control(it) } },
            )
        }
        items(now.others.drop(1)) { Line(Icons.Devices, it.name, "Change to it", false, { remote.control(it) }) }
    }
    if (headset != null) item { HeadsetLines(headset, onAllow) }
    if (!now.isEpisode) item { Line(Icons.Shuffle, "Smart shuffle", if (now.isSmart) "On" else "Off", now.isSmart, remote::toggleSmart) }
    if (!now.isEpisode) item {
        val how = when (now.repeat) { Repeat.OFF -> "Off"; Repeat.ALL -> "The queue"; Repeat.ONE -> "This song" }
        Line(Icons.Repeat, "Repeat", how, now.repeat != Repeat.OFF, remote::nextRepeat)
    }
    if (!now.isEpisode) item { Line(Icons.Queue, "Up next", now.next ?: "Nothing", false, if (now.next == null) null else remote::next) }
    item { UpdateLine(updates, version) }
}

/** What the phone did with what was said, over everything for a few seconds. */
@Composable
private fun Answered(remote: Remote) {
    val answer = remote.answered.collectAsState().value ?: return
    LaunchedEffect(answer) {
        delay(4_000)
        remote.forgetAnswer()
    }
    Box(Modifier.fillMaxSize().background(look.background.copy(alpha = 0.95f)).clickable(onClick = remote::forgetAnswer), Alignment.Center) {
        Words(answer.text, 16, 600, modifier = Modifier.width(170.dp), lines = 6)
    }
}

/** Where the headset is, and the devices that it can go to. Nothing while the phone has this switched off. */
@Composable
private fun HeadsetLines(headset: WatchEars, onAllow: () -> Unit) {
    val view = headset.view.collectAsState().value ?: return
    val state by headset.state.collectAsState()
    Column(verticalArrangement = Arrangement.spacedBy(5.dp)) {
        if (state.trouble == EarsState.Trouble.NOT_ALLOWED) Line(Icons.Headset, "Headset", "Press to let it come to this watch", false, onAllow, 2)
        if (view.headset == null) return@Column Line(Icons.Headset, "Headset", "Pair one with the phone first", false, null, 2)
        val moving = view.moving
        val at = view.spots.find { it.isOn }
        fun name(s: Spot) = if (s.id == view.you) "this watch" else if (s.id == HandoffView.PHONE) "the phone" else s.name
        val about = when {
            moving != null -> "Going to ${view.spots.find { it.id == moving }?.let(::name) ?: "another device"}"
            view.problem != null -> view.problem
            at != null -> "On ${name(at)}"
            else -> "Not connected"
        }
        Line(Icons.Headset, view.name, about.orEmpty(), at != null, null, if (view.problem != null) 6 else 1)
        if (moving == null) for (s in view.spots) {
            if (!s.isOn && s.isPaired) Line(Icons.Devices, "To ${name(s)}", "Hand it over", false, { headset.move(s.id) })
        }
    }
}

@Composable
private fun Line(icon: ImageVector, name: String, about: String, isOn: Boolean, onPress: (() -> Unit)?, lines: Int = 1) = Row(
    Modifier.fillMaxWidth().clip(CircleShape).background(look.surface)
        .then(if (onPress == null) Modifier else Modifier.clickable(onClick = onPress))
        .padding(horizontal = 9.dp, vertical = 7.dp),
    Arrangement.spacedBy(9.dp), Alignment.CenterVertically,
) {
    Box(Modifier.size(34.dp).clip(CircleShape).background(if (isOn) look.accent else look.raised), Alignment.Center) {
        Icon(icon, null, Modifier.size(20.dp), if (isOn) look.onAccent else look.text)
    }
    Column {
        Text(name, color = look.text, fontSize = 14.sp, lineHeight = 17.sp, fontWeight = FontWeight(600), maxLines = 1, overflow = TextOverflow.Ellipsis)
        Text(about, color = look.muted, fontSize = 12.sp, lineHeight = 15.sp, maxLines = lines, overflow = TextOverflow.Ellipsis)
    }
}

@Composable
private fun UpdateLine(updates: Updates?, version: String) {
    if (updates == null) return Line(Icons.Refresh, "TuneLink", "Version $version", false, null)
    val view by updates.view.collectAsState()
    val found = view.found
    val name = if (found == null) "TuneLink $version" else "Update to ${found.version}"
    Line(Icons.Refresh, name, progress(view), found != null, if (view.step != Step.NONE) null else if (found == null) updates::checkNow else updates::install, 6)
}

private fun progress(view: UpdateView): String = when (view.step) {
    Step.CHECKING -> "Asking GitHub"
    Step.DOWNLOADING -> "${view.bytes * 100 / (view.found?.bytes ?: 1).coerceAtLeast(1)}% downloaded"
    Step.INSTALLING -> "Installing"
    Step.NONE -> view.problem ?: if (view.found != null) "Press to install" else if (view.isNewest) "This is the newest" else "Look for an update"
}

@Composable
private fun Notice(reach: Reach, updates: Updates?, version: String) = LazyColumn(
    Modifier.fillMaxSize(), contentPadding = PaddingValues(horizontal = 26.dp, vertical = 50.dp),
    verticalArrangement = Arrangement.spacedBy(8.dp), horizontalAlignment = Alignment.CenterHorizontally,
) {
    item { Icon(Icons.Devices, null, Modifier.size(30.dp), look.accent) }
    item {
        Words(
            when (reach) {
                Reach.NO_PHONE -> "Your phone isn't connected"
                Reach.NO_ANSWER -> "TuneLink on the phone doesn't answer"
                else -> "Looking for your phone"
            },
            16, 600, lines = 3,
        )
    }
    val help = when (reach) {
        Reach.NO_PHONE -> "Switch Bluetooth on there and keep it close."
        Reach.NO_ANSWER -> "The phone is connected. Open TuneLink there, then Devices: it says what it hears from this watch."
        else -> null
    }
    if (help != null) item { Words(help, 13, color = look.muted, lines = 6) }
    if (reach != Reach.LOOKING) item { UpdateLine(updates, version) }
}

/** The PC that the watch was about is off, out of reach, or doesn't answer. */
@Composable
private fun Gone(remote: Remote, now: Now) = LazyColumn(
    Modifier.fillMaxSize(), contentPadding = PaddingValues(horizontal = 26.dp, vertical = 40.dp),
    verticalArrangement = Arrangement.spacedBy(8.dp), horizontalAlignment = Alignment.CenterHorizontally,
) {
    item { Icon(Icons.Devices, null, Modifier.size(30.dp), look.accent) }
    item { Words("${now.player?.name} can't be reached", 16, 600, lines = 3) }
    item { Words("Your phone keeps trying.", 13, color = look.muted, lines = 3) }
    items(now.others) { other ->
        Line(Icons.Devices, other.name, "Change to it", false, { remote.control(other) })
    }
}

/** Long pages go under the edge softly, so that the ring and the dots stay readable. */
private fun Modifier.softEdges() = graphicsLayer(compositingStrategy = CompositingStrategy.Offscreen).drawWithContent {
    drawContent()
    drawRect(
        Brush.verticalGradient(
            0f to Color.Transparent, 34.dp.toPx() / size.height to Color.Black,
            1 - 44.dp.toPx() / size.height to Color.Black, 1 - 18.dp.toPx() / size.height to Color.Transparent,
        ),
        blendMode = BlendMode.DstIn,
    )
}

/** A cover, and how light its lightest part is, from 0 to 1. */
private class Backdrop(val picture: ImageBitmap, val lightest: Float)

@Composable
private fun backdrop(jpeg: ByteArray, decode: (ByteArray) -> ImageBitmap?): Backdrop? = key(jpeg) {
    produceState<Backdrop?>(null) {
        value = withContext(Dispatchers.Default) { decode(jpeg)?.let { Backdrop(it, lightest(it)) } }
    }.value
}

/** Of the averages of 12 by 12 fields: a few light dots don't make text unreadable. */
private fun lightest(picture: ImageBitmap): Float {
    val pixels = picture.toPixelMap()
    val (sums, counts) = FloatArray(144) to IntArray(144)
    for (y in 0 until pixels.height step 3) for (x in 0 until pixels.width step 3) {
        val field = y * 12 / pixels.height * 12 + x * 12 / pixels.width
        sums[field] += lightness(pixels[x, y])
        counts[field]++
    }
    return sums.indices.maxOf { if (counts[it] == 0) 0f else sums[it] / counts[it] }
}

private fun lightness(color: Color) = 0.21f * color.red + 0.72f * color.green + 0.07f * color.blue

/** Black over a cover, so much that nothing under the text is lighter than [most]. */
private fun veil(lightest: Float, most: Float) = Color.Black.copy(alpha = (1 - most / lightest.coerceAtLeast(0.01f)).coerceIn(0.2f, 1f))

/** The song's cover, darker where the score is and on the pages with more to read. */
@Composable
private fun Behind(cover: Backdrop?, page: Int) {
    val most by animateFloatAsState(if (page == PLAYER) 0.38f else 0.17f)
    val low by animateFloatAsState(if (page == PLAYER) 0.22f else 0.17f)
    Crossfade(cover, animationSpec = tween(400)) {
        if (it == null) return@Crossfade
        Image(it.picture, null, Modifier.fillMaxSize(), contentScale = ContentScale.Crop)
        Canvas(Modifier.fillMaxSize()) {
            drawRect(Brush.verticalGradient(0.45f to veil(it.lightest, most), 0.65f to veil(it.lightest, low)))
        }
    }
}

@Composable
private fun Dots(page: Int, modifier: Modifier) = Row(
    modifier.semantics { contentDescription = "Page ${page + 1} of $PAGES" }, Arrangement.spacedBy(5.dp),
) { repeat(PAGES) { Box(Modifier.size(5.dp).background(if (it == page) look.text else look.muted.copy(alpha = 0.5f), CircleShape)) } }

/** An arc along the edge. The angles start at the top and go clockwise. */
private fun DrawScope.edge(from: Float, to: Float, color: Color, width: Dp, inset: Dp) = drawArc(
    color, from - 90, to - from, false, Offset(inset.toPx(), inset.toPx()),
    Size(size.width - 2 * inset.toPx(), size.height - 2 * inset.toPx()), style = Stroke(width.toPx(), cap = StrokeCap.Round),
)

/** Where the song is, around the edge. */
@Composable
private fun Ring(remote: Remote, now: Now) {
    if (now.song == null || now.durationMs <= 0) return
    var at by remember { mutableStateOf(0L) }
    LaunchedEffect(now) {
        while (true) {
            at = remote.positionMs()
            if (!now.isPlaying) break
            delay(1000)
        }
    }
    val (line, accent) = look.line to look.accent
    Canvas(Modifier.fillMaxSize()) {
        edge(-140f, 140f, line, 4.dp, 4.dp)
        edge(-140f, -140 + 280 * (at.toFloat() / now.durationMs).coerceIn(0f, 1f), accent, 4.dp, 4.dp)
    }
}

/** Over everything for a moment, while the crown turns. */
@Composable
private fun Volume(now: Now, turned: Int) {
    var isShown by remember { mutableStateOf(false) }
    LaunchedEffect(turned) {
        if (turned == 0) return@LaunchedEffect
        isShown = true
        delay(1_200)
        isShown = false
    }
    if (!isShown) return
    val part = now.volume.toFloat() / now.loudest
    val (line, accent) = look.line to look.accent
    Box(Modifier.fillMaxSize().background(look.background.copy(alpha = 0.93f)), Alignment.Center) {
        Canvas(Modifier.fillMaxSize()) {
            edge(42f, 138f, line, 9.dp, 10.dp)
            if (part > 0) edge(138 - 96 * part, 138f, accent, 9.dp, 10.dp)
        }
        Column(horizontalAlignment = Alignment.CenterHorizontally) {
            Words("${(part * 100).toInt()}%", 34, 700)
            Words("Volume", 13, color = look.muted)
        }
    }
}
