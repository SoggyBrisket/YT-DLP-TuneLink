package tunelink.core

import java.io.File
import java.io.InputStream
import java.nio.file.Files
import java.nio.file.StandardCopyOption.ATOMIC_MOVE
import java.nio.file.StandardCopyOption.REPLACE_EXISTING
import java.security.MessageDigest
import java.util.concurrent.locks.ReentrantLock

/** Audio files on this device. File names come from a hash, never from a peer or a title. */
class AudioFolder(val root: File, private val store: Store) {
    /** Held while copying a song here. Two links to one device must not fill the same partial file. */
    internal val copyLock = ReentrantLock()

    val covers = CoverFolder(File(root, "covers"), store)

    init {
        root.mkdirs()
        check(root.isDirectory) { "can't create the audio folder" }
    }

    /** The song's file, or null if this device doesn't have it. */
    fun find(trackId: String): File? = store.file(trackId)?.let { File(root, it.path) }?.takeIf { it.isFile }

    /**
     * Moves a finished file into the folder, then records it. [source] must be on the same storage,
     * so download into a folder inside [root]. [mime] must be a key of [SUFFIXES].
     */
    fun adopt(trackId: String, source: File, mime: String): AudioFile {
        val suffix = requireNotNull(SUFFIXES[mime]) { "unexpected audio type $mime" }
        val target = File(root, nameFor(trackId) + suffix)
        val file = AudioFile(trackId, target.name, source.length(), source.inputStream().use(::sha256), mime)
        Files.move(source.toPath(), target.toPath(), ATOMIC_MOVE, REPLACE_EXISTING)
        store.setFile(file)
        return file
    }

    internal fun partFor(f: AudioFile) = File(root, "${nameFor(f.trackId)}.${f.sha256.take(16)}.part")

    private fun nameFor(trackId: String) = sha256(trackId.byteInputStream()).take(32)

    companion object {
        /** The audio types both apps know, and the file ending for each. */
        val SUFFIXES = mapOf(
            "audio/mp4" to ".m4a",
            "audio/webm" to ".webm",
            "audio/ogg" to ".ogg",
            "audio/mpeg" to ".mp3",
            "audio/flac" to ".flac",
            "audio/wav" to ".wav",
        )

        internal fun sha256(input: InputStream): String {
            val digest = MessageDigest.getInstance("SHA-256")
            val buffer = ByteArray(64 * 1024)
            while (true) {
                val n = input.read(buffer)
                if (n < 0) break
                digest.update(buffer, 0, n)
            }
            return digest.digest().joinToString("") { "%02x".format(it) }
        }
    }
}
