package tunelink.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.ui.unit.dp
import java.time.Instant
import java.time.LocalDate
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.util.Locale
import tunelink.App
import tunelink.Backups

/** Saving the library to a file and bringing it back, for the settings page. */
@OptIn(ExperimentalLayoutApi::class)
@Composable
fun BackupPanel(app: App) {
    val platform = LocalPlatform.current
    val question by app.backups.question.collectAsState()
    val save = platform.rememberBackupSaver { app.backups.save(it) }
    val choose = platform.rememberBackupPicker { app.backups.look(it) }
    Panel {
        Text(
            "Saves your songs, playlists, likes and scores, and settings to one file. The music itself isn't in it: songs " +
                "from YouTube can be downloaded again, and music files you imported need a copy of their own. Your YouTube " +
                "sign-in and linked devices aren't in it either.",
            style = MaterialTheme.typography.bodySmall, color = look.muted,
        )
        FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            PanelButton("Save a backup") { save("TuneLink ${LocalDate.now()}.tunelink.json") }
            PanelButton("Restore a backup") { choose() }
        }
        Text(
            "Restoring only adds what is missing. Nothing in your library is removed or replaced. A backup from your PC " +
                "works here too.",
            style = MaterialTheme.typography.bodySmall, color = look.muted,
        )
    }
    question?.let { b ->
        AlertDialog(
            onDismissRequest = { app.backups.answer(false) }, containerColor = look.surface,
            title = { Text("Restore the backup${dayText(b.madeAt)}?") },
            text = {
                Text(
                    "It has ${Backups.contents(b)}. What is missing here comes back, also what you deleted since then, and " +
                        "linked devices get it too. Nothing is removed or replaced.",
                )
            },
            confirmButton = { TextButton({ app.backups.answer(true) }) { Text("Restore") } },
            dismissButton = { TextButton({ app.backups.answer(false) }) { Text("Cancel") } },
        )
    }
}

private fun dayText(atMs: Long): String {
    if (atMs !in 0..MAX_DATE) return ""
    return " from " + DateTimeFormatter.ofPattern("d MMMM yyyy", Locale.ENGLISH).format(Instant.ofEpochMilli(atMs).atZone(ZoneId.systemDefault()))
}

private const val MAX_DATE = 253_402_300_799_000L // the year 9999
