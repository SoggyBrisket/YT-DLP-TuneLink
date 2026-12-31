package tunelink.phone

import android.media.AudioFormat
import android.media.MediaCodec
import android.media.MediaDataSource
import android.media.MediaExtractor
import android.media.MediaFormat
import java.io.IOException
import java.io.InterruptedIOException
import java.nio.Buffer
import java.nio.ByteBuffer
import java.nio.ByteOrder
import tunelink.play.Listening
import tunelink.play.Meter
import tunelink.play.SongReader

/** With Android's own decoders, much faster than the song plays. */
object SongDecoder : Listening {
    private const val WAIT_MICROS = 10_000L

    override fun listen(song: SongReader): Meter {
        val extractor = MediaExtractor()
        try {
            extractor.setDataSource(Source(song))
            val formats = (0 until extractor.trackCount).map(extractor::getTrackFormat)
            val track = formats.indexOfFirst { it.getString(MediaFormat.KEY_MIME)!!.startsWith("audio/") }
            if (track < 0) throw IOException("no sound")
            extractor.selectTrack(track)
            val codec = MediaCodec.createDecoderByType(formats[track].getString(MediaFormat.KEY_MIME)!!)
            try {
                codec.configure(formats[track], null, null, 0)
                codec.start()
                return decode(extractor, codec)
            } finally {
                codec.release()
            }
        } finally {
            extractor.release()
        }
    }

    private fun decode(extractor: MediaExtractor, codec: MediaCodec): Meter {
        var meter: Meter? = null
        var isFloat = false
        var hasMore = true
        val info = MediaCodec.BufferInfo()
        while (true) {
            if (Thread.currentThread().isInterrupted) throw InterruptedIOException()
            if (hasMore) {
                val at = codec.dequeueInputBuffer(0)
                if (at >= 0) {
                    val size = extractor.readSampleData(codec.getInputBuffer(at)!!, 0)
                    hasMore = size >= 0
                    if (hasMore) {
                        codec.queueInputBuffer(at, 0, size, extractor.sampleTime, 0)
                        extractor.advance()
                    } else {
                        codec.queueInputBuffer(at, 0, 0, 0, MediaCodec.BUFFER_FLAG_END_OF_STREAM)
                    }
                }
            }
            val at = codec.dequeueOutputBuffer(info, WAIT_MICROS)
            if (at == MediaCodec.INFO_OUTPUT_FORMAT_CHANGED) {
                val format = codec.outputFormat
                val encoding = if (format.containsKey(MediaFormat.KEY_PCM_ENCODING)) {
                    format.getInteger(MediaFormat.KEY_PCM_ENCODING)
                } else {
                    AudioFormat.ENCODING_PCM_16BIT
                }
                isFloat = encoding == AudioFormat.ENCODING_PCM_FLOAT
                if (!isFloat && encoding != AudioFormat.ENCODING_PCM_16BIT) throw IOException("unknown samples")
                meter = Meter(format.getInteger(MediaFormat.KEY_SAMPLE_RATE), format.getInteger(MediaFormat.KEY_CHANNEL_COUNT))
            } else if (at >= 0) {
                val data = codec.getOutputBuffer(at)!!
                val part: Buffer = data // ByteBuffer's own position() came after Android 8
                part.position(info.offset)
                part.limit(info.offset + info.size)
                if (info.size > 0) meter!!.addAll(data, isFloat)
                codec.releaseOutputBuffer(at, false)
                if (info.flags and MediaCodec.BUFFER_FLAG_END_OF_STREAM != 0) return meter ?: throw IOException("no sound")
            }
        }
    }

    private fun Meter.addAll(data: ByteBuffer, isFloat: Boolean) {
        data.order(ByteOrder.nativeOrder())
        if (isFloat) {
            val samples = data.asFloatBuffer()
            while (samples.hasRemaining()) add(samples.get().toDouble())
        } else {
            val samples = data.asShortBuffer()
            while (samples.hasRemaining()) add(samples.get() / 32768.0)
        }
    }

    private class Source(private val song: SongReader) : MediaDataSource() {
        override fun getSize() = song.size
        override fun readAt(position: Long, buffer: ByteArray, offset: Int, size: Int): Int =
            if (size == 0) 0 else if (position >= song.size) -1 else song.read(position, buffer, offset, size)
        override fun close() = Unit // whoever opened the song closes it
    }
}
