package tunelink.android

import android.content.Context
import android.graphics.Bitmap
import android.net.Uri
import android.os.Handler
import android.os.Looper
import android.webkit.CookieManager
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebStorage
import android.webkit.WebView
import android.webkit.WebViewClient
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import tunelink.media.KeptBrowser
import tunelink.media.Renewal

/**
 * Android's WebView, whose cookies stay in the app's own storage after signing in. No other app can read
 * them there, and they are never backed up. It is opened only to sign in, and to renew a sign-in that has ended.
 */
class SignInBrowser(private val context: Context) : KeptBrowser {
    override suspend fun renew(): Renewal = withContext(Dispatchers.Main) {
        if (CookieManager.getInstance().getCookie(MUSIC)?.contains(NEEDED) != true) {
            return@withContext Renewal.Ended("the app's browser no longer has it")
        }
        val view = WebView(context)
        try {
            val answer = withTimeoutOrNull(RENEW_MILLIS) {
                val found = CompletableDeferred<Renewal>()
                prepare(
                    view,
                    onStay = { found.complete(Renewal.Ended("$it asks for you")) },
                    onError = { found.complete(Renewal.Unclear("the page didn't load")) },
                ) { found.complete(Renewal.Done(it)) }
                view.loadUrl(SIGN_IN) // with a sign-in that still counts, Google goes straight on to YouTube Music
                found.await()
            }
            CookieManager.getInstance().flush()
            answer ?: Renewal.Unclear("the page took too long")
        } finally {
            view.stopLoading()
            view.destroy()
        }
    }

    override suspend fun forget() = withContext(Dispatchers.Main) { clear() }

    companion object {
        private const val RENEW_MILLIS = 45_000L
        private const val SETTLE_MILLIS = 1500L // the page renews some cookies just after it opens
        private const val STAY_MILLIS = 8000L // a page that stays this long isn't only passing by
        private const val MUSIC = "https://music.youtube.com"
        private const val NEEDED = "__Secure-3PAPISID="
        const val SIGN_IN = "https://accounts.google.com/ServiceLogin?service=youtube&continue=" +
            "https%3A%2F%2Fwww.youtube.com%2Fsignin%3Faction_handle_signin%3Dtrue%26next%3D" +
            "https%253A%252F%252Fmusic.youtube.com%252F"
        private val SITES = listOf("google.com", "youtube.com")

        /**
         * [onSignIn] gets the cookies once YouTube Music has opened signed in. The page is closed first: left open,
         * it would go on renewing the sign-in for itself, and YouTube then ends the copy that TuneLink uses.
         * [onStay] hears the site of any other page that stays, and [onError] that a page didn't load.
         */
        fun prepare(view: WebView, onStay: (String) -> Unit = {}, onError: () -> Unit = {}, onSignIn: (String) -> Unit) {
            val later = Handler(Looper.getMainLooper()) // the view's own waits until it is on the screen, and here it may never be
            var isDone = false
            var isBroken = false
            var loads = 0
            view.settings.javaScriptEnabled = true
            view.settings.domStorageEnabled = true
            view.settings.allowFileAccess = false
            view.webViewClient = object : WebViewClient() {
                override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean =
                    !(request.url.scheme == "https" && isGoogle(request.url.host.orEmpty()))

                override fun onPageStarted(view: WebView, url: String, favicon: Bitmap?) {
                    loads++
                    isBroken = false
                }

                override fun onReceivedError(view: WebView, request: WebResourceRequest, error: WebResourceError) {
                    if (!request.isForMainFrame || isDone) return
                    isBroken = true // its error page also finishes
                    onError()
                }

                override fun onPageFinished(view: WebView, url: String) {
                    if (isDone || isBroken) return
                    val load = loads
                    val host = Uri.parse(url).host
                    if (host != "music.youtube.com") {
                        later.postDelayed({ if (!isDone && load == loads) onStay(host ?: "Google") }, STAY_MILLIS)
                        return
                    }
                    later.postDelayed({
                        val found = CookieManager.getInstance().getCookie(MUSIC)
                        if (!isDone && load == loads && found != null && NEEDED in found) {
                            isDone = true
                            view.loadUrl("about:blank")
                            onSignIn(found)
                        }
                    }, SETTLE_MILLIS)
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
