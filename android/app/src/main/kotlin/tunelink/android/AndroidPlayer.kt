package tunelink.android

import android.content.ComponentName
import android.content.Context
import android.net.Uri
import android.os.Looper
import androidx.annotation.OptIn
import androidx.media3.common.AudioAttributes
import androidx.media3.common.C
import androidx.media3.common.MediaItem
import androidx.media3.common.MediaMetadata
import androidx.media3.common.PlaybackException
import androidx.media3.common.Player as MediaPlayer
import androidx.media3.common.util.UnstableApi
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.source.ProgressiveMediaSource
import androidx.media3.exoplayer.upstream.DefaultLoadErrorHandlingPolicy
import androidx.media3.exoplayer.upstream.LoadErrorHandlingPolicy
import androidx.media3.session.MediaController
import androidx.media3.session.SessionToken
import com.google.common.util.concurrent.ListenableFuture
import java.util.concurrent.ConcurrentHashMap
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import tunelink.App
import tunelink.core.Track
import tunelink.media.MediaFailed
import tunelink.media.Refused
import tunelink.play.Place
import tunelink.play.Player
import tunelink.play.PlayerState
import tunelink.play.Repeat

/** Plays through ExoPlayer. [PlaybackService] shows the same player to the rest of Android. */
@OptIn(UnstableApi::class)
class AndroidPlayer(private val context: Context, private val scope: CoroutineScope) : Player {
    private lateinit var app: App
    private val tracks = ConcurrentHashMap<String, Track>()
    private val now = MutableStateFlow(PlayerState())
    override val state: StateFlow<PlayerState> = now.asStateFlow()

    private var service: ListenableFuture<MediaController>? = null
    private var drawing: Job? = null

    /** How many songs in a row the queue had to pass. */
    private var failures = 0

    /** The song the person picked, until another one plays. If it fails, it stays, so that Play tries again. */
    private var chosen: String? = null

    fun use(app: App) {
        this.app = app
    }

    /** Made at first use, on the main thread. */
    val exo: ExoPlayer by lazy {
        check(Looper.myLooper() == Looper.getMainLooper())
        val source = SongDataSource.Factory({ app.songs }) { uri -> uri.lastPathSegment?.let(tracks::get) }
        val music = AudioAttributes.Builder()
            .setUsage(C.USAGE_MEDIA).setContentType(C.AUDIO_CONTENT_TYPE_MUSIC).build()
        ExoPlayer.Builder(context)
            .setMediaSourceFactory(ProgressiveMediaSource.Factory(source).setLoadErrorHandlingPolicy(Retries()))
            .setAudioAttributes(music, true) // pauses for calls and other apps
            .setHandleAudioBecomingNoisy(true) // pauses when headphones are pulled out
            .setWakeMode(C.WAKE_MODE_NETWORK)
            .build()
            .apply { addListener(Listener()) }
    }

    override val positionMs: Long get() = exo.currentPosition

    override fun play(tracks: List<Track>, index: Int, place: Place) {
        val chosen = tracks.getOrNull(index) ?: return
        endSmart()
        val inTurn = app.settings.downloadInTurn.state.value
        val list = tracks.filterIndexed { i, t -> i == index || inTurn && t.videoId != null || app.isReady(t.id) }
        now.update { it.copy(place = place) }
        begin(list, list.indexOfFirst { it === chosen })
    }

    override fun playSmart(place: Place) {
        endSmart()
        drawing = scope.launch(Dispatchers.Main) {
            val first = withContext(Dispatchers.IO) { app.dealer.start(place) }
            if (first == null) {
                app.say("Nothing in ${place.name} can be played right now.")
            } else {
                now.update { it.copy(place = place, isSmart = true) }
                begin(listOf(first), 0)
            }
        }
    }

    override fun toggleSmart() {
        if (now.value.isSmart) return endSmart()
        app.dealer.goOn(now.value.place)
        now.update { it.copy(isSmart = true) }
        // What the person queued by hand still comes first.
        val from = exo.currentMediaItemIndex + 1 + queuedAfterThis()
        if (from < exo.mediaItemCount) exo.removeMediaItems(from, exo.mediaItemCount)
        drawNext()
    }

