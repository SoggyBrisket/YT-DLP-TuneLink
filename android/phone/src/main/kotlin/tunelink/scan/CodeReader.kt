package tunelink.scan

import com.google.zxing.BinaryBitmap
import com.google.zxing.DecodeHintType
import com.google.zxing.PlanarYUVLuminanceSource
import com.google.zxing.ReaderException
import com.google.zxing.common.HybridBinarizer
import com.google.zxing.qrcode.QRCodeReader

/** Finds a QR code in the brightness of a camera picture, whichever way the phone is held. */
class CodeReader {
    private val reader = QRCodeReader()

    /** [rowStride] is the length of one row in [brightness], which can be more than [width]. */
    fun read(brightness: ByteArray, rowStride: Int, width: Int, height: Int): String? {
        val picture = PlanarYUVLuminanceSource(brightness, rowStride, height, 0, 0, width, height, false)
        return decode(picture) ?: decode(picture.invert()) // a dark theme can show it light on dark
    }

    private fun decode(picture: com.google.zxing.LuminanceSource): String? = try {
        reader.decode(BinaryBitmap(HybridBinarizer(picture)), HINTS).text
    } catch (_: ReaderException) {
        null
    } finally {
        reader.reset()
    }

    private companion object {
        val HINTS = mapOf(DecodeHintType.TRY_HARDER to true)
    }
}
