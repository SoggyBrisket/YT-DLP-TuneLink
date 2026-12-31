package tunelink.android

import android.content.ComponentName
import android.content.Context
import android.net.Uri
import android.os.Looper
import androidx.annotation.OptIn
import androidx.media3.common.AudioAttributes
import androidx.media3.common.C
import androidx.media3.common.ForwardingPlayer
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
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.runInterruptible
import kotlinx.coroutines.withContext
import tunelink.App
import tunelink.core.Track
import tunelink.media.MediaFailed
import tunelink.media.Refused
import tunelink.play.Deck
import tunelink.play.Entry
import tunelink.play.Origin
import tunelink.play.Place
import tunelink.play.Plan
import tunelink.play.Player
import tunelink.play.PlayerState
import tunelink.play.Repeat
import tunelink.play.Waiting

/** Plays through ExoPlayer. [PlaybackService] shows the same player to the rest of Android. */
@OptIn(UnstableApi::class)
class AndroidPlayer(private val context: Context, private val scope: CoroutineScope) : Player {
    private lateinit var app: App
    private val tracks = ConcurrentHashMap<String, Track>()
    private val now = MutableStateFlow(PlayerState())
    override val state: StateFlow<PlayerState> = now.asStateFlow()

    private var service: ListenableFuture<MediaController>? = null
    private var drawing: Job? = null

    /** Gets the second song ready while the first one plays. */
    private var ahead: Job? = null
    private var aheadFor: Pair<Entry, Entry>? = null

    /** How many songs in a row the queue had to pass. */
    private var failures = 0

    /** The song the person picked, until another one plays. If it fails, it stays, so that Play tries again. */
    private var chosen: String? = null

    /** The song that the volume was last set for. */
    private var evenFor: String? = null
    private var gliding: Job? = null

    fun use(app: App) {
        this.app = app
        scope.launch(Dispatchers.Main) {
            combine(app.levels.known, app.settings.evenVolume.state) { _, _ -> }.collect { evenOut() }
        }
    }

