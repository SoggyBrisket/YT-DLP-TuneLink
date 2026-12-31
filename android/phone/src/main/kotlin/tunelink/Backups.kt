package tunelink

import java.io.IOException
import java.io.InputStream
import java.io.OutputStream
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import tunelink.core.BackupFile
import tunelink.core.InvalidRecord
import tunelink.core.NoBackup
import tunelink.core.Restored

/** Saves the library to a file and brings it back. The PC's twin is ui/backup.py. */
class Backups(private val app: App) {
    private val asked = MutableStateFlow<BackupFile?>(null)

    /** A backup that was read. Nothing happens until [answer]. */
    val question: StateFlow<BackupFile?> = asked.asStateFlow()

    fun save(open: () -> OutputStream) = work("The backup couldn't be saved") {
        val backup = withContext(Dispatchers.IO) {
            BackupFile(System.currentTimeMillis(), app.store.backup(), app.settings.backup()).also { b -> open().use(b::write) }
        }
        app.say("Saved a backup with ${contents(backup)}")
    }

    fun look(open: () -> InputStream) = work("The backup couldn't be read") {
        asked.value = withContext(Dispatchers.IO) { open().use(BackupFile::read) }
    }

    fun answer(yes: Boolean) {
        val backup = asked.value ?: return
        asked.value = null
        if (yes) work("The backup couldn't be restored") {
            val back = try {
                app.library.edit { restore(backup.records) } ?: return@work
            } catch (_: InvalidRecord) {
                return@work app.say("This backup can't be restored. Nothing was changed.")
            }
            val settings = if (backup.madeOn == BackupFile.PHONE) app.settings.restore(backup.settings) else 0
            app.player.scoresChanged()
            app.say(outcome(back, settings))
        }
    }

    private fun work(problem: String, block: suspend () -> Unit) {
        app.scope.launch {
            try {
                block()
            } catch (e: NoBackup) {
                app.say(e.message.orEmpty())
            } catch (_: IOException) {
                app.say("$problem.")
            } catch (_: SecurityException) { // the app that has the file took it back
                app.say("$problem.")
            }
        }
    }

    companion object {
        fun contents(b: BackupFile) = "${many(b.songs, "song", "songs")} and ${many(b.playlists, "playlist", "playlists")}"

        internal fun outcome(back: Restored, settings: Int): String {
            val parts = listOf(
                Triple(back.tracks, "song", "songs"),
                Triple(back.playlists, "playlist", "playlists"),
                Triple(back.items, "playlist entry", "playlist entries"),
                Triple(back.votes, "like or dislike", "likes and dislikes"),
                Triple(settings, "setting", "settings"),
            ).filter { it.first > 0 }.map { (n, one, more) -> many(n, one, more) }
            if (parts.isEmpty()) return "Nothing was missing, so nothing changed"
            return "Brought back " + listOf(parts.dropLast(1).joinToString(", "), parts.last()).filter { it.isNotEmpty() }.joinToString(" and ")
        }

        private fun many(n: Int, one: String, more: String) = if (n == 1) "1 $one" else "$n $more"
    }
}
