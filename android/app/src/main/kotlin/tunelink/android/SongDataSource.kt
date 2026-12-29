package tunelink.android

import android.net.Uri
import androidx.annotation.OptIn
import androidx.media3.common.C
import androidx.media3.common.util.UnstableApi
import androidx.media3.datasource.BaseDataSource
import androidx.media3.datasource.DataSource
import androidx.media3.datasource.DataSourceException
import androidx.media3.datasource.DataSpec
import java.io.IOException
import tunelink.core.Track
import tunelink.play.SongReader
import tunelink.play.Songs

/** Lets the player read a song from wherever [Songs] finds it. */
@OptIn(UnstableApi::class)
class SongDataSource(private val songs: Songs, private val track: (Uri) -> Track?) : BaseDataSource(true) {
    private var reader: SongReader? = null
    private var uri: Uri? = null
    private var position = 0L
    private var left = 0L
    private var isOpen = false

    override fun open(dataSpec: DataSpec): Long {
        uri = dataSpec.uri
        transferInitializing(dataSpec)
        val song = track(dataSpec.uri) ?: throw IOException("unknown song")
        val new = songs.open(song).also { reader = it }
        if (dataSpec.position > new.size) {
            throw DataSourceException(androidx.media3.common.PlaybackException.ERROR_CODE_IO_READ_POSITION_OUT_OF_RANGE)
        }
        position = dataSpec.position
        left = new.size - position
        if (dataSpec.length != C.LENGTH_UNSET.toLong()) left = minOf(left, dataSpec.length)
        isOpen = true
        transferStarted(dataSpec)
        return left
    }

    override fun read(buffer: ByteArray, offset: Int, length: Int): Int {
        if (length == 0) return 0
        if (left == 0L) return C.RESULT_END_OF_INPUT
        val n = reader!!.read(position, buffer, offset, minOf(length.toLong(), left).toInt())
        if (n < 0) return C.RESULT_END_OF_INPUT
        position += n
        left -= n
        bytesTransferred(n)
        return n
    }

    override fun getUri(): Uri? = uri

    override fun close() {
        uri = null
        try {
            reader?.close()
        } finally {
            reader = null
            if (isOpen) transferEnded()
            isOpen = false
        }
    }

    class Factory(private val songs: () -> Songs, private val track: (Uri) -> Track?) : DataSource.Factory {
        override fun createDataSource() = SongDataSource(songs(), track)
    }
}
