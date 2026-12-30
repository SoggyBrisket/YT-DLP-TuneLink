package tunelink.phone

import android.content.ContentResolver
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Rect
import android.net.Uri
import android.provider.DocumentsContract
import android.provider.DocumentsContract.Document
import java.io.ByteArrayOutputStream
import java.io.IOException
import java.io.InputStream
import tunelink.core.CoverFolder
import tunelink.media.Chosen
import tunelink.media.ChosenFile
import tunelink.media.Imports

private class Picked(
    private val resolver: ContentResolver, private val address: Uri, override val name: String, override val size: Long?,
) : ChosenFile {
    override fun open(): InputStream = resolver.openInputStream(address) ?: throw IOException("no such file")
}

/** Files from Android's file picker. TuneLink may read them until it is closed. */
class ChosenFiles(private val resolver: ContentResolver, private val addresses: List<Uri>) : Chosen {
    override val folder = null

    override fun files(): List<ChosenFile> = addresses.map { address ->
        val columns = arrayOf(Document.COLUMN_DISPLAY_NAME, Document.COLUMN_SIZE)
        val said = reading { resolver.query(address, columns, null, null, null) }?.use {
            if (it.moveToFirst()) it.getString(0) to (if (it.isNull(1)) null else it.getLong(1)) else null
        }
        Picked(resolver, address, said?.first ?: "song", said?.second)
    }
}

/** A folder from Android's file picker, with the folders inside it. */
class ChosenFolder(private val resolver: ContentResolver, private val tree: Uri) : Chosen {
    private val root = DocumentsContract.getTreeDocumentId(tree)

    /** The last part of a name like `primary:Music/Old`. */
    override val folder = root.substringAfterLast('/').substringAfterLast(':').ifEmpty { "this folder" }

    override fun files(): List<ChosenFile> {
        val found = ArrayList<ChosenFile>()
        val left = ArrayDeque(listOf(root))
        val seen = HashSet<String>()
        val columns = arrayOf(Document.COLUMN_DOCUMENT_ID, Document.COLUMN_DISPLAY_NAME, Document.COLUMN_MIME_TYPE, Document.COLUMN_SIZE)
        while (left.isNotEmpty()) {
            if (Thread.interrupted()) throw InterruptedException()
            val id = left.removeFirst()
            if (!seen.add(id)) continue
            val inside = DocumentsContract.buildChildDocumentsUriUsingTree(tree, id)
            val rows = reading { resolver.query(inside, columns, null, null, null) }
            if (rows == null && id == root) throw IOException("the folder can't be read")
            rows?.use {
                while (it.moveToNext()) {
                    val name = it.getString(1) ?: continue
                    if (it.getString(2) == Document.MIME_TYPE_DIR) left += it.getString(0)
                    else if (Imports.isMusic(name)) {
                        val address = DocumentsContract.buildDocumentUriUsingTree(tree, it.getString(0))
                        found += Picked(resolver, address, name, if (it.isNull(3)) null else it.getLong(3))
                    }
                }
            }
        }
        return found
    }
}

/** Other apps answer here, and each fails in its own way. */
private fun <T> reading(ask: () -> T?): T? = try {
    ask()
} catch (_: RuntimeException) {
    null
}

/** Null if it isn't a picture. Music files hold some that are larger than anything needs. */
fun shrinkCover(data: ByteArray): ByteArray? {
    val size = BitmapFactory.Options().apply { inJustDecodeBounds = true }
    BitmapFactory.decodeByteArray(data, 0, data.size, size)
    val side = maxOf(size.outWidth, size.outHeight)
    if (side <= 0) return null
    val options = BitmapFactory.Options().apply {
        inSampleSize = 1
        while (side / inSampleSize >= 2 * COVER_SIDE) inSampleSize *= 2
    }
    val whole = BitmapFactory.decodeByteArray(data, 0, data.size, options) ?: return null
    val scale = minOf(1f, COVER_SIDE.toFloat() / maxOf(whole.width, whole.height))
    val width = maxOf(1, (whole.width * scale).toInt())
    val height = maxOf(1, (whole.height * scale).toInt())
    val small = Bitmap.createBitmap(width, height, Bitmap.Config.ARGB_8888)
    Canvas(small).apply {
        drawColor(Color.WHITE) // JPEG has no transparency, and would show it as black
        drawBitmap(whole, null, Rect(0, 0, width, height), android.graphics.Paint(android.graphics.Paint.FILTER_BITMAP_FLAG))
    }
    return listOf(90, 75, 50).firstNotNullOfOrNull { quality ->
        ByteArrayOutputStream().also { small.compress(Bitmap.CompressFormat.JPEG, quality, it) }.toByteArray()
            .takeIf { it.size <= CoverFolder.MAX_BYTES }
    }
}

private const val COVER_SIDE = 1000
