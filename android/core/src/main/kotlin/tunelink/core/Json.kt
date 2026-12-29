package tunelink.core

import java.math.BigInteger

/**
 * JSON that behaves exactly like the PC's, so that both sides accept the same records and measure
 * them the same way. Values are Map, List, String, Boolean, Long, [JsonNumber] and null.
 */
object Json {
    fun parse(text: String): Any? = Parser(text).document()

    fun write(value: Any?): String = StringBuilder().also { write(value, it) }.toString()

    private fun write(value: Any?, out: StringBuilder) {
        when (value) {
            null -> out.append("null")
            is Boolean, is Long, is Int -> out.append(value.toString())
            is JsonNumber -> out.append(value.text)
            is String -> quote(value, out)
            is Map<*, *> -> {
                out.append('{')
                var first = true
                for ((k, v) in value) {
                    if (!first) out.append(',')
                    first = false
                    quote(k as String, out)
                    out.append(':')
                    write(v, out)
                }
                out.append('}')
            }
            is List<*> -> {
                out.append('[')
                value.forEachIndexed { i, v ->
                    if (i > 0) out.append(',')
                    write(v, out)
                }
                out.append(']')
            }
            else -> throw IllegalArgumentException("not a JSON value: ${value.javaClass}")
        }
    }

    private fun quote(s: String, out: StringBuilder) {
        out.append('"')
        for (c in s) {
            when (c) {
                '"' -> out.append("\\\"")
                '\\' -> out.append("\\\\")
                '\n' -> out.append("\\n")
                '\r' -> out.append("\\r")
                '\t' -> out.append("\\t")
                '\b' -> out.append("\\b")
                '\u000c' -> out.append("\\f")
                else ->
                    if (c < ' ') out.append("\\u00").append(HEX[c.code shr 4]).append(HEX[c.code and 15])
                    else out.append(c)
            }
        }
        out.append('"')
    }

    private const val HEX = "0123456789abcdef"

    private class Parser(private val s: String) {
        private var at = 0

        fun document(): Any? {
            val value = value(0)
            space()
            if (at != s.length) fail()
            return value
        }

        private fun fail(): Nothing = throw JsonException("invalid JSON at character $at")

        private fun space() {
            while (at < s.length && s[at] in " \t\n\r") at++
        }

        private fun next(): Char = if (at < s.length) s[at++] else fail()

        private fun take(word: String): Boolean {
            if (!s.startsWith(word, at)) return false
            at += word.length
            return true
        }

        private fun value(depth: Int): Any? {
            if (depth > MAX_DEPTH) throw JsonException("JSON is nested too deeply")
            space()
            if (at == s.length) fail()
            return when (s[at]) {
                '{' -> obj(depth)
                '[' -> list(depth)
                '"' -> string()
                't' -> if (take("true")) true else fail()
                'f' -> if (take("false")) false else fail()
                'n' -> if (take("null")) null else fail()
                else -> number()
            }
        }

        private fun obj(depth: Int): Map<String, Any?> {
            val found = LinkedHashMap<String, Any?>()
            at++
            space()
            if (take("}")) return found
            while (true) {
                space()
                if (at == s.length || s[at] != '"') fail()
                val key = string()
                space()
                if (next() != ':') fail()
                found[key] = value(depth + 1)
                space()
                when (next()) {
                    ',' -> continue
                    '}' -> return found
                    else -> fail()
                }
            }
        }

        private fun list(depth: Int): List<Any?> {
            val found = ArrayList<Any?>()
            at++
            space()
            if (take("]")) return found
            while (true) {
                found += value(depth + 1)
                space()
                when (next()) {
                    ',' -> continue
                    ']' -> return found
                    else -> fail()
                }
            }
        }

        private fun string(): String {
            at++
            val out = StringBuilder()
            while (true) {
                val c = next()
                when {
                    c == '"' -> break
                    c < ' ' -> fail()
                    c != '\\' -> out.append(c)
                    else -> when (val e = next()) {
                        '"', '\\', '/' -> out.append(e)
                        'n' -> out.append('\n')
                        'r' -> out.append('\r')
                        't' -> out.append('\t')
                        'b' -> out.append('\b')
                        'f' -> out.append('\u000c')
                        'u' -> {
                            var code = 0
                            repeat(4) {
                                val digit = HEX.indexOf(next().lowercaseChar())
                                if (digit < 0) fail()
                                code = code * 16 + digit
                            }
                            out.append(code.toChar())
                        }
                        else -> fail()
                    }
                }
            }
            // Half of a character pair can't be stored or sent as UTF-8.
            if (!out.isWellFormed()) throw JsonException("text is not valid Unicode")
            return out.toString()
        }

        private fun number(): Any {
            for (word in listOf("NaN", "Infinity", "-Infinity")) if (take(word)) return JsonNumber(word)
            val start = at
            if (at < s.length && s[at] == '-') at++
            val digits = digits()
            if (digits == 0 || (digits > 1 && s[at - digits] == '0')) fail()
            var whole = true
            if (at < s.length && s[at] == '.') {
                at++
                if (digits() == 0) fail()
                whole = false
            }
            if (at < s.length && s[at] in "eE") {
                at++
                if (at < s.length && s[at] in "+-") at++
                if (digits() == 0) fail()
                whole = false
            }
            val text = s.substring(start, at)
            if (!whole) return JsonNumber(text)
            return text.toLongOrNull() ?: JsonNumber(BigInteger(text).toString())
        }

        private fun digits(): Int {
            val start = at
            while (at < s.length && s[at] in '0'..'9') at++
            return at - start
        }
    }

    private const val MAX_DEPTH = 100
}

/** A number that isn't a 64-bit integer. Kept as written, because only unknown fields hold one. */
data class JsonNumber(val text: String)

class JsonException(message: String) : IllegalArgumentException(message)

/** False if a surrogate stands without its partner. */
internal fun CharSequence.isWellFormed(): Boolean {
    var i = 0
    while (i < length) {
        val c = this[i++]
        if (c.isLowSurrogate()) return false
        if (c.isHighSurrogate() && (i == length || !this[i++].isLowSurrogate())) return false
    }
    return true
}

/** Replaces half characters, which other apps' text can contain and UTF-8 can't. */
internal fun String.wellFormed(): String =
    if (isWellFormed()) this else String(toByteArray(Charsets.UTF_16BE), Charsets.UTF_16BE)

internal val String.characters: Int get() = codePointCount(0, length)

internal fun String.firstCharacters(n: Int): String =
    if (characters <= n) this else substring(0, offsetByCodePoints(0, n))

/** Orders text by character code, as Python and SQLite do. Kotlin's own order differs for emoji. */
internal object ByCodePoint : Comparator<String> {
    override fun compare(a: String, b: String): Int {
        var i = 0
        while (i < a.length && i < b.length) {
            if (a[i] != b[i]) {
                val x = a[i]
                val y = b[i]
                // Surrogates stand for characters above every other one.
                return if (x.isSurrogate() == y.isSurrogate()) x.compareTo(y) else if (x.isSurrogate()) 1 else -1
            }
            i++
        }
        return a.length.compareTo(b.length)
    }
}
