package tunelink

import java.io.IOException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.filterNotNull
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import tunelink.core.AudioFolder
import tunelink.core.SmartShuffle
import tunelink.core.Store
import tunelink.core.Track
import tunelink.devices.Devices
import tunelink.devices.Dialer
import tunelink.link.LinkConnector
import tunelink.media.AccountInfo
import tunelink.media.Downloads
import tunelink.media.Extras
import tunelink.media.YouTube
import tunelink.play.Dealer
import tunelink.play.Place
import tunelink.play.Player
import tunelink.play.Songs
import tunelink.update.Updates

/** All parts of the app, once per process. [scope] lives as long as the process does. */
class App(
    val scope: CoroutineScope,
    val store: Store,
    val audio: AudioFolder,
    connector: LinkConnector,
    dialer: Dialer,
    val settings: Settings,
    val youtube: YouTube,
    /** In sight, or playing. */
    isActive: StateFlow<Boolean>,
    /** Null in builds that aren't released. */
    val updates: Updates? = null,
    makePlayer: (App) -> Player,
) {
    val library = Library(store, audio) { devices.libraryEdited() }
    val extras: Extras = Extras(scope, store, audio.covers, youtube, settings, isActive) { details ->
        if (details) library.reload()
        devices.extrasFound()
    }
    val downloads = Downloads(
        scope, youtube, audio, extras, onTurn = { track -> library.edit { addTrack(track) } },
    ) {
        scope.launch {
            library.reload()
            extras.refresh()
            devices.extrasFound()
        }
    }
    val devices: Devices =
        Devices(scope, store, connector, dialer, settings, { library.reload() }, extras::refresh, isActive)
    val songs = Songs(audio, downloads, devices::remoteSong)
    val dealer = Dealer(SmartShuffle(store), ::playable)
    val player: Player = makePlayer(this)

    private val accountNow = MutableStateFlow<AccountInfo?>(null)

    /** Null until the first look at it. */
    val account: StateFlow<AccountInfo?> = accountNow.asStateFlow()

    private val noteNow = MutableStateFlow<Note?>(null)

    /** A short message for the bottom of the screen. */
    val note: StateFlow<Note?> = noteNow.asStateFlow()

    private val recentNow = MutableStateFlow(settings.recent.state.value.lines().filter { it.isNotEmpty() })

    /** Ids of the songs played last, newest first. */
    val recent: StateFlow<List<String>> = recentNow.asStateFlow()

    private val searchesNow = MutableStateFlow(settings.searches.state.value.lines().filter { it.isNotEmpty() })

    /** The last searches, newest first. */
    val searches: StateFlow<List<String>> = searchesNow.asStateFlow()

    fun searched(words: String) {
        searchesNow.update { (listOf(words) + (it - words)).take(MAX_SEARCHES) }
        settings.searches.set(searchesNow.value.joinToString("\n"))
    }

    fun forgetSearches() {
        searchesNow.value = emptyList()
        settings.searches.set("")
    }

    fun start() {
        scope.launch {
            player.state.map { it.track?.id }.distinctUntilChanged().filterNotNull().collect { id ->
                recentNow.update { (listOf(id) + (it - id)).take(MAX_RECENT) }
                settings.recent.set(recentNow.value.joinToString("\n"))
            }
        }
        scope.launch { player.state.map { it.track }.distinctUntilChanged().filterNotNull().collect(extras::ask) }
        scope.launch { library.view.collect { extras.lookAgain() } }
        scope.launch {
            downloads.cleanUp()
            library.reload()
            extras.start()
            devices.start()
            updates?.start()
        }
    }

    fun say(text: String, undo: (() -> Unit)? = null) {
        noteNow.value = Note(text, undo)
    }

    fun noteShown(note: Note) {
        noteNow.compareAndSet(note, null)
    }

    // --- what the person does ------------------------------------------------------------------

    /** Songs from a search can be played without keeping them in the library. */
    fun keep(track: Track) = act { library.edit { addTrack(track) } }

    fun vote(track: Track, like: Boolean) = act {
        library.edit {
            if (like) addTrack(track) // liking a song from a search keeps it
            if (like) like(track.id) else dislike(track.id)
        }
        player.scoresChanged()
    }

    fun remove(track: Track) = act {
        val items = library.edit { removeTrack(track.id) } ?: return@act
        say("Removed “${track.title}”") { act { library.edit { restoreTrack(track.id, items) } } }
    }

    fun addToPlaylist(playlistId: String, name: String, tracks: List<Track>) = act {
        val added = library.edit { tracks.map { addToPlaylist(playlistId, it) } } ?: return@act
        say("Added to $name") { act { library.edit { added.forEach(::removeItem) } } }
    }

    fun createPlaylist(name: String, tracks: List<Track> = emptyList()) = act {
        library.edit {
            val id = createPlaylist(name)
            tracks.forEach { addToPlaylist(id, it) }
        }
        say("Created “${name.trim()}”")
    }

    fun renamePlaylist(id: String, name: String) = act { library.edit { renamePlaylist(id, name) } }

    fun deletePlaylist(id: String, name: String) = act {
        library.edit { deletePlaylist(id) } ?: return@act
        say("Deleted “$name”") { act { library.edit { restorePlaylist(id) } } }
    }

    fun removeItem(itemId: String, title: String) = act {
        library.edit { removeItem(itemId) } ?: return@act
        say("Removed “$title”") { act { library.edit { restoreItem(itemId) } } }
    }

    fun moveItem(itemId: String, newIndex: Int) = act { library.edit { moveItem(itemId, newIndex) } }

    /** Downloads to keep, so the song joins the library too. More than a few go one after the other. */
    fun download(tracks: List<Track>) = act {
        if (tracks.size > FEW_DOWNLOADS) return@act queue(tracks)
        library.edit { tracks.forEach(::addTrack) }
        tracks.filter { it.videoId != null && it.id !in library.view.value.here }.forEach(downloads::start)
    }

    /** Downloads them one after the other. Each joins the library when its turn comes. */
    fun downloadInTurn(tracks: List<Track>) = act { queue(tracks) }

    private fun queue(tracks: List<Track>) {
        val n = downloads.startAll(tracks)
        if (n > 0) say("Downloading ${if (n == 1) "1 song" else "$n songs, one after the other"}")
    }

    /** Finds out whether anyone is signed in. Doesn't ask YouTube. */
    fun lookAtAccount() = act { accountNow.value = youtube.account() }

    suspend fun signIn(cookies: String) {
        accountNow.value = youtube.signIn(cookies)
    }

    suspend fun signOut() {
        accountNow.value = youtube.signOut()
    }

    /** Can be played now without a download: smart shuffle draws from these. */
    private fun playable(place: Place): List<Track> {
        val view = library.view.value
        // Hardly anything on a page from the web is here yet, so those songs may be downloaded in turn.
        place.tracks?.let { return if (settings.downloadInTurn.state.value) it else it.filter { t -> isReady(t.id) } }
        return view.songs(place.playlistId).filter { isReady(it.id) }
    }

    private fun act(work: suspend () -> Unit) {
        scope.launch {
            try {
                work()
            } catch (e: IOException) {
                say(e.message ?: "That didn't work.")
            } catch (e: IllegalArgumentException) {
                say(e.message ?: "That didn't work.")
            }
        }
    }

    /** Whether the song can play without a download. */
    fun isReady(trackId: String) = trackId in library.view.value.here || devices.remoteSong(trackId) != null

    /** The size of all audio on this phone, and of what was played but is not in the library. */
    fun storage(): Storage {
        val kept = library.view.value.trackIds
        val files = store.files().mapNotNull { f -> audio.find(f.trackId)?.let { f.trackId to it.length() } }
        return Storage(files.size, files.sumOf { it.second }, files.filter { it.first !in kept }.sumOf { it.second })
    }

    /** Deletes the audio of songs that aren't in the library. Only when the person asks. */
    fun clearLoose() = act {
        val kept = library.view.value.trackIds
        val playing = player.state.value.queue.mapTo(HashSet()) { it.id }
        withContext(Dispatchers.IO) {
            store.files().filter { it.trackId !in kept && it.trackId !in playing }
                .forEach { audio.find(it.trackId)?.delete() }
        }
        library.reload()
        say("Deleted the songs that aren't in your library")
    }

    private companion object {
        const val FEW_DOWNLOADS = 3
        const val MAX_SEARCHES = 8
        const val MAX_RECENT = 30
    }
}

class Storage(val songs: Int, val bytes: Long, val looseBytes: Long)

class Note(val text: String, val undo: (() -> Unit)?)
