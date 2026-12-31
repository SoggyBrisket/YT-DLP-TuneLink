package tunelink.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.unit.dp
import java.io.File
import java.io.IOException
import java.io.InputStream
import java.io.OutputStream
import java.util.concurrent.ConcurrentHashMap
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.cancel
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.runBlocking
import tunelink.App
import tunelink.KeyValues
import tunelink.Settings
import tunelink.TestDatabase
import tunelink.core.AudioFolder
import tunelink.core.Store
import tunelink.core.Track
import tunelink.devices.Dialer
import tunelink.devices.Nearby
import tunelink.devices.Radio
import tunelink.link.ByteStream
import tunelink.link.IdentityFile
import tunelink.link.LinkConnector
import tunelink.media.AccountInfo
import tunelink.media.Card
import tunelink.media.Chosen
import tunelink.media.Dated
import tunelink.media.Downloaded
import tunelink.media.Found
import tunelink.media.Kind
import tunelink.media.Listed
import tunelink.media.MediaFailed
import tunelink.media.Page
import tunelink.media.Shelf
import tunelink.media.SongFile
import tunelink.media.SongFiles
import tunelink.media.SongList
import tunelink.media.Source
import tunelink.media.YouTube
import tunelink.play.Place
import tunelink.play.PlayedSongs
import tunelink.play.Player
import tunelink.play.PlayerState
import tunelink.play.Repeat
import tunelink.update.Installer
import tunelink.update.Releases
import tunelink.update.Updates

/** The app with a made-up library, YouTube and player, for looking at the screens. */
class Stage(folder: File, private val pc: (address: String) -> ByteStream = { throw IOException("no PC here") }) : AutoCloseable {
    val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
    val store = Store(TestDatabase())
    val audio = AudioFolder(folder.resolve("audio"), store)
    val player = FakePlayer()
    val youtube = FakeYouTube()
    val platform = FakePlatform()
    val files = FakeSongFiles()
    val app: App
    private val installer = object : Installer {
        override val isAllowed = false
        override fun askToAllow() = Unit
        override fun install(file: File, onEnd: (String?) -> Unit) = Unit
    }

    init {
        val key = javax.crypto.spec.SecretKeySpec(ByteArray(16), "AES")
        val identity = IdentityFile(folder.resolve("identity")) { key }.loadOrCreate()
        val values = HashMap<String, String?>()
        values["look-for-updates"] = "false"
        values["update-found"] = "0.2.0 37092093 "
        val settings = Settings(object : KeyValues {
            override fun get(key: String) = values[key]
            override fun set(key: String, value: String?) { values[key] = value }
        })
        val dialer = object : Dialer {
            override val radio = MutableStateFlow(Radio.READY)
            override fun known() = emptyList<Nearby>()
            override fun dial(address: String) = pc(address)
        }
        app = App(
            scope, store, audio, LinkConnector(identity, store, audio, "Pixel"), dialer, settings, youtube, files, { null },
            MutableStateFlow(true),
            Updates(scope, settings, "0.1.0", Releases("http://127.0.0.1:1/"), installer, folder.resolve("update")),
        ) { player }
        settings.theme.set("midnight")
        app.start()
    }

    fun addSongs(folder: File) = runBlocking {
        app.library.edit {
            SONGS.forEach(::addTrack)
            val night = createPlaylist("Late night drive")
            val gym = createPlaylist("Songs for running in the rain when nobody is watching")
            SONGS.take(5).forEach { addToPlaylist(night, it) }
            SONGS.drop(3).forEach { addToPlaylist(gym, it) }
            repeat(3) { like(SONGS[1].id) }
            like(SONGS[4].id)
            repeat(2) { dislike(SONGS[2].id) }
            for (song in SONGS.take(4)) {
                val file = folder.resolve("new").apply { writeText("sound of ${song.title}") }
                audio.adopt(song.id, file, "audio/mp4")
            }
        }
    }

    override fun close() = scope.cancel()
}

private fun song(n: Int, title: String, artist: String, album: String?, seconds: Long) =
    Track("yt:song%07d".format(n), title, listOf(artist), album, seconds * 1000)

