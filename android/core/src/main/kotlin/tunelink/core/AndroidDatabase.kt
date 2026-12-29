package tunelink.core

import android.content.Context
import android.database.Cursor
import android.database.sqlite.SQLiteDatabase

/** The library database on the phone. Open one [Store] on it for the whole app. */
class AndroidDatabase(context: Context, name: String = "library.db") : Database {
    private val db: SQLiteDatabase =
        context.openOrCreateDatabase(name, Context.MODE_ENABLE_WRITE_AHEAD_LOGGING, null)

    override fun execute(sql: String, vararg values: Any) = db.execSQL(sql, values)

    override fun <T> query(sql: String, vararg values: Any, read: (Database.Row) -> T): List<T> =
        db.rawQuery(sql, Array(values.size) { values[it].toString() }).use { cursor ->
            val row = CursorRow(cursor)
            buildList { while (cursor.moveToNext()) add(read(row)) }
        }

    override fun <T> transaction(block: () -> T): T {
        db.beginTransaction()
        try {
            return block().also { db.setTransactionSuccessful() }
        } finally {
            db.endTransaction()
        }
    }

    override fun close() = db.close()

    private class CursorRow(private val cursor: Cursor) : Database.Row {
        override fun string(column: Int): String = cursor.getString(column)
        override fun long(column: Int): Long = cursor.getLong(column)
        override fun bytes(column: Int): ByteArray = cursor.getBlob(column)
    }
}
