package tunelink.core

/**
 * The little of SQLite that [Store] needs. [AndroidDatabase] is the one for the phone.
 * Calls come from several threads, but Store never makes two at once.
 */
interface Database : AutoCloseable {
    /** Values are String, Long or ByteArray. */
    fun execute(sql: String, vararg values: Any)

    /** Values are String or Long: Android can't search by bytes. */
    fun <T> query(sql: String, vararg values: Any, read: (Row) -> T): List<T>

    /** Runs [block] entirely or, if it throws, not at all. Never called inside itself. */
    fun <T> transaction(block: () -> T): T

    interface Row {
        fun string(column: Int): String
        fun long(column: Int): Long
        fun bytes(column: Int): ByteArray
    }
}
