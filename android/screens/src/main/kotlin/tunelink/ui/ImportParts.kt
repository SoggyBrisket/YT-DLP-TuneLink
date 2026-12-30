package tunelink.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import tunelink.App
import tunelink.media.Import

/** Adds music files that are already on the phone. */
@Composable
fun ImportButton(app: App) {
    val platform = LocalPlatform.current
    val now by app.imports.state.collectAsState()
    var isOpen by remember { mutableStateOf(false) }
    val files = platform.rememberMusicPicker(folder = false) { app.imports.start(it) }
    val folder = platform.rememberMusicPicker(folder = true) { app.imports.start(it) }
    Box {
        SideButton("Import", Icons.Plus, now == null || now?.end != null) { isOpen = true }
        DropdownMenu(isOpen, { isOpen = false }, Modifier.background(look.surface)) {
            for ((name, open) in listOf("Choose files" to files, "Choose a folder" to folder)) {
                DropdownMenuItem({ Text(name) }, {
                    isOpen = false
                    open()
                })
            }
        }
    }
    now?.question?.let { Ask(it, app.imports::answer) }
}

@Composable
private fun Ask(question: Import.Question, answer: (Boolean) -> Unit) {
    val files = if (question.files == 1) "1 file" else "${question.files} files"
    val size = if (question.bytes > 0) ", which take up to ${sizeText(question.bytes)}" else ""
    AlertDialog(
        onDismissRequest = { answer(false) }, containerColor = look.surface,
        title = { Text("Import $files from “${question.folder}”?") },
        text = { Text("TuneLink makes its own copies$size. Your files stay where they are, unchanged.") },
        confirmButton = { TextButton({ answer(true) }) { Text("Import") } },
        dismissButton = { TextButton({ answer(false) }) { Text("Cancel") } },
    )
}

/** How far an import is, or how it went. */
@Composable
fun ImportLine(app: App) {
    val now by app.imports.state.collectAsState()
    var isListing by remember { mutableStateOf(false) }
    val i = now?.takeIf { it.question == null } ?: return
    Row(
        Modifier.fillMaxWidth().padding(start = room.margin, end = room.margin - 12.dp, top = 8.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(
            i.end ?: if (i.total == 0) "Looking for music…" else "Importing file ${i.at} of ${i.total}",
            Modifier.weight(1f), style = MaterialTheme.typography.bodyMedium, color = look.text,
        )
        if (i.end == null) TextButton({ app.imports.stop() }) { Text("Stop") }
        else {
            if (i.failed.isNotEmpty()) TextButton({ isListing = true }) { Text("Which?") }
            TextButton({ app.imports.forget() }) { Text("OK") }
        }
    }
    if (isListing) AlertDialog(
        onDismissRequest = { isListing = false }, containerColor = look.surface,
        title = { Text("Couldn't be imported") },
        text = {
            LazyColumn(Modifier.heightIn(max = 360.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                items(i.failed) { (name, why) ->
                    Column {
                        Text(name, style = MaterialTheme.typography.bodyMedium, color = look.text)
                        Text(why, style = MaterialTheme.typography.bodySmall, color = look.muted)
                    }
                }
            }
        },
        confirmButton = { TextButton({ isListing = false }) { Text("OK") } },
    )
}
