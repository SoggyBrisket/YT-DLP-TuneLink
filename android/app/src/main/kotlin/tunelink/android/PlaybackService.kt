package tunelink.android

import android.app.PendingIntent
import android.content.Intent
import android.os.Bundle
import androidx.annotation.OptIn
import androidx.media3.common.util.UnstableApi
import androidx.media3.session.CommandButton
import androidx.media3.session.MediaSession
import androidx.media3.session.MediaSessionService
import androidx.media3.session.SessionCommand
import androidx.media3.session.SessionResult
import com.google.common.util.concurrent.Futures
import com.google.common.util.concurrent.ListenableFuture

/** The notification, the lock screen, headphone buttons, and music while the app is out of sight. */
@OptIn(UnstableApi::class)
class PlaybackService : MediaSessionService() {
    private var session: MediaSession? = null
    private val player get() = (application as TuneLinkApplication).player

    override fun onCreate() {
        super.onCreate()
        val open = PendingIntent.getActivity(
            this, 0, Intent(this, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE,
        )
        session = MediaSession.Builder(this, player.forAndroid)
            .setSessionActivity(open)
            .setCallback(Callback())
            .setMediaButtonPreferences(
                listOf(
                    button(CommandButton.ICON_THUMB_DOWN_UNFILLED, R.string.dislike, DISLIKE),
                    button(CommandButton.ICON_THUMB_UP_UNFILLED, R.string.like, LIKE),
                ),
            )
            .build()
    }

    private fun button(icon: Int, name: Int, command: SessionCommand) =
        CommandButton.Builder(icon).setDisplayName(getString(name)).setSessionCommand(command).build()

    override fun onGetSession(controllerInfo: MediaSession.ControllerInfo): MediaSession? = session

    override fun onTaskRemoved(rootIntent: Intent?) {
        // The person swiped the app away: keep the music, but don't linger without it.
        if (!player.exo.isPlaying) stopSelf()
    }

    override fun onDestroy() {
        session?.release() // the player itself lives as long as the app
        session = null
        player.serviceEnded()
        super.onDestroy()
    }

    private inner class Callback : MediaSession.Callback {
        override fun onConnect(session: MediaSession, controller: MediaSession.ControllerInfo) =
            MediaSession.ConnectionResult.AcceptedResultBuilder(session)
                .setAvailableSessionCommands(
                    MediaSession.ConnectionResult.DEFAULT_SESSION_COMMANDS.buildUpon().add(LIKE).add(DISLIKE).build(),
                )
                .build()

        override fun onCustomCommand(
            session: MediaSession,
            controller: MediaSession.ControllerInfo,
            customCommand: SessionCommand,
            args: Bundle,
        ): ListenableFuture<SessionResult> {
            val track = player.trackOf(session.player.currentMediaItem)
            val app = (application as TuneLinkApplication).app.value
            if (track != null) app?.vote(track, like = customCommand == LIKE)
            return Futures.immediateFuture(SessionResult(SessionResult.RESULT_SUCCESS))
        }
    }

    private companion object {
        val LIKE = SessionCommand("tunelink.like", Bundle.EMPTY)
        val DISLIKE = SessionCommand("tunelink.dislike", Bundle.EMPTY)
    }
}
