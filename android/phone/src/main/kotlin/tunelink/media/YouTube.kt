package tunelink.media

import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import java.io.File
import java.util.Base64
import tunelink.core.Lyrics
import tunelink.core.Track
import tunelink.play.PlayedSongs

enum class Source(val label: String) { YOUTUBE_MUSIC("YouTube Music"), YOUTUBE("YouTube") }

enum class Kind { ALBUM, ARTIST, PLAYLIST, MIX }

/** Something that opens as a page of its own. */
data class Card(
    val kind: Kind,
    val id: String,
    val title: String,
    val subtitle: String = "",
    val thumbnailUrl: String? = null,
    val source: Source = Source.YOUTUBE_MUSIC,
)

/** A titled row of a page. */
data class Shelf(val title: String, val cards: List<Card> = emptyList(), val tracks: List<Track> = emptyList())

/** YouTube Music draws those of radios and mixes itself. */
private const val RADIO_PICTURES = "https://music.youtube.com/image/"
private val PICTURE_SITES = listOf("ytimg.com", "ggpht.com", "googleusercontent.com")

/** The address, if pictures may come from there. A paired device could send any address. */
fun safePicture(url: String?): String? = url?.takeIf {
    if (it.startsWith(RADIO_PICTURES)) return it
    val host = Regex("https://([a-z0-9.-]+)/.*").matchEntire(it)?.groupValues?.get(1)
    host != null && PICTURE_SITES.any { site -> host == site || host.endsWith(".$site") }
}

/**
 * A small picture of the song on the web, which loads fast. The large one is fetched once the song is played
 * or downloaded: see Extras.
 */
val Track.picture: String?
    get() = safePicture(thumbnailUrl)?.let { smallPicture(it) } ?: videoId?.let(::stillOf)

/** The same in full size, for the song that plays. */
val Track.largePicture: String?
    get() = safePicture(thumbnailUrl)?.let { url -> SIZE.replace(url) { sized(it, LARGE_SIDE) } } ?: videoId?.let(::stillOf)

/** The small still that every video has. */
fun stillOf(videoId: String) = "https://i.ytimg.com/vi/$videoId/mqdefault.jpg"

/** The same still from YouTube's own site, for when the picture site can't be reached. */
fun otherStillOf(videoId: String) = "https://img.youtube.com/vi/$videoId/mqdefault.jpg"

/** For a tile in a row. The page that it opens has the large one. */
val Card.picture: String?
    get() = safePicture(thumbnailUrl)?.let { smallPicture(it, CARD_SIDE) }

/** The addresses of YouTube's pictures say which size to send. Any other address stays as it is. */
private fun smallPicture(url: String, side: Int = SMALL_SIDE): String {
    STILL.matchEntire(url)?.let { return stillOf(it.groupValues[1]) }
    return SIZE.replace(url) { if (it.groupValues[1].toInt() > side) sized(it, side) else it.value }
}

private fun sized(old: MatchResult, side: Int) = if (old.value.startsWith("=s")) "=s$side" else "=w$side-h$side"

private const val SMALL_SIDE = 226
private const val CARD_SIDE = 320
private const val LARGE_SIDE = 544 // as finder.py asks for
private val STILL = Regex("https://i\\.ytimg\\.com/vi(?:_webp)?/([A-Za-z0-9_-]{11})/.*")
private val SIZE = Regex("=[ws](\\d{1,5})(?:-h\\d{1,5})?")

data class Page(
    val title: String,
    val subtitle: String = "",
    val thumbnailUrl: String? = null,
    val tracks: List<Track> = emptyList(),
    val shelves: List<Shelf> = emptyList(),
)

/** A song, and the ids that the same song has on other albums. */
class Listed(val track: Track, val others: List<String> = emptyList())

/** [unread] names the albums that couldn't be read. */
class SongList(val songs: List<Listed>, val unread: List<String> = emptyList())

/** [history]: when the sign-in began, ended and was renewed, and why. Oldest first. */
data class AccountInfo(
    val state: State = State.SIGNED_OUT, val name: String? = null, val history: List<Event> = emptyList(),
) {
    data class Event(val atMillis: Long, val what: String)

    enum class State { SIGNED_OUT, SIGNED_IN, EXPIRED }
}

val AccountInfo?.isSignedIn: Boolean get() = this?.state == AccountInfo.State.SIGNED_IN

/** Something from the account and when YouTube was asked for it. Null for what anyone can see. */
class Dated<T>(val content: T, val atMillis: Long?)

/** [extras] is null if they took too long. */
class Downloaded(val file: File, val mime: String, val extras: Found?)

/** YouTube and YouTube Music. Every call may take seconds, and throws [MediaFailed]. */
interface YouTube {
    suspend fun search(query: String, source: Source): List<Track>

    /** Artists, albums and playlists for these words. */
    suspend fun shelves(query: String): List<Shelf>

    /** [own] for cards from [home], which can be private. For those, see [home] about when to call it. */
    suspend fun open(card: Card, own: Boolean, refresh: Boolean = false): Dated<Page>

    /** The last copy of [open], without asking YouTube. */
    suspend fun savedPage(card: Card, own: Boolean): Dated<Page>?

