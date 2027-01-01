package tunelink

import java.io.File
import java.io.IOException
import java.util.concurrent.ConcurrentHashMap
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.collectLatest
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.distinctUntilChangedBy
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
import tunelink.headset.HeadsetDesk
import tunelink.link.LinkConnector
import tunelink.media.AccountInfo
import tunelink.media.Downloads
import tunelink.media.Extras
import tunelink.media.Imports
import tunelink.media.PictureLog
import tunelink.media.SongFiles
import tunelink.media.Translations
import tunelink.media.YouTube
import tunelink.play.Dealer
import tunelink.play.Levels
import tunelink.play.Listening
import tunelink.play.Meanwhile
import tunelink.play.Place
import tunelink.play.PlayedSongs
import tunelink.play.Player
import tunelink.play.SleepTimer
import tunelink.play.Songs
import tunelink.update.Updates
import tunelink.watch.WatchDesk
import tunelink.watch.WatchInstall
import tunelink.wifi.HomeNetwork

/** All parts of the app, once per process. [scope] lives as long as the process does. */
class App(
    val scope: CoroutineScope,
    val store: Store,
    val audio: AudioFolder,
    connector: LinkConnector,
    dialer: Dialer,
    val settings: Settings,
    val youtube: YouTube,
    songFiles: SongFiles,
    /** Makes a cover from a music file small enough to keep. */
    shrink: (ByteArray) -> ByteArray?,
    /** In sight, or playing. */
    isActive: StateFlow<Boolean>,
    /** Null in builds that aren't released. */
    val updates: Updates? = null,
    val homeNetwork: HomeNetwork = HomeNetwork(),
    /** For [levels]. */
    listening: Listening = Listening { throw IOException("nothing listens") },
    /** Why pictures from the web didn't load. */
    val pictures: PictureLog = PictureLog(),
    makePlayer: (App) -> Player,
) {
    val library = Library(store, audio) { devices.libraryEdited() }
    val extras: Extras = Extras(scope, store, audio.covers, youtube, settings, isActive) { details ->
        if (details) library.reload()
        devices.extrasFound()
    }

    val translations = Translations(store, youtube)

    /** Songs that were played without being saved. */
    val played = PlayedSongs(scope, File(audio.root.absoluteFile.parentFile, "played"), keep = { settings.playedSongs.state.value }) { track, folder, arrival ->
        youtube.fetchToPlay(track, folder, settings.accountLimit, arrival)
    }
    private val toSave = ConcurrentHashMap.newKeySet<String>()
    val downloads = Downloads(
        scope, youtube, audio, extras, onTurn = { track -> library.edit { addTrack(track) } },
        accountLimit = { settings.accountLimit }, played = played,
    ) { track ->
        scope.launch {
            library.reload()
            if (toSave.remove(track.id)) say("Saved “${track.title}” to your library")
            extras.refresh()
            devices.extrasFound()
        }
    }
    val devices: Devices =
        Devices(scope, store, connector, dialer, settings, { library.reload() }, extras::refresh, isActive, dialNetwork = homeNetwork::dial)
    /** For TuneLink on a watch. Null where there is no way to reach one. */
    var watch: WatchDesk? = null

    /** Null where the phone has no Bluetooth. */
    var headset: HeadsetDesk? = null

    /** Null where the phone can't do that. */
    var watchInstall: WatchInstall? = null
    val imports = Imports(scope, store, audio, songFiles, shrink) {
        extras.refresh()
        library.edit { } // shows them, and tells the PC
        devices.extrasFound()
    }
    val backups = Backups(this)
    val songs = Songs(audio, downloads, played, devices::remoteSong)

    /** How loud songs are. */
    val levels = Levels(File(audio.root.absoluteFile.parentFile, "loudness.txt"), { songs }, listening)
    val dealer = Dealer(SmartShuffle(store), ::playable)
    val player: Player = makePlayer(this)
    val sleep = SleepTimer(scope, player) { say(it) }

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
            player.state.map { it.track?.id.takeIf { _ -> it.isPlaying && !it.isWaiting } }.distinctUntilChanged()
                .filterNotNull().collect { id ->
                    withContext(Dispatchers.IO) { played.heard(id) }
                    if (isUnsaved(id) && !settings.knowsAboutSaving.state.value && note.value == null) {
                        settings.knowsAboutSaving.set(true)
                        say("Songs you play are only kept for a while. Press Save to keep one.")
                    }
                }
        }
        scope.launch {
            // A song that only fills in wasn't chosen.
            player.state.map { s -> s.track?.id.takeIf { s.coming?.meanwhile != Meanwhile.SAVED_SONG } }.distinctUntilChanged().filterNotNull().collect { id ->
                recentNow.update { (listOf(id) + (it - id)).take(MAX_RECENT) }
                settings.recent.set(recentNow.value.joinToString("\n"))
            }
        }
        scope.launch { player.state.map { it.track }.distinctUntilChanged().filterNotNull().collect(extras::ask) }
        scope.launch {
            combine(player.state, settings.evenVolume.state) { s, isOn ->
                if (isOn && s.isPlaying) listOfNotNull(s.track, s.queue.getOrNull(s.index + 1)) else emptyList()
            }.distinctUntilChanged().collectLatest(::measure)
        }
        scope.launch { library.view.collect { extras.lookAgain() } }
        scope.launch {
            // The large picture of a song goes together with its copy.
            combine(played.state.map { it.keys }, player.state.map { it.track?.id }) { here, playing -> here + setOfNotNull(playing) }
                .distinctUntilChanged().collect(extras::dropLoose)
        }
        scope.launch {
            downloads.batch.distinctUntilChangedBy { it?.pausedUntil }.collect { if (it?.pausedUntil != null) say(it.text) }
        }
        scope.launch {
            downloads.cleanUp()
            imports.cleanUp()
            library.reload()
            extras.start()
            devices.start()
            updates?.start()
        }
    }

    /** Finds out how loud the song that plays is, then the one after it. */
    private suspend fun measure(tracks: List<Track>) {
        for ((i, track) in tracks.withIndex()) {
            if (!levels.needs(track.id)) continue
            while (!isReady(track.id)) delay(500)
            if (track.id !in library.view.value.here && !played.isHere(track.id)) {
                // It is read from the PC a second time for this, so its own start goes first.
                if (i > 0) return
                delay(REMOTE_AFTER)
            }
            levels.measure(track)
        }
    }

    fun say(text: String, undo: (() -> Unit)? = null) {
        noteNow.value = Note(text, undo)
    }

    fun noteShown(note: Note) {
        noteNow.compareAndSet(note, null)
    }

    /** How many songs that are only played stay here. Fewer: the oldest go now. */
    fun keepPlayed(songs: Int) {
        settings.playedSongs.set(PlayedSongs.checked(songs))
        scope.launch(Dispatchers.IO) { played.trim() }
    }

    // --- what the person does ------------------------------------------------------------------

    /** It is only here for a while, because it was played. */
    fun isUnsaved(trackId: String) = trackId in played.state.value && trackId !in library.view.value.here

    /** Keeps a song that was played. */
    fun save(track: Track) {
        toSave += track.id
        download(listOf(track))
    }

    /**
     * What someone likes or puts into the library is saved if it is here anyway. So it never has to be
     * fetched a second time.
     */
    private fun saveCopies(tracks: List<Track>) = tracks.filter { isUnsaved(it.id) }.forEach(downloads::start)

    /** Songs from a search can be played without keeping them in the library. */
    fun keep(track: Track) = act {
        library.edit { addTrack(track) }
        saveCopies(listOf(track))
    }

    fun vote(track: Track, like: Boolean) = act {
        library.edit {
            if (like) addTrack(track) // liking a song from a search keeps it
            if (like) like(track.id) else dislike(track.id)
        }
        if (like) saveCopies(listOf(track))
        player.scoresChanged()
    }

    fun remove(track: Track) = act {
        val items = library.edit { removeTrack(track.id) } ?: return@act
        say("Removed “${track.title}”") { act { library.edit { restoreTrack(track.id, items) } } }
    }

    fun addToPlaylist(playlistId: String, name: String, tracks: List<Track>) = act {
        val added = library.edit { tracks.map { addToPlaylist(playlistId, it) } } ?: return@act
        saveCopies(tracks)
        say("Added to $name") { act { library.edit { added.forEach(::removeItem) } } }
    }

    fun createPlaylist(name: String, tracks: List<Track> = emptyList()) = act {
        library.edit {
            val id = createPlaylist(name)
            tracks.forEach { addToPlaylist(id, it) }
        }
        saveCopies(tracks)
        say("Created “${name.trim()}”")
    }

    fun renamePlaylist(id: String, name: String) = act { library.edit { renamePlaylist(id, name) } }

    fun excludePlaylist(id: String, excluded: Boolean) = act {
        library.edit { excludePlaylist(id, excluded) }
        player.scoresChanged() // the song drawn to come next may be one of its songs
    }

    fun deletePlaylist(id: String, name: String) = act {
        library.edit { deletePlaylist(id) } ?: return@act
        say("Deleted “$name”") { act { library.edit { restorePlaylist(id) } } }
    }

    fun removeItem(itemId: String, title: String) = act {
        library.edit { removeItem(itemId) } ?: return@act
        say("Removed “$title”") { act { library.edit { restoreItem(itemId) } } }
    }

    fun moveItem(itemId: String, newIndex: Int) = act { library.edit { moveItem(itemId, newIndex) } }

    /** Downloads to keep, so the song joins the library too. A few go before the rest of a long list. */
    fun download(tracks: List<Track>) = act {
        if (tracks.size > FEW_DOWNLOADS) return@act queue(tracks)
        library.edit { tracks.forEach(::addTrack) }
        downloads.startAll(tracks, first = true)
    }

    /** Downloads them one after the other. Each joins the library when its turn comes. */
    fun downloadInTurn(tracks: List<Track>) = act { queue(tracks) }

    private suspend fun queue(tracks: List<Track>) {
        val n = downloads.startAll(tracks)
        if (n == 0) return
        val account = accountNow.value ?: youtube.account().also { accountNow.value = it }
        say(
            listOfNotNull("Downloading ${if (n == 1) "1 song" else "$n songs, one after the other"}", mayUse(account, settings.accountLimit))
                .joinToString(". "),
        )
    }

    /** What to tell before many songs are downloaded, if they may use the account. */
    fun mayUse(account: AccountInfo?, limit: Int): String? {
        if (account?.state != AccountInfo.State.SIGNED_IN || limit == 0) return null
        return "If YouTube wants a sign-in for a song, your account is used for it, for at most ${mostToKeep(limit)} songs an hour."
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
        val songs = if (place.playlistId == null) view.mix else view.songs(place.playlistId)
        return songs.filter { isReady(it.id) }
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

    /** Whether the song can play without asking YouTube. */
    fun isReady(trackId: String) =
        trackId in library.view.value.here || played.isHere(trackId) || devices.remoteSong(trackId) != null

    /** Plays at once: it is here, or enough of it. */
    fun canStart(trackId: String) = isReady(trackId) || played.canStart(trackId)

    /** A saved song for the silence until that one starts, or null. May read the disk. */
    fun filler(before: Track): Track? {
        if (!settings.fillWaits.state.value) return null
        val view = library.view.value
        return dealer.any(view.mix.filter { it.id in view.here && it.id != before.id })
    }

    /** The size of all audio on this phone, and of what was played but is not in the library. */
    fun storage(): Storage {
        val kept = library.view.value.trackIds
        val files = store.files().mapNotNull { f -> audio.find(f.trackId)?.let { f.trackId to it.length() } }
        val (songs, bytes) = played.size()
        return Storage(files.size, files.sumOf { it.second }, files.filter { it.first !in kept }.sumOf { it.second }, songs, bytes)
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

    companion object {
        /** How many of an hour's songs with the account downloads may use, as in tunelink/media/fetch.py. */
        fun mostToKeep(most: Int): Int = most - minOf(20, most / 3)

        private const val FEW_DOWNLOADS = 3
        private const val REMOTE_AFTER = 5_000L
        private const val MAX_SEARCHES = 8
        private const val MAX_RECENT = 30
    }
}

class Storage(val songs: Int, val bytes: Long, val looseBytes: Long, val played: Int, val playedBytes: Long)

class Note(val text: String, val undo: (() -> Unit)?)
