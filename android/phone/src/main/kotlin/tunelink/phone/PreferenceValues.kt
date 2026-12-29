package tunelink.phone

import android.content.Context
import tunelink.KeyValues

class PreferenceValues(context: Context) : KeyValues {
    private val preferences = context.getSharedPreferences("settings", Context.MODE_PRIVATE)

    override fun get(key: String): String? = preferences.getString(key, null)

    override fun set(key: String, value: String?) = preferences.edit().putString(key, value).apply()
}
