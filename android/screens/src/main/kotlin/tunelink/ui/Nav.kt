package tunelink.ui

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import tunelink.media.Card
import tunelink.media.Source

sealed interface Route {
    data object Home : Route
    data object Search : Route
    data object Library : Route
    data object Devices : Route
    data object Settings : Route
    data object SignIn : Route
    data object Scan : Route
    data object Licences : Route
    data class PlaylistPage(val id: String) : Route
    data class CardPage(val card: Card, val own: Boolean) : Route

    /** All songs of an artist or an album, to choose from before downloading. */
    data class SongListPage(val card: Card) : Route
    data class AccountPage(val source: Source) : Route
}

/** Where the person is. Keeps the pages before, so that Back leads there. */
class Nav {
    private val pages = mutableStateListOf<Route>(Route.Home)
    var isPlayerOpen by mutableStateOf(false)

    /** Kept while the app runs, also when a page is opened from there. Set it before opening Route.Settings to lead to one. */
    var settingsTab by mutableStateOf(SettingsTab.PLAYBACK)

    /** Kept while the person looks at a result and comes back. */
    val search = SearchState()

    /** What pages from the web showed last, so that coming back to one doesn't load it again. */
    internal val loaded = object : LinkedHashMap<Route, WebState<*>>(16, 0.75f, true) {
        override fun removeEldestEntry(eldest: Map.Entry<Route, WebState<*>>) = size > 20
    }

    /** The same for lists of songs to download. */
    internal val songLists = object : LinkedHashMap<Card, SongListState>(16, 0.75f, true) {
        override fun removeEldestEntry(eldest: Map.Entry<Card, SongListState>) = size > 5
    }

    val page: Route get() = pages.last()
    val canGoBack: Boolean get() = isPlayerOpen || pages.size > 1

    /** The entry of the menu that this page was opened from. */
    fun main(entries: Collection<Route>): Route = pages.lastOrNull { it in entries } ?: Route.Home

    fun open(route: Route) {
        isPlayerOpen = false
        if (route in MAIN) pages.clear()
        if (route != Route.Home && pages.isEmpty()) pages += Route.Home // Back always ends at home
        if (route != pages.lastOrNull()) pages += route
    }

    fun back() {
        if (isPlayerOpen) isPlayerOpen = false else if (pages.size > 1) pages.removeAt(pages.lastIndex)
    }

    private companion object {
        val MAIN = setOf(Route.Home, Route.Search, Route.Library, Route.Devices)
    }
}