val SONGS = listOf(
    song(1, "Paper Lanterns", "Mira Vale", "Harbour Lights", 214),
    song(2, "Glass Orchard", "Mira Vale", "Harbour Lights", 187),
    song(3, "Copper Wires", "The Night Buses", "Terminus", 243),
    song(4, "Tangerine Sky", "Oku", null, 201),
    song(5, "A very long title that goes on and on until it can't fit on the line any more", "An Orchestra With a Long Name", "Collected Works, Volume Three", 3_725),
    song(6, "Saltwater Radio", "Oku", "Dunes", 176),
    song(7, "Slow Tide", "Harbour Kids", "Slow Tide", 260),
)

val MEANINGS = mapOf(
    "Las luces se apagaron en la orilla" to "The lights went out on the shore",
    "Y en cada ventana quedaba una estrella, hasta donde alcanzaba la vista" to "And in every window a star remained, as far as the eye could see",
)

class FakePlayer : Player {
    override val state = MutableStateFlow(PlayerState())
    override var positionMs = 0L

    override fun play(tracks: List<Track>, index: Int, place: Place) =
        state.update { PlayerState(tracks, index, isPlaying = true, durationMs = tracks[index].durationMs ?: 0, place = place) }

    override fun playSmart(place: Place) = play(SONGS, 0, place).also { toggleSmart() }
    override fun toggleSmart() = state.update { it.copy(isSmart = !it.isSmart) }
    override fun scoresChanged() = Unit
    override fun playNext(track: Track) = Unit
    override fun addToQueue(track: Track) = Unit
    override fun jumpTo(index: Int) = state.update { it.copy(index = index) }
    override fun removeAt(index: Int) = Unit
    override fun toggle() = state.update { it.copy(isPlaying = !it.isPlaying) }
    override fun pause() = state.update { it.copy(isPlaying = false) }
    var atEnd: (() -> Unit)? = null
    override fun stopAtEnd(then: (() -> Unit)?) { atEnd = then }
    override fun next() = jumpTo(state.value.index + 1)
    override fun previous() = jumpTo(state.value.index - 1)
    override fun seekTo(positionMs: Long) { this.positionMs = positionMs }
    override fun stopWaiting() = state.update { it.copy(coming = null) }
    override fun setRepeat(repeat: Repeat) = state.update { it.copy(repeat = repeat) }
}

class FakeYouTube : YouTube {
    var info = AccountInfo()
    var homes = 0
    var refreshes = 0
    var translated = 0

    override suspend fun search(query: String, source: Source): List<Track> {
        if (query == "offline") throw MediaFailed("Is this phone connected to the internet?")
        if ("list=" in query) return emptyList()
        return (1..12).map { song(100 + it, "$query $it", if (source == Source.YOUTUBE) "A channel" else "An artist", null, 180L + it) }
    }

    override suspend fun shelves(query: String): List<Shelf> {
        if ("list=PLprivate" in query) throw MediaFailed("This playlist can't be opened. It has to be public or unlisted.")
        if ("list=" in query) return listOf(Shelf("Playlists", cards(Kind.PLAYLIST, "Road songs")))
        return listOf(
            Shelf("Artists", cards(Kind.ARTIST, "Mira Vale", "The Night Buses", "Oku", "Harbour Kids")),
            Shelf("Albums", cards(Kind.ALBUM, "Harbour Lights", "Terminus", "Dunes")),
            Shelf("Playlists", cards(Kind.PLAYLIST, "Rainy evenings", "Long roads")),
        )
    }

    override suspend fun open(card: Card, own: Boolean, refresh: Boolean) =
        Dated(Page(card.title, "Mira Vale · 2024", null, SONGS), if (own) AT else null)

    override suspend fun allSongs(card: Card, onProgress: (Long, Long?) -> Unit): SongList {
        if (card.id == "slow") {
            onProgress(11, 60)
            awaitCancellation()
        }
        return SongList(SONGS.map { Listed(it) }, if (card.kind == Kind.ARTIST) listOf("Live in the rain") else emptyList())
    }

    override suspend fun savedPage(card: Card, own: Boolean): Dated<Page>? = null
    override suspend fun account() = info
    override suspend fun signIn(cookies: String) = AccountInfo(AccountInfo.State.SIGNED_IN, "Ann").also { info = it }
    override suspend fun signOut() = AccountInfo().also { info = it }