    /**
     * Every song of an artist, or on an album, each once. For an artist with many albums it can take a
     * minute; [onProgress] tells how many are read, and of how many. Never uses the sign-in.
     */
    suspend fun allSongs(card: Card, onProgress: (Long, Long?) -> Unit): SongList

    /**
     * Downloads into [folder], and looks for the song's cover, details and lyrics meanwhile. An m4a file has
     * them inside. [lrclib]: whether that site may be asked too. YouTube is asked as a guest first. Only if it
     * wants a sign-in for the song, the sign-in is used for it. [account] is how many songs an hour may use it,
     * and downloads leave some of those for playing: [Resting] tells when there is room again. Throws [Refused]
     * if there is no point in asking for the next song. [have] is the song's sound in that folder, if it was
     * just played. Then YouTube isn't asked for it again.
     */
    suspend fun download(
        track: Track, folder: File, lrclib: Boolean, account: Int, have: File? = null,
        onProgress: (Long, Long?) -> Unit,
    ): Downloaded

    /**
     * Only the sound, for playing. The file in [folder] can be read while it grows, and its full size is only
     * told if YouTube said it. By the same rules as [download].
     */
    suspend fun fetchToPlay(track: Track, folder: File, account: Int, arrival: PlayedSongs.Arrival): File

    /** Looks for what the song lacks: names from [Extras]. Never uses the sign-in. */
    suspend fun extras(track: Track, need: Set<String>, lrclib: Boolean): Found

    /** Google Translate, line by line, to one of [Translations.LANGUAGES]. An empty line needs none. Never uses the sign-in. */
    suspend fun translate(lines: List<String>, to: String): List<String>

    suspend fun account(): AccountInfo
    suspend fun signIn(cookies: String): AccountInfo
    suspend fun signOut(): AccountInfo

    /**
     * The person's own mixes, playlists and other rows. Uses the sign-in if the last copy is over a day
     * old, or for a [refresh]. So call it only when the person opens that page, never at start or in the
     * background, and with [refresh] only when they press Refresh.
     */
    suspend fun home(source: Source, refresh: Boolean = false): Dated<List<Shelf>>

    /** The last copy of [home], without asking YouTube. */
    suspend fun savedHome(source: Source): Dated<List<Shelf>>?
}

/** The browser that the person signed in with. Only a browser can renew a sign-in. */
interface KeptBrowser {
    /** Opens YouTube Music unseen. */
    suspend fun renew(): Renewal
    suspend fun forget()
}

sealed interface Renewal {
    class Done(val cookies: String) : Renewal

    /** Only the person can sign in again. [why] holds nothing from the account. */
    class Ended(val why: String) : Renewal

    /** The page didn't arrive, which says nothing about the sign-in. */
    class Unclear(val why: String) : Renewal
}

