package tunelink.android

import android.content.Context
import android.net.Uri
import android.webkit.CookieManager
import android.webkit.WebResourceRequest
import android.webkit.WebStorage
import android.webkit.WebView
import android.webkit.WebViewClient
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import tunelink.media.KeptBrowser

/**
 * Android's WebView, whose cookies stay in the app's own storage after signing in. No other app can read
 * them there, and they are never backed up. It is opened only to sign in, and to renew a sign-in that has ended.
 */
class SignInBrowser(private val context: Context) : KeptBrowser {
    override suspend fun renew(): String? = withContext(Dispatchers.Main) {
        if (CookieManager.getInstance().getCookie(MUSIC)?.contains(NEEDED) != true) return@withContext null
        val view = WebView(context)
        try {
            withTimeoutOrNull(RENEW_MILLIS) {
                val found = CompletableDeferred<String>()
                prepare(view) { found.complete(it) }
                view.loadUrl(SIGN_IN) // with a sign-in that still counts, Google goes straight on to YouTube Music
                found.await()
            }.also { CookieManager.getInstance().flush() }
        } finally {
            view.stopLoading()
            view.destroy()
        }
    }

    override suspend fun forget() = withContext(Dispatchers.Main) { clear() }

    companion object {
        private const val RENEW_MILLIS = 30_000L
        private const val MUSIC = "https://music.youtube.com"
        private const val NEEDED = "__Secure-3PAPISID="
        const val SIGN_IN = "https://accounts.google.com/ServiceLogin?service=youtube&continue=" +
            "https%3A%2F%2Fwww.youtube.com%2Fsignin%3Faction_handle_signin%3Dtrue%26next%3D" +
            "https%253A%252F%252Fmusic.youtube.com%252F"
        private val SITES = listOf("google.com", "youtube.com")

        /** [onSignIn] gets the cookies whenever YouTube Music has opened signed in. */
        fun prepare(view: WebView, onSignIn: (String) -> Unit) {
            view.settings.javaScriptEnabled = true
            view.settings.domStorageEnabled = true
            view.settings.allowFileAccess = false
            view.webViewClient = object : WebViewClient() {
                override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean =
                    !(request.url.scheme == "https" && isGoogle(request.url.host.orEmpty()))

                override fun onPageFinished(view: WebView, url: String) {
                    if (Uri.parse(url).host != "music.youtube.com") return
                    val found = CookieManager.getInstance().getCookie(MUSIC) ?: return
                    if (NEEDED in found) onSignIn(found)
                }
            }
        }

        /** Without signing out at Google. */
        fun clear() {
            CookieManager.getInstance().removeAllCookies(null)
            CookieManager.getInstance().flush()
            WebStorage.getInstance().deleteAllData()
        }

        /** The sign-in never leaves these sites. Google also sends people to its own country addresses. */
        private fun isGoogle(host: String) =
            SITES.any { host == it || host.endsWith(".$it") } || Regex("accounts\\.google\\.[a-z.]{2,6}").matches(host)
    }
}
