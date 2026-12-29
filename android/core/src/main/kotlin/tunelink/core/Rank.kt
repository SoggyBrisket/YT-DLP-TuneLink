package tunelink.core

/** Sortable position keys. A new one always fits between two others. See docs/data-model.md. */
internal object Rank {
    private const val DIGITS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"

    fun isValid(rank: String) = rank.isNotEmpty() && rank.all { it in DIGITS } && !rank.endsWith('0')

    /** A key strictly between [low] and [high]. Null means "before all" or "after all". */
    fun between(low: String?, high: String?): String {
        require(low == null || high == null || low < high) { "low must sort before high" }
        val out = StringBuilder()
        var a = low.orEmpty()
        var b = high
        while (true) {
            if (b != null) {
                var same = 0
                while (same < b.length && (a.getOrElse(same) { '0' }) == b[same]) same++
                out.append(b, 0, same)
                a = a.drop(same)
                b = b.substring(same)
            }
            val da = if (a.isEmpty()) 0 else DIGITS.indexOf(a[0])
            if (b == null) {
                // Appending: step by one, so long playlists keep short keys.
                if (da + 1 < DIGITS.length) return out.append(DIGITS[da + 1]).toString()
            } else {
                val db = DIGITS.indexOf(b[0])
                if (db - da > 1) return out.append(DIGITS[(da + db) / 2]).toString()
                if (b.length > 1) return out.append(b[0]).toString()
            }
            out.append(DIGITS[da])
            a = a.drop(1)
            b = null
        }
    }
}
