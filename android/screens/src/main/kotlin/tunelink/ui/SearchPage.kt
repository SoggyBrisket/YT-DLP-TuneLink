package tunelink.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyListScope
import androidx.compose.foundation.lazy.LazyListState
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.selected
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.Job
import kotlinx.coroutines.launch
import tunelink.App
import tunelink.core.Track
import tunelink.media.MediaFailed
import tunelink.media.Shelf
import tunelink.media.Source
import tunelink.play.Place

class SearchState {
    var words by mutableStateOf("")
    var searched by mutableStateOf("")

    /** Null shows both. */
    var only by mutableStateOf<Source?>(null)
    val songs = mutableStateMapOf<Source, List<Track>>()
    var shelves by mutableStateOf<List<Shelf>>(emptyList())
    var shelfProblem by mutableStateOf<String?>(null)
    val problems = mutableStateMapOf<Source, String>()
    var isBusy by mutableStateOf(false)
    var list by mutableStateOf(LazyListState())
    private var job: Job? = null

    fun search(app: App) {
        val query = words.trim()
        if (query.isEmpty()) return
        app.searched(query)
        job?.cancel()
        searched = query
        songs.clear()
        problems.clear()
        shelves = emptyList()
        shelfProblem = null
        list = LazyListState()
        isBusy = true
        job = app.scope.launch {
            val parts = Source.entries.map { source ->
                launch {
                    try {
                        songs[source] = app.youtube.search(query, source)
                    } catch (e: MediaFailed) {
                        problems[source] = e.message.orEmpty()
                    }
                }
            } + launch {
                try {
                    shelves = app.youtube.shelves(query)
                } catch (e: MediaFailed) {
                    shelfProblem = e.message // the songs matter more, so it only shows when there are none
                }
            }
            parts.forEach { it.join() }
            isBusy = false
        }
    }
}

@Composable
fun SearchPage(app: App, nav: Nav) {
    val s = nav.search
    val facts = rememberFacts(app)
    Column {
        SearchField(s.words, { s.words = it }) { s.search(app) }
        if (s.searched.isEmpty() || s.words.isEmpty()) {
            RecentSearches(app) {
                s.words = it
                s.search(app)
            }
            return@Column
        }
        Row(Modifier.padding(horizontal = room.margin), Arrangement.spacedBy(8.dp)) {
            Chip("All", s.only == null) { s.only = null }
            for (source in Source.entries) Chip(source.label, s.only == source) { s.only = source }
        }
        LazyColumn(state = s.list) {
            if (s.only != Source.YOUTUBE) {
                results(app, facts, "Songs", s, Source.YOUTUBE_MUSIC)
                for (shelf in s.shelves) {
                    item { Heading(shelf.title) }
                    item { CardRow(shelf.cards) { nav.open(Route.CardPage(it, own = false)) } }
                }
            }
            val problem = s.shelfProblem
            if (problem != null && s.only != Source.YOUTUBE && s.problems.isEmpty() && s.songs.values.all { it.isEmpty() }) {
                item { Message("That didn't work", problem) }
            }
            if (s.only != Source.YOUTUBE_MUSIC) results(app, facts, "Videos", s, Source.YOUTUBE)
            if (s.isBusy) item { Loading() }
            item { Spacer(Modifier.height(24.dp)) }
        }
    }
}

@Composable
private fun RecentSearches(app: App, onChoose: (String) -> Unit) {
    val searches by app.searches.collectAsState()
    if (searches.isEmpty()) {
        Message("Find music", "Songs, artists, albums and playlists from YouTube Music, and videos from YouTube. Or paste the link of a public playlist.")
        return
    }
    LazyColumn {
        item {
            Text(
                "You can also paste the link of a public playlist.", Modifier.padding(horizontal = room.margin),
                style = MaterialTheme.typography.bodySmall, color = look.muted,
            )
        }
        item {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Heading("Recent searches", Modifier.weight(1f))
                TextButton({ app.forgetSearches() }, Modifier.padding(top = 12.dp, end = 8.dp)) { Text("Clear") }
            }
        }
        items(searches) { words ->
            Row(
                Modifier.fillMaxWidth().clickable { onChoose(words) }.padding(horizontal = room.margin).height(52.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Icon(Icons.Search, null, Modifier.size(20.dp), tint = look.muted)
                Text(
                    words, Modifier.padding(start = 16.dp), maxLines = 1, overflow = TextOverflow.Ellipsis,
                    style = MaterialTheme.typography.bodyMedium, color = look.text,
                )
            }
        }
    }
}

private fun LazyListScope.results(app: App, facts: SongFacts, title: String, s: SearchState, source: Source) {
    val problem = s.problems[source]
    val all = s.songs[source]
    if (problem != null) {
        item { Message("${source.label} didn't answer", problem) { SideButton("Try again", null) { s.search(app) } } }
    } else if (all != null) {
        val hasOther = s.only != Source.YOUTUBE && (s.shelves.isNotEmpty() || s.shelfProblem != null)
        if (all.isEmpty() && hasOther) return // such as the playlist whose link was pasted
        item { Heading(title) }
        if (all.isEmpty()) item { Message("Nothing found", "Try other words.") }
        val shown = if (s.only == null) all.take(6) else all
        itemsIndexed(shown) { i, track ->
            Song(app, facts, track, { app.player.play(all, i, Place(null, "“${s.searched}”", all, isSearch = true)) })
        }
        if (shown.size < all.size) {
            item { Box(Modifier.padding(horizontal = room.margin, vertical = 8.dp)) { SideButton("Show all", null) { s.only = source } } }
        }
    }
}

@Composable
fun SearchField(text: String, onChange: (String) -> Unit, hint: String = "Songs, artists, albums and videos", onSearch: () -> Unit) {
    val focus = LocalFocusManager.current
    Row(
        Modifier.fillMaxWidth().padding(room.margin, 12.dp).height(48.dp).clip(CircleShape).background(look.surface)
            .padding(start = 16.dp, end = 4.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Icon(Icons.Search, null, tint = look.muted)
        Box(Modifier.weight(1f).padding(horizontal = 12.dp)) {
            if (text.isEmpty()) {
                Text(hint, maxLines = 1, overflow = TextOverflow.Ellipsis, style = MaterialTheme.typography.bodyMedium, color = look.muted)
            }
            BasicTextField(
                text, onChange, Modifier.fillMaxWidth().semantics { contentDescription = "Search" }, singleLine = true,
                textStyle = MaterialTheme.typography.bodyMedium.copy(color = look.text),
                cursorBrush = SolidColor(look.accent),
                keyboardOptions = KeyboardOptions(imeAction = ImeAction.Search),
                keyboardActions = KeyboardActions(onSearch = {
                    focus.clearFocus()
                    onSearch()
                }),
            )
        }
        if (text.isNotEmpty()) {
            IconButton({ onChange("") }) { Icon(Icons.Close, "Clear", Modifier.size(20.dp), tint = look.muted) }
        }
    }
}

/** Looks smaller than it is: the part that can be pressed is 48 high. */
@Composable
fun Chip(text: String, isOn: Boolean, onClick: () -> Unit) {
    Box(
        Modifier.height(48.dp).semantics { selected = isOn }
            .clickable(remember { MutableInteractionSource() }, null, role = Role.Tab, onClick = onClick),
        Alignment.Center,
    ) {
        Text(
            text, Modifier.clip(CircleShape).background(if (isOn) look.accent else look.surface).padding(horizontal = 14.dp, vertical = 8.dp),
            maxLines = 1, style = MaterialTheme.typography.labelLarge, color = if (isOn) look.onAccent else look.text,
        )
    }
}
