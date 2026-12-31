package tunelink.core

import java.io.ByteArrayOutputStream
import java.io.IOException
import java.io.InputStream
import java.io.OutputStream

/**
 * The file that a library is saved to and brought back from, on any device. docs/data-model.md, "Backup files".
 * [settings] count only for the kind of device in [madeOn].
 */
class BackupFile(
    val madeAt: Long,
    val records: List<Any?>,
    val settings: Map<String, Any?> = emptyMap(),
    val madeOn: String = PHONE,
) {
    val songs: Int get() = count(Record.TRACK)
    val playlists: Int get() = count(Record.PLAYLIST)

    private fun count(kind: String) = records.count { it.asObject()?.get("kind") == kind }

    fun write(to: OutputStream) {
        val data = mapOf(
            "tunelink_backup" to FORMAT, "from" to madeOn, "made_at" to madeAt,
            "settings" to settings, "channels" to emptyList<Any>(), "records" to records,
        )
        to.write(Json.write(data).toByteArray())
        to.flush()
    }

    companion object {
        const val PHONE = "phone"
        private const val FORMAT = 1L
        private const val MAX_BYTES = 64_000_000

        /** [Store.restore] checks the records. Throws [NoBackup], whose text is for the person. */
        fun read(from: InputStream): BackupFile {
            val data = try {
                Json.parse(from.upTo(MAX_BYTES).decodeToString(throwOnInvalidSequence = true)).asObject()
            } catch (_: IllegalArgumentException) {
                null
            } catch (_: CharacterCodingException) {
                null
            }
            val format = data?.get("tunelink_backup") as? Long ?: throw NoBackup(OTHER)
            if (format > FORMAT) throw NoBackup("A newer TuneLink made this backup. Update TuneLink first.")
            return BackupFile(
                data["made_at"] as? Long ?: throw NoBackup(OTHER),
                data["records"] as? List<*> ?: throw NoBackup(OTHER),
                (if ("settings" in data) data["settings"].asObject() else emptyMap()) ?: throw NoBackup(OTHER),
                data["from"] as? String ?: throw NoBackup(OTHER),
            )
        }

        private fun InputStream.upTo(most: Int): ByteArray {
            val all = ByteArrayOutputStream()
            val some = ByteArray(64 * 1024)
            while (true) {
                val n = read(some)
                if (n < 0) return all.toByteArray()
                if (all.size() + n > most) throw NoBackup(OTHER)
                all.write(some, 0, n)
            }
        }

        private const val OTHER = "That file isn't a TuneLink backup, or it is damaged."
    }
}

class NoBackup(message: String) : IOException(message)
