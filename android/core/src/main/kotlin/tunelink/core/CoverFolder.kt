package tunelink.core

import java.io.File
import java.io.IOException
import java.nio.file.Files
import java.nio.file.StandardCopyOption.ATOMIC_MOVE
import java.nio.file.StandardCopyOption.REPLACE_EXISTING

/**
 * Song pictures kept on this device, so that they are there without the internet. Files are named by
 * what is in them, so the songs of an album share one, and nothing from a peer becomes a name.
 */
class CoverFolder internal constructor(private val root: File, private val store: Store) {
    fun find(trackId: String): File? = fileOf(store.cover(trackId))

    /** The pictures of all songs that have one, by track id. */
    fun all(): Map<String, File> {
        val here = root.list().orEmpty().toHashSet()
        return store.covers().filter { it.path in here }.associate { it.trackId to File(root, it.path) }
    }

    /** Keeps a picture. Throws [IOException] if it is too large or not a picture. */
    @Synchronized // so that no picture is deleted just as another song takes it
    fun adopt(trackId: String, data: ByteArray): CoverFile {
        val mime = pictureType(data)
        if (mime == null || data.size > MAX_BYTES) throw IOException("not a picture that can be kept")
        val hash = AudioFolder.sha256(data.inputStream())
        val target = File(root, hash.take(32) + SUFFIXES[mime])
        if (!target.isFile) {
            root.mkdirs()
            val new = File.createTempFile(".new-", null, root)
            try {
                new.writeBytes(data)
                Files.move(new.toPath(), target.toPath(), ATOMIC_MOVE, REPLACE_EXISTING)
            } finally {
                new.delete()
            }
        }
        return CoverFile(trackId, target.name, data.size.toLong(), hash, mime).also(store::setCover)
    }

    /** Uses a picture that another song already has here. False if none has it. */
    @Synchronized
    internal fun share(trackId: String, sha256: String): Boolean {
        val cover = store.coverByHash(sha256)
        if (cover == null || fileOf(cover) == null) return false
        store.setCover(cover.copy(trackId = trackId))
        return true
    }

    /**
     * Deletes the pictures of songs that were only played and aren't in [keep]. Those of the library and of
     * songs with audio on this device stay. True if there were any.
     */
    @Synchronized
    fun dropLoose(keep: Set<String>): Boolean {
        val before = store.covers().mapTo(HashSet()) { it.path }
        if (!store.dropCovers(keep)) return false
        val left = store.covers().mapTo(HashSet()) { it.path }
        for (path in before - left) File(root, path).delete()
        return true
    }

    internal fun byPicture(sha256: String): File? = fileOf(store.coverByHash(sha256))

    internal fun fileOf(cover: CoverFile?): File? = cover?.let { File(root, it.path) }?.takeIf { it.isFile }

    companion object {
        const val MAX_BYTES = 512 * 1024
        internal val SUFFIXES = mapOf("image/jpeg" to ".jpg", "image/png" to ".png", "image/webp" to ".webp")

        /** Android opens some pictures whole. A small file can hold one that fills the memory. */
        private const val MAX_SIDE = 4096

        /**
         * By how the file begins: neither a web server nor a peer is believed. Null if it isn't a picture
         * that is safe to open.
         */
        internal fun pictureType(data: ByteArray): String? {
            val start = String(data, 0, minOf(data.size, 16), Charsets.ISO_8859_1)
            return try {
                val (type, sides) = when {
                    start.startsWith("\u00ff\u00d8\u00ff") -> "image/jpeg" to jpegSides(data)
                    start.startsWith("\u0089PNG\r\n\u001a\n") -> "image/png" to listOf(data.big(16, 4), data.big(20, 4))
                    start.startsWith("RIFF") && start.startsWith("WEBP", 8) -> "image/webp" to webpSides(data, start.drop(12))
                    else -> return null
                }
                type.takeIf { sides.all { it in 1..MAX_SIDE } }
            } catch (_: IndexOutOfBoundsException) {
                null // it ends too early
            }
        }

        private fun jpegSides(data: ByteArray): List<Long> {
            var at = 2
            while (true) {
                if (data[at] != 0xff.toByte()) return listOf(0)
                val marker = data.big(at + 1, 1).toInt()
                if (marker == 0xff) {
                    at++
                    continue
                }
                // The frame headers. The other three in this range are tables.
                if (marker in 0xc0..0xcf && marker !in listOf(0xc4, 0xc8, 0xcc)) return listOf(data.big(at + 5, 2), data.big(at + 7, 2))
                at += 2 + data.big(at + 2, 2).toInt()
            }
        }

        private fun webpSides(data: ByteArray, kind: String): List<Long> = when (kind) {
            "VP8X" -> listOf(data.little(24, 3) + 1, data.little(27, 3) + 1)
            "VP8 " -> listOf(data.little(26, 2) and 0x3fff, data.little(28, 2) and 0x3fff)
            "VP8L" -> data.little(21, 4).let { listOf((it and 0x3fff) + 1, (it shr 14 and 0x3fff) + 1) }
            else -> listOf(0)
        }

        private fun ByteArray.big(at: Int, n: Int) = (0 until n).fold(0L) { sum, i -> sum shl 8 or (this[at + i].toLong() and 0xff) }

        private fun ByteArray.little(at: Int, n: Int) = (n - 1 downTo 0).fold(0L) { sum, i -> sum shl 8 or (this[at + i].toLong() and 0xff) }
    }
}
