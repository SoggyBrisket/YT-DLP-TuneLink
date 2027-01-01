package tunelink.android

import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import tunelink.phone.BluetoothEars

@RunWith(AndroidJUnit4::class)
class HeadsetTest {
    /** Not documented for apps, so a new Android may refuse it. */
    @Test fun androidLetsItConnectHeadsets() {
        val context = InstrumentationRegistry.getInstrumentation().targetContext
        val automation = InstrumentationRegistry.getInstrumentation().uiAutomation
        automation.executeShellCommand("cmd bluetooth_manager enable").close()
        automation.grantRuntimePermission(context.packageName, "android.permission.BLUETOOTH_CONNECT")
        val ears = BluetoothEars(context)
        for (i in 1..150) {
            ears.refresh()
            if (ears.isReady && ears.state.value.trouble == null) break
            Thread.sleep(200)
        }
        assertEquals(null, ears.state.value.trouble)
        assertTrue(ears.isReady)
        ears.connect("00:11:22:33:44:55") // nobody's, so nothing comes of it
        assertEquals(null, ears.state.value.trouble)
        ears.disconnect("00:11:22:33:44:55")
        assertEquals(null, ears.state.value.trouble)
    }
}
