package tunelink.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import tunelink.App
import tunelink.update.Step
import tunelink.update.Updates

/** On the home page, until the person updates or puts it away. */
@Composable
fun UpdateNotice(app: App, updates: Updates) {
    val view by updates.view.collectAsState()
    val later by app.settings.updateLater.state.collectAsState()
    val found = view.found ?: return
    if (found.version == later && view.step == Step.NONE) return
    Panel { UpdateStatus(updates, onLater = updates::later) }
}

/** What is known about a newer version, and the button for it. */
@Composable
fun UpdateStatus(updates: Updates, onLater: (() -> Unit)? = null) {
    val view by updates.view.collectAsState()
    val found = view.found
    if (found != null) {
        Text("TuneLink ${found.version} is out", style = MaterialTheme.typography.bodyLarge, color = look.text)
    }
    val text = when {
        view.problem != null -> view.problem
        view.step == Step.CHECKING -> "Asking GitHub"
        view.step == Step.DOWNLOADING -> "Downloading, ${sizeText(view.bytes)} of ${sizeText(found?.bytes ?: 0)}"
        view.step == Step.INSTALLING -> "Installing. TuneLink closes for this: open it again in a moment."
        found != null -> "Your songs, playlists and settings stay. TuneLink closes for a moment while it installs."
        view.isNewest -> "You have the newest version."
        else -> null
    }
    if (text != null) Text(text, style = MaterialTheme.typography.bodySmall, color = look.muted)
    if (view.step == Step.DOWNLOADING && found != null) {
        LinearProgressIndicator(view.bytes.toFloat() / found.bytes, Modifier.fillMaxWidth(), look.accent, look.raised)
    }
    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        when {
            view.step == Step.DOWNLOADING -> PanelButton("Cancel") { updates.cancel() }
            view.step != Step.NONE -> Unit
            found != null -> {
                MainButton("Update (${sizeText(found.bytes)})", null) { updates.install() }
                if (onLater != null) PanelButton("Later", onClick = onLater)
            }
            else -> PanelButton("Check for updates") { updates.checkNow() }
        }
    }
}
