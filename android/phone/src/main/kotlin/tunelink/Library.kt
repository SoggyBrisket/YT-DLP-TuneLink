package tunelink

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import tunelink.core.AudioFolder
import tunelink.core.Playlist
import tunelink.core.PlaylistItem
import tunelink.core.Store
import tunelink.core.Track

/** The library at one moment, ready to show. */
data class LibraryView(
    val tracks: List<Track> = emptyList(),
    val playlists: List<Playlist> = emptyList(),
    val items: Map<String, List<PlaylistItem>> = emptyMap(),
    val scores: Map<String, Int> = emptyMap(),
    /** Songs whose audio is on this phone. */
    val here: Set<String> = emptySet(),
    val isLoaded: Boolean = false,
) {
    val trackIds: Set<String> = tracks.mapTo(HashSet()) { it.id }

    /** What the app may pick from by itself when it picks from the whole library: no songs of excluded playlists. */
    val mix: List<Track> = playlists.filter { it.isExcluded }.flatMap { items[it.id].orEmpty() }
        .mapTo(HashSet()) { it.track.id }.let { excluded -> tracks.filter { it.id !in excluded } }

    /** From -100 to 100. */
    fun score(trackId: String) = scores[trackId] ?: 0

    /** The songs of a playlist, or of the whole library if null. */
    fun songs(playlistId: String?): List<Track> =
        if (playlistId == null) tracks else items[playlistId].orEmpty().map { it.track }
}

/** Keeps [view] in step with the store, off the main thread. */
class Library(
    private val store: Store,
    private val audio: AudioFolder,
    /** The person changed something here, so the PC should hear of it. */
    private val onEdited: () -> Unit,
) {
    private val now = MutableStateFlow(LibraryView())
    private val reading = Mutex()
    val view: StateFlow<LibraryView> = now.asStateFlow()

    /** After anything else changed the store: a sync, a copy or a download. */
    suspend fun reload() = reading.withLock {
        now.value = withContext(Dispatchers.IO) {
            val playlists = store.playlists()
            LibraryView(
                tracks = store.tracks(),
                playlists = playlists,
                items = playlists.associate { it.id to store.items(it.id) },
                scores = store.scores(),
                here = store.files().filter { audio.find(it.trackId) != null }.mapTo(HashSet()) { it.trackId },
                isLoaded = true,
            )
        }
    }

    /**
     * Changes the library and shows the result. If a sync has just taken away what the person touched,
     * nothing happens and the result is null.
     */
    suspend fun <T> edit(change: Store.() -> T): T? {
        val result = withContext(Dispatchers.IO) {
            try {
                store.change()
            } catch (_: NoSuchElementException) {
                null
            }
        }
        reload()
        if (result != null) onEdited()
        return result
    }
}