    private fun begin(tracks: List<Track>, index: Int) {
        if (tracks.isEmpty()) return
        failures = 0
        chosen = if (now.value.isSmart) null else tracks[index].id
        now.update { it.copy(problem = null) }
        connectService()
        exo.setMediaItems(tracks.map { item(it) }, index, 0)
        exo.prepare()
        exo.play()
    }

    private fun endSmart() {
        drawing?.cancel()
        app.dealer.stop()
        now.update { it.copy(isSmart = false) }
    }

    /** Keeps one drawn song after the playing one, so that there is no gap. */
    private fun drawNext(again: Boolean = false) {
        if (!now.value.isSmart) return
        drawing?.cancel()
        drawing = scope.launch(Dispatchers.Main) {
            val hasNext = exo.currentMediaItemIndex < exo.mediaItemCount - 1
            if (hasNext && !again) return@launch
            val next = withContext(Dispatchers.IO) { app.dealer.next() }
            val last = exo.mediaItemCount - 1
            // Only the drawn song is replaced, not what the person queued before it.
            if (again && exo.currentMediaItemIndex < last && exo.getMediaItemAt(last).origin == Origin.DRAWN) exo.removeMediaItem(last)
            if (next != null && exo.currentMediaItemIndex == exo.mediaItemCount - 1) {
                exo.addMediaItem(item(next, Origin.DRAWN))
                if (exo.playbackState == MediaPlayer.STATE_ENDED) exo.seekToNextMediaItem()
            }
        }
    }

    override fun scoresChanged() {
        scope.launch(Dispatchers.Main) { drawNext(again = true) }
    }

    override fun playNext(track: Track) = insert(track, exo.currentMediaItemIndex + 1)

    override fun addToQueue(track: Track) = insert(track, exo.currentMediaItemIndex + 1 + queuedAfterThis())

    private fun insert(track: Track, at: Int) {
        if (exo.mediaItemCount == 0) return play(listOf(track), 0, Place.LIBRARY)
        exo.addMediaItem(at, item(track, Origin.QUEUED))
    }

    /** Songs added by hand go first, then the list goes on where it was. */
    private fun queuedAfterThis() = (exo.currentMediaItemIndex + 1 until exo.mediaItemCount)
        .takeWhile { exo.getMediaItemAt(it).origin == Origin.QUEUED }.size

    override fun jumpTo(index: Int) {
        failures = 0
        chosen = exo.getMediaItemAt(index).mediaId
        exo.seekToDefaultPosition(index)
        exo.prepare()
        exo.play()
    }

    override fun removeAt(index: Int) = exo.removeMediaItem(index)

    override fun toggle() {
        if (exo.playWhenReady && exo.playbackState != MediaPlayer.STATE_ENDED) return exo.pause()
        connectService()
        if (exo.playbackState == MediaPlayer.STATE_ENDED) exo.seekToDefaultPosition()
        exo.prepare()
        exo.play()
    }

    override fun next() = exo.seekToNextMediaItem()

    override fun previous() = exo.seekToPrevious()

    override fun seekTo(positionMs: Long) = exo.seekTo(positionMs)

    override fun setRepeat(repeat: Repeat) {
        exo.repeatMode = when (repeat) {
            Repeat.OFF -> MediaPlayer.REPEAT_MODE_OFF
            Repeat.ALL -> MediaPlayer.REPEAT_MODE_ALL
            Repeat.ONE -> MediaPlayer.REPEAT_MODE_ONE
        }
    }

    /** Starts the service, which then shows the notification and keeps playing in the background. */
    private fun connectService() {
        if (service != null) return
        val token = SessionToken(context, ComponentName(context, PlaybackService::class.java))
        service = MediaController.Builder(context, token).buildAsync()
    }

    /** The service ended, so the next song has to start it again. */
    fun serviceEnded() {
        service?.let(MediaController::releaseFuture)
        service = null
    }

    fun trackOf(item: MediaItem?): Track? = item?.mediaId?.let(tracks::get)

