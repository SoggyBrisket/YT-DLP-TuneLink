package tunelink.android

import android.content.Context
import android.os.ParcelFileDescriptor
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import androidx.test.uiautomator.By
import androidx.test.uiautomator.BySelector
import androidx.test.uiautomator.UiDevice
import androidx.test.uiautomator.UiObject2
import androidx.test.uiautomator.Until
import java.io.File
import java.util.regex.Pattern
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import tunelink.watch.Spot

/** The phone reaches itself as it would a watch: with the code from Android's own page, over its own Wi-Fi. */
@RunWith(AndroidJUnit4::class)
class WirelessDebuggingTest {
    private val instrumentation = InstrumentationRegistry.getInstrumentation()
    private val context: Context = instrumentation.targetContext
    private val screen = UiDevice.getInstance(instrumentation)

    private fun shell(command: String): String =
        ParcelFileDescriptor.AutoCloseInputStream(instrumentation.uiAutomation.executeShellCommand(command)).bufferedReader().use { it.readText() }.trim()

    private fun find(what: BySelector): UiObject2 {
        repeat(40) {
            screen.wait(Until.findObject(what), 700)?.let { return it }
            if (it >= 3) screen.swipe(screen.displayWidth * 3 / 4, screen.displayHeight * 3 / 4, screen.displayWidth * 3 / 4, screen.displayHeight / 3, 30)
        }
        val seen = screen.findObjects(By.text(Pattern.compile(".+"))).map { it.text }
        throw AssertionError("not on the screen: $what, but $seen")
    }

    @Test fun pairsWithTheCodeAndInstalls() = runBlocking {
        shell("settings put global development_settings_enabled 1")
        shell("settings put global adb_wifi_enabled 0")
        shell("am start -W --activity-clear-task -a android.settings.APPLICATION_DEVELOPMENT_SETTINGS")
        val debugging = WirelessDebugging(context)
        try {
            find(By.text("Wireless debugging")).click()
            screen.wait(Until.findObject(By.text("Use wireless debugging")), 5_000)?.click()
            // Android asks once for each network whether to allow it, maybe late, and can miss an early press.
            val pair = By.text("Pair device with pairing code")
            for (i in 1..30) {
                if (screen.wait(Until.hasObject(pair), 1_000)) break
                screen.findObject(By.text("Allow"))?.click()
            }
            find(pair).click()
            val code = find(By.text(Pattern.compile("[0-9]{6}"))).text
            val address = find(By.text(Pattern.compile("[0-9]+(\\.[0-9]+){3}:[0-9]+"))).text
            val at = withTimeout(20_000) { debugging.pairing.first { it.isNotEmpty() } }.first()
            assertEquals(Spot.from(address), at)
            debugging.pair(at, code)

            val open = withTimeout(20_000) { debugging.open.first { all -> all.any { it.host == at.host } } }.first { it.host == at.host }
            debugging.connect(open).use { phone ->
                assertFalse(phone.isWatch)
                val broken = File(context.cacheDir, "broken.apk").apply { writeText("not an app") }
                val reason = phone.install(broken)
                assertTrue("$reason", reason!!.startsWith("INSTALL_"))
                // A small app of Android's own, in the version that is here already.
                val egg = File(shell("pm path com.android.egg").removePrefix("package:"))
                assertEquals(null, phone.install(egg))
                assertTrue(shell("pm path com.android.egg").startsWith("package:/data/"))
                phone.finish()
            }
            assertEquals("0", shell("settings get global adb_wifi_enabled"))
        } finally {
            debugging.forget()
            shell("settings put global adb_wifi_enabled 0")
            shell("pm uninstall com.android.egg")
            shell("input keyevent KEYCODE_HOME")
        }
    }
}
