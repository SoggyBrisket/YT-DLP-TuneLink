package tunelink.play

import java.io.File
import java.io.IOException
import java.io.InterruptedIOException
import java.util.concurrent.ConcurrentHashMap
import kotlin.math.PI
import kotlin.math.log10
import kotlin.math.pow
import kotlin.math.tan
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.runInterruptible
import tunelink.core.Track

/** Decodes a whole song from start to end. It blocks; stop it by interrupting the thread. */
fun interface Listening {
    /** Makes a [Meter] for the song's sound, fills and returns it. */
    fun listen(song: SongReader): Meter
}

/**
 * How loud songs are, so that the player can play them all about equally loud. The PC's twin is
 * media/loudness.py. A song is measured once and never changed. The results stay in a small file.
 */
class Levels(private val file: File, private val songs: () -> Songs, private val listening: Listening) {
    private val now = MutableStateFlow(load())
    private val failed = ConcurrentHashMap.newKeySet<String>()

    /** Loudness in LUFS by track id. */
    val known: StateFlow<Map<String, Double>> = now.asStateFlow()

    fun needs(trackId: String) = trackId !in now.value && trackId !in failed

    /** All of the song should be here, or this waits for it. One that can't be measured isn't tried again until the next start. */
    suspend fun measure(track: Track) = runInterruptible(Dispatchers.IO) {
        if (!needs(track.id)) return@runInterruptible
        try {
            val lufs = songs().open(track).use { listening.listen(it) }.loudness
            now.update { it + (track.id to lufs) }
            file.appendText("${track.id}\t${"%.2f".format(java.util.Locale.ROOT, lufs)}\n")
        } catch (_: InterruptedIOException) {
            // It is asked for again when it is needed.
        } catch (_: IOException) {
            failed += track.id
        } catch (_: RuntimeException) { // Android's decoders fail with many kinds
            if (!Thread.currentThread().isInterrupted) failed += track.id
        }
    }

    /**
     * What to multiply the song's sound with, at most 1: louder than its file it could be distorted. One that isn't
     * measured yet is taken for as loud as most of today's music. Better too quiet for a moment than much too loud.
     */
    fun gain(trackId: String): Float {
        val lufs = now.value[trackId] ?: TYPICAL
        return 10.0.pow((TARGET - lufs) / 20).coerceAtMost(1.0).toFloat()
    }

    private fun load(): Map<String, Double> = try {
        file.readLines().mapNotNull { line ->
            val (id, lufs) = line.split('\t').takeIf { it.size == 2 } ?: return@mapNotNull null
            lufs.toDoubleOrNull()?.let { id to it }
        }.toMap()
    } catch (_: IOException) {
        emptyMap() // there is none yet
    }

    companion object {
        /** LUFS, as on the PC. */
        const val TARGET = -16.0
        const val TYPICAL = -10.0
    }
}

/** Measures loudness as EBU R 128 and ITU-R BS.1770 say. For one or two channels; more are counted alike. */
class Meter(rate: Int, private val channels: Int) {
    private val shelf = shelf(rate.toDouble())
    private val rumble = rumble(rate.toDouble())
    private val memory = Array(channels) { DoubleArray(4) }
    private val stepSize = rate / 10
    private var inStep = 0
    private var sum = 0.0
    private val steps = ArrayList<Double>() // mean power of each tenth of a second
    private var channel = 0

    /** Samples in turn for each channel, from -1 to 1. */
    fun add(sample: Double) {
        val m = memory[channel]
        val a = sample - shelf.a1 * m[0] - shelf.a2 * m[1]
        val b = shelf.b0 * a + shelf.b1 * m[0] + shelf.b2 * m[1]
        m[1] = m[0]
        m[0] = a
        val c = b - rumble.a1 * m[2] - rumble.a2 * m[3]
        val out = c - 2 * m[2] + m[3]
        m[3] = m[2]
        m[2] = c
        sum += out * out
        if (++channel < channels) return
        channel = 0
        if (++inStep < stepSize) return
        steps += sum / stepSize
        inStep = 0
        sum = 0.0
    }

    /** In LUFS. Silence is [SILENCE], and one channel counts double, because it comes out of both speakers. */
    val loudness: Double get() {
        val blocks = steps.windowed(4) { it.sum() / 4 * if (channels == 1) 2 else 1 }.filter { it > power(SILENCE) }
        if (blocks.isEmpty()) return SILENCE
        val gate = blocks.average() / 10
        return -0.691 + 10 * log10(blocks.filter { it > gate }.average())
    }

    private class Filter(val b0: Double, val b1: Double, val b2: Double, val a1: Double, val a2: Double)

    companion object {
        const val SILENCE = -70.0

        private fun power(lufs: Double) = 10.0.pow((lufs + 0.691) / 10)

        // The standard gives the filters for 48 kHz only. These are the same ones for any rate, as in libebur128.
        private fun shelf(rate: Double): Filter {
            val k = tan(PI * 1681.974450955533 / rate)
            val q = 0.7071752369554196
            val high = 10.0.pow(3.999843853973347 / 20)
            val band = high.pow(0.4996667741545416)
            val a0 = 1 + k / q + k * k
            return Filter(
                (high + band * k / q + k * k) / a0, 2 * (k * k - high) / a0, (high - band * k / q + k * k) / a0,
                2 * (k * k - 1) / a0, (1 - k / q + k * k) / a0,
            )
        }

        private fun rumble(rate: Double): Filter {
            val k = tan(PI * 38.13547087602444 / rate)
            val q = 0.5003270373238773
            val a0 = 1 + k / q + k * k
            return Filter(1.0, -2.0, 1.0, 2 * (k * k - 1) / a0, (1 - k / q + k * k) / a0)
        }
    }
}
