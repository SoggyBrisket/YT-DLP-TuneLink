package tunelink.ui

import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.runtime.Composable
import androidx.compose.runtime.staticCompositionLocalOf
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.unit.Dp
import java.io.InputStream
import java.io.OutputStream
import tunelink.media.Chosen

/** What the screens need from Android. Drawings on a computer use a stand-in. */
interface Platform {
    /** Loads a picture and fills the space. Draws nothing while there is none. Says so if it can't be loaded. */
    @Composable fun WebPicture(url: String, modifier: Modifier, onFailed: () -> Unit)

    /** The average colour of a picture, or null if it can't be loaded. */
    suspend fun averageColor(url: String): Color?

    /** The camera's picture. Calls [onCode] for each QR code it sees, on any thread. */
    @Composable fun Scanner(onCode: (String) -> Unit, modifier: Modifier)

    /** The YouTube Music sign-in page. Calls [onSignIn] with the cookies once the person is signed in. */
    @Composable fun SignInPage(onSignIn: (String) -> Unit, modifier: Modifier)

    /** Room for the status bar, the camera hole, the navigation bar and the keyboard. */
    @Composable fun safeArea(): PaddingValues

    /** Half folded on a table: where the fold is, from the top and from the bottom of the window. */
    @Composable fun fold(): Fold?

    /** Makes the clock and the other signs of the phone light on a dark theme, and dark on a light one. */
    @Composable fun SystemBars(isDark: Boolean)

    @Composable fun OnBack(isEnabled: Boolean, back: () -> Unit)

    /** Shows Android's question, or the app's settings if Android won't ask again. */
    @Composable fun rememberPermission(which: Permission, onAnswer: (Boolean) -> Unit): () -> Unit

    /** Shows Android's own page to choose music files, or with [folder] a folder. */
    @Composable fun rememberMusicPicker(folder: Boolean, onChosen: (Chosen) -> Unit): () -> Unit

    /** Shows Android's own page to choose where a backup goes. The answer takes the name that it offers there. */
    @Composable fun rememberBackupSaver(onChosen: (open: () -> OutputStream) -> Unit): (name: String) -> Unit

    /** Shows Android's own page to choose a backup. */
    @Composable fun rememberBackupPicker(onChosen: (open: () -> InputStream) -> Unit): () -> Unit

    /** Shows Android's own question to switch Bluetooth on. */
    fun switchBluetoothOn()

    val version: String
}

/** The room above and below the fold. */
data class Fold(val above: Dp, val below: Dp)

enum class Permission { BLUETOOTH, CAMERA }

val LocalPlatform = staticCompositionLocalOf<Platform> { error("no platform") }