class HelperYouTube(
    private val helper: Helper, private val browser: KeptBrowser? = null,
    private val now: () -> Long = System::nanoTime,
) : YouTube {
    private val renewing = Mutex()
    private var renewedAt: Long? = null
    private var failedAt: Long? = null

    /** YouTube ends a copied sign-in after a while. Then the browser renews it once, and the question is asked again. */
    private suspend fun <T> signedIn(refresh: Boolean = false, ask: suspend () -> T): T {
        val started = now()
        try {
            return ask()
        } catch (e: SignInExpired) {
            if (browser == null) throw e
            renewing.withLock {
                if (renewedAt?.let { it - started > 0 } == true) return@withLock // for another question meanwhile
                if (!refresh && failedAt?.let { now() - it < REST_NANOS } == true) throw e
                when (val renewal = browser.renew()) {
                    is Renewal.Done -> helper.ask("renew", "cookies" to renewal.cookies)
                    is Renewal.Ended -> {
                        failedAt = now()
                        helper.ask("not_renewed", "why" to renewal.why, "ended" to true)
                        throw e
                    }
                    is Renewal.Unclear -> {
                        helper.ask("not_renewed", "why" to renewal.why, "ended" to false)
                        throw MediaFailed("Your YouTube sign-in could not be renewed just now. Please try again.")
                    }
                }
                renewedAt = now()
                failedAt = null
            }
        }
        try {
            return ask()
        } catch (e: SignInExpired) {
            failedAt = now()
            throw e
        }
    }

    override suspend fun search(query: String, source: Source) =
        helper.ask("search", "query" to query, "source" to source.name).list(::trackOf)

    override suspend fun shelves(query: String) = helper.ask("shelves", "query" to query).list(::shelf)

    override suspend fun open(card: Card, own: Boolean, refresh: Boolean) =
        dated(signedIn(refresh) { helper.ask("open", "card" to fields(card), "own" to own, "refresh" to refresh) }, ::page)!!

    override suspend fun savedPage(card: Card, own: Boolean) =
        dated(helper.ask("saved_page", "card" to fields(card), "own" to own), ::page)

    override suspend fun allSongs(card: Card, onProgress: (Long, Long?) -> Unit): SongList {
        val r = helper.ask("songs", "card" to fields(card), onProgress = onProgress).asObject()!!
        return SongList(
            r["songs"].list { s -> Listed(trackOf(s["track"].asObject()!!), (s["others"] as List<*>).map { it as String }) },
            (r["unread"] as List<*>).map { it as String },
        )
    }

    override suspend fun home(source: Source, refresh: Boolean) =
        dated(signedIn(refresh) { helper.ask("home", "source" to source.name, "refresh" to refresh) }) { it.list(::shelf) }!!

    override suspend fun savedHome(source: Source) =
        dated(helper.ask("saved_home", "source" to source.name)) { it.list(::shelf) }

    private fun <T> dated(value: Any?, read: (Any?) -> T): Dated<T>? {
        val d = value.asObject() ?: return null
        return Dated(read(d["content"]), d["at"] as Long?)
    }

    private fun fields(card: Card) = mapOf(
        "kind" to card.kind.name, "id" to card.id, "title" to card.title, "subtitle" to card.subtitle,
        "thumbnail_url" to card.thumbnailUrl, "source" to card.source.name,
    )

    private fun page(value: Any?): Page {
        val p = value.asObject()!!
        return Page(
            p["title"] as String, p["subtitle"] as String, p["thumbnail_url"] as String?,
            p["tracks"].list(::trackOf), p["shelves"].list(::shelf),
        )
    }

    override suspend fun download(
        track: Track, folder: File, lrclib: Boolean, account: Int, have: File?,
        onProgress: (Long, Long?) -> Unit,
    ): Downloaded {
        val args = arrayOf(
            "track" to fieldsOf(track), "folder" to folder.path, "lrclib" to lrclib, "account" to account,
            "have" to have?.path,
        )
        val r = signedIn { helper.ask("download", *args, settle = true, onProgress = onProgress) }.asObject()!!
        return Downloaded(File(r["path"] as String), r["mime"] as String, r["extras"].asObject()?.let(::found))
    }

    override suspend fun fetchToPlay(track: Track, folder: File, account: Int, arrival: PlayedSongs.Arrival): File {
        val args = arrayOf("track" to fieldsOf(track), "folder" to folder.path, "account" to account)
        val r = signedIn { helper.ask("play", *args, settle = true, onWait = arrival::held, onProgress = arrival) }
        return File(r.asObject()!!["path"] as String)
    }

    override suspend fun extras(track: Track, need: Set<String>, lrclib: Boolean): Found =
        found(helper.ask("extras", "track" to fieldsOf(track), "need" to need.toList(), "lrclib" to lrclib).asObject()!!)

    override suspend fun translate(lines: List<String>, to: String) =
        (helper.ask("translate", "lines" to lines, "to" to to) as List<*>).map { it as String }

    private fun found(f: Map<String, Any?>) = Found(
        trackOf(f["track"].asObject()!!),
        (f["cover"] as String?)?.let(Base64.getDecoder()::decode),
        f["lyrics"].asObject()?.let { Lyrics(it["text"] as String, it["timed"] as Boolean, it["source"] as String) },
        (f["looked"] as List<*>).mapTo(HashSet()) { it as String },
    )

    override suspend fun account() = accountInfo(helper.ask("account"))

    override suspend fun signIn(cookies: String): AccountInfo {
        val account = try {
            accountInfo(helper.ask("sign_in", "cookies" to cookies))
        } catch (e: MediaFailed) {
            browser?.forget()
            throw e
        }
        failedAt = null
        return account
    }

    override suspend fun signOut(): AccountInfo {
        browser?.forget()
        return accountInfo(helper.ask("sign_out"))
    }

    private fun <T> Any?.list(read: (Map<String, Any?>) -> T) = (this as List<*>).map { read(it.asObject()!!) }

    private fun accountInfo(value: Any?): AccountInfo {
        val a = value.asObject()!!
        val history = (a["history"] as List<*>).map { it as List<*> }.map { AccountInfo.Event(it[0] as Long, it[1] as String) }
        return AccountInfo(AccountInfo.State.valueOf((a["state"] as String).uppercase()), a["name"] as String?, history)
    }

    private fun card(c: Map<String, Any?>) = Card(
        Kind.valueOf(c["kind"] as String), c["id"] as String, c["title"] as String, c["subtitle"] as String,
        c["thumbnail_url"] as String?, Source.valueOf(c["source"] as String),
    )

    private fun shelf(s: Map<String, Any?>) =
        Shelf(s["title"] as String, s["cards"].list(::card), s["tracks"].list(::trackOf))

    private companion object {
        const val REST_NANOS = 600_000_000_000 // 10 minutes
    }
}

/** A song as the helper knows it. */
internal fun fieldsOf(t: Track) = mapOf(
    "id" to t.id, "title" to t.title, "artists" to t.artists, "album" to t.album,
    "duration_ms" to t.durationMs, "thumbnail_url" to t.thumbnailUrl, "year" to t.year,
)

internal fun trackOf(t: Map<String, Any?>) = Track(
    t["id"] as String, t["title"] as String, (t["artists"] as List<*>).map { it as String },
    t["album"] as String?, t["duration_ms"] as Long?, t["thumbnail_url"] as String?,
    (t["year"] as Long?)?.toInt(),
)
