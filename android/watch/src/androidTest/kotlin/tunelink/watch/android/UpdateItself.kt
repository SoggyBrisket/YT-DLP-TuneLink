package tunelink.watch.android

import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import java.io.File
import java.util.concurrent.atomic.AtomicReference
import org.junit.Test
import org.junit.runner.RunWith

/**
 * Installs the newer version that run-on-watch.sh put into the app's folder. That ends the app and this test
 * with it, so the script looks at the version afterwards.
 */
@RunWith(AndroidJUnit4::class)
class UpdateItself {
    @Test fun installs() {
        val application = InstrumentationRegistry.getInstrumentation().targetContext.applicationContext as WatchApplication
        check(application.updater.isAllowed) { "it isn't allowed to install" }
        val answer = AtomicReference("nothing yet")
        application.updater.install(File(application.getExternalFilesDir(null), "newer.apk")) { answer.set(it ?: "no reason") }
        Thread.sleep(60_000)
        error("still the old version: ${answer.get()}")
    }
}