    /** All songs about equally loud. A new song starts right; in the middle of one a jump would be heard. */
    private fun evenOut() {
        val id = now.value.track?.id ?: return // before the first song there is no player yet
        val to = if (app.settings.evenVolume.state.value) app.levels.gain(id) else 1f
        gliding?.cancel()
        if (id != evenFor) {
            evenFor = id
            exo.volume = to
            return
        }
        if (exo.volume == to) return
        gliding = scope.launch(Dispatchers.Main) {
            while (exo.volume != to) {
                delay(50)
                exo.volume = if (exo.volume < to) minOf(exo.volume * 1.03f, to) else maxOf(exo.volume / 1.03f, to)
            }
        }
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

    /** What the session shows to Android. Next and Previous of headphones and the notification wait as in the app. */
    val forAndroid: MediaPlayer by lazy {
        object : ForwardingPlayer(exo) {
            override fun seekToNext() = this@AndroidPlayer.next()
            override fun seekToNextMediaItem() = this@AndroidPlayer.next()
            override fun seekToPrevious() = this@AndroidPlayer.previous()
            override fun seekToPreviousMediaItem() = this@AndroidPlayer.previous()
        }
    }

    override fun play(tracks: List<Track>, index: Int, place: Place) {
        val chosen = tracks.getOrNull(index) ?: return
        drawing?.cancel()
        val inTurn = app.settings.downloadInTurn.state.value
        val list = tracks.filterIndexed { i, t -> i == index || inTurn && t.videoId != null || app.isReady(t.id) }
        waiting.pick(Plan(list.map { Entry(it) }, list.indexOfFirst { it === chosen }, place, isChosen = true))
    }

    override fun playSmart(place: Place) {
        drawing?.cancel()
        drawing = scope.launch(Dispatchers.Main) {
            val first = withContext(Dispatchers.IO) { app.dealer.start(place) }
            if (first == null) app.say("Nothing in ${place.name} can be played right now.")
            else waiting.pick(Plan(listOf(Entry(first)), 0, place, isSmart = true))
        }
    }

    override fun toggleSmart() {
        val isSmart = !now.value.isSmart
        now.update { it.copy(isSmart = isSmart) }
        waiting.setSmart(isSmart)
        aimDealer()
        if (!isSmart) return drawing?.cancel() ?: Unit
        if (waiting.isFilling) return
        // What the person queued by hand still comes first.
        val from = exo.currentMediaItemIndex + 1 +
            deck.entries.drop(exo.currentMediaItemIndex + 1).takeWhile { it.origin == Origin.QUEUED }.size
        if (from < exo.mediaItemCount) exo.removeMediaItems(from, exo.mediaItemCount)
        drawNext()
    }

    /** Smart shuffle draws for the queue that comes, or else for the one that plays. */
    private fun aimDealer() {
        val coming = waiting.plan
        if (coming?.isSmart ?: now.value.isSmart) app.dealer.goOn(coming?.place ?: now.value.place) else app.dealer.stop()
    }

    /** Keeps one drawn song after the playing one, so that there is no gap. */
    private fun drawNext(again: Boolean = false) {
        if (!now.value.isSmart || waiting.isOn) return
        drawing?.cancel()
        drawing = scope.launch(Dispatchers.Main) {
            val hasNext = exo.currentMediaItemIndex < exo.mediaItemCount - 1
            if (hasNext && !again) return@launch
            val playing = exo.currentMediaItem?.mediaId
            val next = withContext(Dispatchers.IO) { app.dealer.next(after = playing) }
            if (waiting.isOn) return@launch
            val last = exo.mediaItemCount - 1
            // Only the drawn song is replaced, not what the person queued before it.
            if (again && exo.currentMediaItemIndex < last && exo.getMediaItemAt(last).entry.origin == Origin.DRAWN) exo.removeMediaItem(last)
            if (next != null && exo.currentMediaItemIndex == exo.mediaItemCount - 1) {
                exo.addMediaItem(item(Entry(next, Origin.DRAWN)))
                if (exo.playbackState == MediaPlayer.STATE_ENDED) exo.seekToNextMediaItem()
            }
        }
    }

    override fun scoresChanged() {
        scope.launch(Dispatchers.Main) { drawNext(again = true) }
    }

    override fun playNext(track: Track) = insert(track, last = false)

    override fun addToQueue(track: Track) = insert(track, last = true)

    private fun insert(track: Track, last: Boolean) {
        if (exo.mediaItemCount == 0) play(listOf(track), 0, Place.LIBRARY) else waiting.add(track, last)
    }

    override fun jumpTo(index: Int) = waiting.jumpTo(index)

    override fun removeAt(index: Int) = waiting.removeAt(index)

    override fun stopWaiting() = waiting.cancel()

    override fun toggle() {
        if (exo.playWhenReady && exo.playbackState != MediaPlayer.STATE_ENDED) return exo.pause()
        connectService()
        if (exo.playbackState == MediaPlayer.STATE_ENDED) exo.seekToDefaultPosition()
        exo.prepare()
        exo.play()
    }

    override fun pause() {
        scope.launch(Dispatchers.Main) {
            if (waiting.isFilling) waiting.cancel() // or the song it fills in for would still start
            exo.pause()
        }
    }

    /** For the sleep timer. */
    private var atEnd: (() -> Unit)? = null
    private var waitsAtEnd = false

    override fun stopAtEnd(then: (() -> Unit)?) {
        atEnd = then
        aimEnd()
    }

    private fun aimEnd() {
        exo.pauseAtEndOfMediaItems = waitsAtEnd || atEnd != null
    }

    private fun stopNow(then: () -> Unit) {
        stopAtEnd(null)
        waiting.cancel()
        exo.pause()
        then()
    }

    override fun next() = waiting.next(repeats = exo.repeatMode == MediaPlayer.REPEAT_MODE_ALL)

    override fun previous() {
        val before = exo.previousMediaItemIndex
        when {
            waiting.isOn -> waiting.previous()
            before == C.INDEX_UNSET || exo.currentPosition > exo.maxSeekToPreviousPosition -> exo.seekToPrevious()
            else -> waiting.jumpTo(before, play = exo.playWhenReady)
        }
    }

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

    private fun item(entry: Entry): MediaItem {
        val track = entry.track
        tracks[track.id] = track
        val about = MediaMetadata.Builder()
            .setTitle(track.title)
            .setArtist(track.artists.joinToString(", "))
            .setAlbumTitle(track.album)
            .setArtworkUri(app.extras.largePictureOf(track)?.let(Uri::parse))
            .setDurationMs(track.durationMs)
            .build()
        return MediaItem.Builder()
            .setMediaId(track.id)
            .setUri(Uri.Builder().scheme("tunelink").authority("song").appendPath(track.id).build())
            .setTag(entry)
            .setMediaMetadata(about)
            .build()
    }

    /** What YouTube or the helper said stands, so it isn't asked again at once. Play tries again. */
    private class Retries : DefaultLoadErrorHandlingPolicy() {
        override fun getRetryDelayMsFor(loadErrorInfo: LoadErrorHandlingPolicy.LoadErrorInfo): Long =
            if (loadErrorInfo.exception is MediaFailed) C.TIME_UNSET else super.getRetryDelayMsFor(loadErrorInfo)
    }

    private val MediaItem.entry: Entry get() = localConfiguration!!.tag as Entry

    private val deck = object : Deck {
        override val entries get() = List(exo.mediaItemCount) { exo.getMediaItemAt(it).entry }
        override val index get() = exo.currentMediaItemIndex
        override val current get() = exo.currentMediaItem?.entry
        override val isSounding get() = exo.isPlaying
        override val isOn get() = exo.playWhenReady
        override var stopsAfterThis
            get() = waitsAtEnd
            set(value) {
                waitsAtEnd = value
                aimEnd()
            }

        override fun start(plan: Plan, play: Boolean) {
            connectService()
            exo.setMediaItems(plan.entries.map(::item), plan.index, 0)
            exo.prepare()
            exo.playWhenReady = play
        }

        override fun jump(index: Int, play: Boolean) {
            connectService()
            exo.seekToDefaultPosition(index)
            exo.prepare()
            exo.playWhenReady = play
        }

        override fun follow(entries: List<Entry>) {
            exo.removeMediaItems(index + 1, exo.mediaItemCount)
            exo.addMediaItems(entries.map(::item))
        }

        override fun add(index: Int, entry: Entry) = exo.addMediaItem(index, item(entry))
        override fun remove(index: Int) = exo.removeMediaItem(index)

        override fun rest() {
            exo.pause()
            exo.stop()
        }
    }

    private val waiting: Waiting = Waiting(CoroutineScope(scope.coroutineContext + Dispatchers.Main), deck, object : Waiting.Outside {
        override fun canStart(track: Track) = app.canStart(track.id)
        override suspend fun prepare(track: Track) = runInterruptible(Dispatchers.IO) { app.songs.prepare(track) }
        override fun goesFirst(track: Track?) = tellWhatIsWanted()
        override fun heldSeconds(track: Track) = app.played.heldSeconds(track.id)
        override suspend fun filler(before: Track) = withContext(Dispatchers.IO) { app.filler(before) }
        override suspend fun draw() = withContext(Dispatchers.IO) { app.dealer.next() }
        override fun say(text: String) = app.say(text)

        override fun current() = deck.entries.let { all ->
            Plan(all, deck.index, now.value.place, now.value.isSmart, all.isNotEmpty() && all[deck.index].track.id == chosen)
        }

        override fun enters(plan: Plan) {
            drawing?.cancel()
            failures = 0
            chosen = if (plan.isChosen) plan.track.id else null
            now.update { it.copy(place = plan.place, isSmart = plan.isSmart, problem = null) }
        }

        override fun changed() {
            now.update { it.copy(coming = waiting.coming) }
            aimDealer()
            drawNext()
            getNextReady()
        }
    })

    /** Whatever else is still on its way for playing is stopped. */
    private fun tellWhatIsWanted() {
        val coming = waiting.plan?.track?.id
        val next = exo.nextMediaItemIndex.takeIf { it != C.INDEX_UNSET }?.let(exo::getMediaItemAt)?.mediaId
        app.played.only(setOfNotNull(exo.currentMediaItem?.mediaId, coming ?: next), first = coming)
    }

    /**
     * Gets the next song once this one is all here. ExoPlayer itself would do so only near its end. After a song
     * from a search it waits until this one has played for a while.
     */
    private fun getNextReady() {
        val item = exo.currentMediaItem?.takeIf { now.value.coming == null && exo.repeatMode != MediaPlayer.REPEAT_MODE_ONE }
        val next = item?.let { exo.nextMediaItemIndex }?.takeIf { it != C.INDEX_UNSET }?.let { exo.getMediaItemAt(it).entry }
        val pair = if (item != null && next != null) item.entry to next else null
        if (pair == aheadFor) return
        aheadFor = pair
        ahead?.cancel()
        val (current, following) = pair ?: return
        if (following.track.videoId == null) return
        ahead = scope.launch(Dispatchers.Main) {
            while (!exo.isPlaying || !app.isReady(current.track.id) || now.value.place.isSearch && !hasPlayedAWhile()) delay(500)
            if (!app.canStart(following.track.id)) app.played.get(following.track)
        }
    }

    private fun hasPlayedAWhile() =
        exo.currentPosition >= if (exo.duration == C.TIME_UNSET) AHEAD_AFTER else minOf(AHEAD_AFTER, exo.duration / 2)

    private inner class Listener : MediaPlayer.Listener {
        override fun onMediaItemTransition(item: MediaItem?, reason: Int) {
            val id = item?.mediaId ?: return
            if (id != chosen) chosen = null
            // Repeating one song is not a new choice, and neither is a change of the list around it.
            if (reason == MediaPlayer.MEDIA_ITEM_TRANSITION_REASON_REPEAT) return
            scope.launch(Dispatchers.Main) {
                if (item.entry.origin != Origin.FILLER) withContext(Dispatchers.IO) { app.dealer.played(id) }
                drawNext()
            }
        }

        override fun onPlayWhenReadyChanged(playWhenReady: Boolean, reason: Int) {
            val sleeps = atEnd
            if (reason != MediaPlayer.PLAY_WHEN_READY_CHANGE_REASON_END_OF_MEDIA_ITEM) {
                waiting.turned(playWhenReady, reason == MediaPlayer.PLAY_WHEN_READY_CHANGE_REASON_USER_REQUEST)
            } else if (sleeps != null) {
                stopNow(sleeps)
            } else if (waiting.isOn) {
                waiting.ended()
            } else {
                exo.play() // the wait ended just before the song did
            }
        }

        override fun onPlaybackStateChanged(playbackState: Int) {
            if (playbackState != MediaPlayer.STATE_ENDED) return
            val sleeps = atEnd ?: return waiting.ended()
            if (exo.playWhenReady) stopNow(sleeps) // else onPlayWhenReadyChanged is next, and does it
        }

        override fun onPlayerError(error: PlaybackException) {
            val reason = generateSequence<Throwable>(error) { it.cause }.filterIsInstance<MediaFailed>().firstOrNull()
            val title = trackOf(exo.currentMediaItem)?.title.orEmpty()
            val why = reason?.message ?: "it couldn't be played."
            if (waiting.isOn) {
                app.say("Couldn't play “$title”: $why")
                return waiting.ended()
            }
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
            tellWhatIsWanted()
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
            if (now.value.track?.id != evenFor) evenOut()
            waiting.loads(now.value.isWaiting)
            getNextReady()
        }
    }

    private companion object {
        const val MAX_FAILURES = 3
        const val AHEAD_AFTER = 20_000L
    }
}
