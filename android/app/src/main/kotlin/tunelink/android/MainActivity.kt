package tunelink.android

import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import tunelink.ui.Root

class MainActivity : ComponentActivity() {
    private val application get() = getApplication() as TuneLinkApplication

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        setContent {
            val app by application.app.collectAsState()
            val platform = remember { AndroidPlatform(this) }
            app?.let { Root(it, platform, application.nav) } // until then, the window's own dark background
        }
    }

    override fun onStart() {
        super.onStart()
        application.isOnScreen.value = true
        application.dialer.refresh() // the permission can change in Android's settings
    }

    override fun onStop() {
        application.isOnScreen.value = false
        super.onStop()
    }
}