    override suspend fun home(source: Source, refresh: Boolean): Dated<List<Shelf>> {
        homes++
        if (refresh) refreshes++
        return Dated(
            listOf(
                Shelf("Your mixes", cards(Kind.MIX, "My Supermix", "Mix 1", "Mix 2")),
                Shelf("Your playlists", cards(Kind.PLAYLIST, "Liked Music", "Road trip")),
                Shelf("Listen again", tracks = SONGS.take(3)),
            ),
            AT,
        )
    }

    override suspend fun savedHome(source: Source): Dated<List<Shelf>>? = null

    override suspend fun download(
        track: Track, folder: File, lrclib: Boolean, account: Int, have: File?,
        onProgress: (Long, Long?) -> Unit,
    ): Downloaded = throw MediaFailed("No downloads here.")

    override suspend fun fetchToPlay(track: Track, folder: File, account: Int, arrival: PlayedSongs.Arrival): File =
        folder.resolve("audio.m4a").apply { writeText("sound") }

    override suspend fun extras(track: Track, need: Set<String>, lrclib: Boolean): Found =
        throw MediaFailed("Nothing to find here.")

    override suspend fun translate(lines: List<String>, to: String): List<String> {
        translated++
        return lines.map { MEANINGS[it].orEmpty() }
    }

    private fun cards(kind: Kind, vararg titles: String) =
        titles.map { Card(kind, it, it, kind.name.lowercase().replaceFirstChar(Char::uppercase)) }

    private companion object {
        const val AT = 1_798_500_000_000L
    }
}

/** Every file is a song named like it, except those that begin with "bad". */
class FakeSongFiles : SongFiles {
    override suspend fun read(file: File, name: String): SongFile {
        if (name.startsWith("bad")) throw MediaFailed("it is damaged, or no music")
        return SongFile(Track("", name.substringBeforeLast('.'), listOf("Mira Vale"), null, 200_000), "audio/mpeg", null, null, false)
    }

    override suspend fun same(track: Track, candidates: List<Track>): String? = null
}

class FakePlatform : Platform {
    override val version = "0.1.0"
    var fold by mutableStateOf<Fold?>(null)
    var goBack: (() -> Unit)? = null

    val pictures = ConcurrentHashMap.newKeySet<String>()

    /** Addresses that can't be loaded now, and how often each was tried. */
    val broken = ConcurrentHashMap<String, Int>()

    @Composable override fun WebPicture(url: String, modifier: Modifier, onFailed: () -> Unit) {
        LaunchedEffect(url) { if (broken.computeIfPresent(url) { _, n -> n + 1 } == null) pictures += url else onFailed() }
        if (url.startsWith("file:")) Box(modifier.background(Color(0xFF2E7D6B)))
    }
    override suspend fun averageColor(url: String): Color? = null
    @Composable override fun Scanner(onCode: (String) -> Unit, modifier: Modifier) = Box(modifier.background(Color.DarkGray))
    @Composable override fun SignInPage(onSignIn: (String) -> Unit, modifier: Modifier) = Box(modifier.background(Color.White))
    @Composable override fun safeArea() = PaddingValues(top = 32.dp, bottom = 20.dp)
    @Composable override fun fold() = fold
    @Composable override fun SystemBars(isDark: Boolean) = Unit
    @Composable override fun OnBack(isEnabled: Boolean, back: () -> Unit) { if (isEnabled) goBack = back }
    @Composable override fun rememberPermission(which: Permission, onAnswer: (Boolean) -> Unit): () -> Unit = { onAnswer(true) }
    @Composable override fun rememberMusicPicker(folder: Boolean, onChosen: (Chosen) -> Unit): () -> Unit = {}
    var saved: File? = null
    @Composable override fun rememberBackupSaver(onChosen: (open: () -> OutputStream) -> Unit): (String) -> Unit =
        { name -> onChosen { File(saved, name).outputStream() } }
    @Composable override fun rememberBackupPicker(onChosen: (open: () -> InputStream) -> Unit): () -> Unit =
        { onChosen { saved!!.listFiles()!!.single().inputStream() } }
    override fun switchBluetoothOn() = Unit
}
