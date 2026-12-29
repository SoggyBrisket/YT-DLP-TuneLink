package tunelink

fun testSettings(): Settings {
    val values = HashMap<String, String?>()
    return Settings(object : KeyValues {
        override fun get(key: String) = values[key]
        override fun set(key: String, value: String?) { values[key] = value }
    })
}