    private fun item(track: Track, origin: Origin = Origin.LIST): MediaItem {
        tracks[track.id] = track
        val about = MediaMetadata.Builder()
            .setTitle(track.title)
            .setArtist(track.artists.joinToString(", "))
            .setAlbumTitle(track.album)
            .setArtworkUri(app.extras.pictureOf(track)?.let(Uri::parse))
            .setDurationMs(track.durationMs)
            .build()
        return MediaItem.Builder()
            .setMediaId(track.id)
            .setUri(Uri.Builder().scheme("tunelink").authority("song").appendPath(track.id).build())
            .setTag(origin)
            .setMediaMetadata(about)
            .build()
    }

    /** What YouTube or the helper said stands, so it isn't asked again at once. Play tries again. */
    private class Retries : DefaultLoadErrorHandlingPolicy() {
        override fun getRetryDelayMsFor(loadErrorInfo: LoadErrorHandlingPolicy.LoadErrorInfo): Long =
            if (loadErrorInfo.exception is MediaFailed) C.TIME_UNSET else super.getRetryDelayMsFor(loadErrorInfo)
    }

    private enum class Origin { LIST, QUEUED, DRAWN }

    private val MediaItem.origin: Origin? get() = localConfiguration?.tag as? Origin

    private inner class Listener : MediaPlayer.Listener {
        override fun onMediaItemTransition(item: MediaItem?, reason: Int) {
            val id = item?.mediaId ?: return
            if (id != chosen) chosen = null
            // Repeating one song is not a new choice, and neither is a change of the list around it.
            if (reason == MediaPlayer.MEDIA_ITEM_TRANSITION_REASON_REPEAT) return
            scope.launch(Dispatchers.Main) {
                withContext(Dispatchers.IO) { app.dealer.played(id) }
                drawNext()
            }
        }

        override fun onPlayerError(error: PlaybackException) {
            val reason = generateSequence<Throwable>(error) { it.cause }.filterIsInstance<MediaFailed>().firstOrNull()
            val title = trackOf(exo.currentMediaItem)?.title.orEmpty()
            val why = reason?.message ?: "it couldn't be played."
            now.update { it.copy(problem = why) }
            if (reason is Refused || exo.currentMediaItem?.mediaId == chosen) { // the next would be refused too
                app.say("Couldn't get “$title”: $why")
                return exo.pause()
            }
            if (++failures >= MAX_FAILURES) {
                app.say("Stopped after $MAX_FAILURES songs in a row that couldn't be loaded: $why")
                return exo.pause()
            }
            app.say("Couldn't get “$title”: $why")
            if (!exo.hasNextMediaItem()) return exo.pause()
            exo.seekToNextMediaItem()
            exo.prepare()
        }

        override fun onEvents(player: MediaPlayer, events: MediaPlayer.Events) {
            if (player.isPlaying) failures = 0
            if (player.mediaItemCount == 0 && now.value.queue.isEmpty()) return
            // Whatever else is still on its way for playing is stopped.
            val next = player.nextMediaItemIndex.takeIf { it != C.INDEX_UNSET }?.let(player::getMediaItemAt)
            app.played.only(setOfNotNull(player.currentMediaItem?.mediaId, next?.mediaId))
            val changed = events.contains(MediaPlayer.EVENT_TIMELINE_CHANGED)
            now.update { old ->
                old.copy(
                    queue = if (changed) {
                        (0 until player.mediaItemCount).mapNotNull { trackOf(player.getMediaItemAt(it)) }
                    } else {
                        old.queue
                    },
                    index = player.currentMediaItemIndex,
                    isPlaying = player.playWhenReady && player.playbackState != MediaPlayer.STATE_ENDED &&
                        player.playbackState != MediaPlayer.STATE_IDLE,
                    isWaiting = player.playWhenReady && player.playbackState == MediaPlayer.STATE_BUFFERING,
                    durationMs = player.duration.takeIf { it != C.TIME_UNSET }
                        ?: trackOf(player.currentMediaItem)?.durationMs ?: 0,
                    repeat = when (player.repeatMode) {
                        MediaPlayer.REPEAT_MODE_ALL -> Repeat.ALL
                        MediaPlayer.REPEAT_MODE_ONE -> Repeat.ONE
                        else -> Repeat.OFF
                    },
                    problem = if (player.isPlaying) null else old.problem,
                )
            }
        }
    }

    private companion object {
        const val MAX_FAILURES = 3
    }
}
