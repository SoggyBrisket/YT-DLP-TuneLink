package tunelink.ui

import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.produceState
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import tunelink.App

private const val ABOUT = """TuneLink. Copyright (C) 2026 SoggyBrisket and contributors.

TuneLink is free software. You may share and change it under the GNU General Public License, version 3.

It comes with no warranty, as far as the law allows.

The source code is at https://github.com/SoggyBrisket/YT-DLP-TuneLink"""

/** The licences of the app and of everything in it. */
@Composable
fun LicencesPage(nav: Nav) {
    val paragraphs by produceState(emptyList<String>()) { value = withContext(Dispatchers.IO) { licences() } }
    Column {
        PageBar(nav, "Licences")
        LazyColumn(contentPadding = PaddingValues(bottom = 24.dp)) {
            items(paragraphs) {
                if (it.startsWith("# ")) {
                    Heading(it.drop(2))
                } else {
                    Text(
                        it, Modifier.padding(horizontal = room.margin, vertical = 6.dp),
                        color = look.text, style = MaterialTheme.typography.bodySmall,
                    )
                }
            }
        }
    }
}

internal fun licences(): List<String> {
    val all = listOf(ABOUT, read("THIRD-PARTY.txt"), "# GNU General Public License 3", read("LICENSE"))
    return all.flatMap { it.split(Regex("\n\\s*\n")) }.map(::unwrap).filter { it.isNotEmpty() }
}

private fun read(name: String) =
    App::class.java.getResourceAsStream("/tunelink/licences/$name")!!.use { it.readBytes().decodeToString() }

/** The files break their lines for a wide window. Only short lines were meant to end where they do. */
private fun unwrap(paragraph: String): String {
    val lines = paragraph.lines().map(String::trim).filterNot { l -> l.all { it in "=-*" } }
    return lines.foldIndexed("") { i, text, line ->
        if (i == 0) line else text + (if (lines[i - 1].length < 50) "\n" else " ") + line
    }
}
