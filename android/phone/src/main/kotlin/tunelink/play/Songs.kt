package tunelink.play

import java.io.Closeable
import java.io.File
import java.io.IOException
import java.io.InterruptedIOException
import java.io.RandomAccessFile
import kotlinx.coroutines.runBlocking
import tunelink.core.AudioFile
import tunelink.core.AudioFolder
import tunelink.core.Track
import tunelink.media.Downloads
import tunelink.media.MediaFailed
import tunelink.media.Resting

/** An open song, for the player's data source. */
interface SongReader : Closeable {
    val size: Long

    /** Like InputStream.read, but from [position]. -1 at the end. */
    fun read(position: Long, into: ByteArray, offset: Int, length: Int): Int
}

/** A song on a connected PC. */
interface RemoteSong {
    val file: AudioFile
    fun read(position: Long, length: Int): ByteArray
}

/**
 * Finds a song wherever it is: on this phone, on a connected PC, or on YouTube. Opening one from YouTube
 * blocks until its first part is here. Stop it by interrupting the thread.
 */
class Songs(
    private val audio: AudioFolder,
    private val downloads: Downloads,
    private val played: PlayedSongs,
    private val remote: (trackId: String) -> RemoteSong?,
) {
    fun open(track: Track): SongReader {
        // The copy goes first. If the song is saved while it plays, the saved file has its cover and lyrics
        // inside, so everything in it has moved, and the player may open the song again at any place.
        played.find(track.id)?.let { return played.open(it) }
        audio.find(track.id)?.let { return LocalReader(it) }
        remote(track.id)?.let { return RemoteReader(it) }
        if (track.videoId == null) throw MediaFailed("This song is on the PC, which isn't connected.")
        val download = downloads.running(track.id) ?: return played.open(played.getInTurn(track))
        val file = try {
            runBlocking { download.await() }
        } catch (_: InterruptedException) {
            throw InterruptedIOException()
        } catch (_: Resting) {
            return played.open(played.getInTurn(track)) // downloads pause sooner than playing does
        }
        return LocalReader(file)
    }

    /** Gets a song until it can start. Blocks like [open]. */
    fun prepare(track: Track) = open(track).use { reader ->
        val piece = ByteArray(16 * 1024)
        var at = 0L
        while (at < PlayedSongs.START) {
            val n = reader.read(at, piece, 0, piece.size)
            if (n < 0) break
            at += n
        }
    }

    private class LocalReader(file: File) : SongReader {
        private val file = RandomAccessFile(file, "r")
        override val size = this.file.length()

        override fun read(position: Long, into: ByteArray, offset: Int, length: Int): Int {
            file.seek(position)
            return file.read(into, offset, length)
        }

        override fun close() = file.close()
    }

    private class RemoteReader(private val song: RemoteSong) : SongReader {
        override val size = song.file.size
        private var start = 0L
        private var data = ByteArray(0)

        override fun read(position: Long, into: ByteArray, offset: Int, length: Int): Int {
            if (position >= size) return -1
            if (position !in start until start + data.size) {
                // A small first piece, so that music starts soon also over Bluetooth.
                val piece = if (data.isEmpty()) FIRST_PIECE else PIECE
                data = try {
                    song.read(position, piece)
                } catch (_: InterruptedException) {
                    throw InterruptedIOException()
                }
                start = position
                if (data.isEmpty()) throw IOException("the song ended early")
            }
            val from = (position - start).toInt()
            val n = minOf(length, data.size - from)
            data.copyInto(into, offset, from, from + n)
            return n
        }

        override fun close() = Unit
    }

    private companion object {
        const val FIRST_PIECE = 32 * 1024
        const val PIECE = 128 * 1024
    }
}
