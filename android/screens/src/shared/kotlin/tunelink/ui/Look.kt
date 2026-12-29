package tunelink.ui

import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Shapes
import androidx.compose.material3.Typography
import androidx.compose.material3.darkColorScheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.staticCompositionLocalOf
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import java.security.MessageDigest

/** One theme. docs/design.md says what each colour is for, and has the same table. */
class Look(val id: String, val name: String, val isDark: Boolean, colors: LongArray) {
    val background = Color(colors[0])
    val panel = Color(colors[1])
    val surface = Color(colors[2])
    val raised = Color(colors[3])
    val line = Color(colors[4])
    val text = Color(colors[5])
    val muted = Color(colors[6])
    val accent = Color(colors[7])
    val onAccent = Color(colors[8])
}

private fun dark(id: String, name: String, vararg colors: Long) = Look(id, name, true, colors)
private fun light(id: String, name: String, vararg colors: Long) = Look(id, name, false, colors)

val LOOKS = listOf(
    dark("midnight", "Midnight", 0xFF12141C, 0xFF0B0D13, 0xFF1B1E29, 0xFF262A38, 0xFF2F3446, 0xFFF3F4F8, 0xFFA3A9BC, 0xFF8EA2FF, 0xFF0B0D13),
    light("daylight", "Daylight", 0xFFFFFFFF, 0xFFF4F5F9, 0xFFF1F2F7, 0xFFE3E6F0, 0xFFD5D9E5, 0xFF15171F, 0xFF565C6E, 0xFF3D52D5, 0xFFFFFFFF),
    dark("black", "Black", 0xFF000000, 0xFF000000, 0xFF131313, 0xFF222222, 0xFF2E2E2E, 0xFFFFFFFF, 0xFFA8A8A8, 0xFFEDEDED, 0xFF000000),
    dark("ocean", "Ocean", 0xFF0B1B26, 0xFF07131C, 0xFF122838, 0xFF1A374B, 0xFF24475F, 0xFFEAF5FA, 0xFF9BB6C5, 0xFF4FD1D9, 0xFF06202A),
    dark("plum", "Plum", 0xFF1D1226, 0xFF150C1D, 0xFF2A1B37, 0xFF382549, 0xFF48325C, 0xFFF7F0FB, 0xFFBBA6C9, 0xFFF58BC8, 0xFF2A0E20),
    dark("ember", "Ember", 0xFF1E1512, 0xFF150E0C, 0xFF2C1F1A, 0xFF3B2A23, 0xFF4C3830, 0xFFFBF2EC, 0xFFC6AEA2, 0xFFFF9A62, 0xFF2B1206),
    light("meadow", "Meadow", 0xFFFBFAF4, 0xFFF0EFE4, 0xFFF0EFE4, 0xFFE2E1D0, 0xFFD2D0BC, 0xFF1E2119, 0xFF565B4C, 0xFF2F6B4F, 0xFFFFFFFF),
)

/** The choice that follows the phone: Midnight or Daylight. */
const val MATCH_PHONE = "system"

@Composable
fun lookFor(id: String): Look = LOOKS.find { it.id == id } ?: LOOKS[if (isSystemInDarkTheme()) 0 else 1]

val LocalLook = staticCompositionLocalOf { LOOKS.first() }

/** The colours of the chosen theme. */
val look: Look @Composable get() = LocalLook.current

// --- shapes and sizes ------------------------------------------------------------------------------

object Corners {
    val row = RoundedCornerShape(5.dp)
    val card = RoundedCornerShape(8.dp)
    val large = RoundedCornerShape(14.dp)
    val panel = RoundedCornerShape(12.dp)
}

/** How much room the page has. */
class Room(
    val isWide: Boolean,
    val margin: Dp,
    /** The width of a card. */
    val card: Dp,
    /** Under the status bar. */
    val top: Dp,
)

val LocalRoom = staticCompositionLocalOf { Room(false, 16.dp, 160.dp, 0.dp) }
val room: Room @Composable get() = LocalRoom.current

/** Two cards and a bit of the next one on the folded phone, up to five on the open one. */
fun roomFor(width: Dp, isWide: Boolean, top: Dp): Room {
    val margin = if (isWide) 24.dp else 16.dp
    val cards = (width / 176.dp).toInt().coerceIn(2, 5)
    return Room(isWide, margin, (width - margin - GAP * cards - 20.dp) / cards, top)
}

val GAP = 16.dp

@Composable
fun Themed(look: Look, content: @Composable () -> Unit) {
    val base = if (look.isDark) darkColorScheme() else lightColorScheme()
    val colors = base.copy(
        primary = look.accent, onPrimary = look.onAccent,
        primaryContainer = look.raised, onPrimaryContainer = look.text,
        secondary = look.accent, onSecondary = look.onAccent,
        secondaryContainer = look.raised, onSecondaryContainer = look.text,
        background = look.background, onBackground = look.text,
        surface = look.background, onSurface = look.text,
        surfaceVariant = look.line, onSurfaceVariant = look.muted,
        surfaceTint = look.background, outline = look.muted, outlineVariant = look.line,
        inverseSurface = look.text, inverseOnSurface = look.background, inversePrimary = look.accent,
    )
    fun style(size: Int, height: Int, weight: Int) =
        TextStyle(letterSpacing = 0.sp, fontSize = size.sp, lineHeight = height.sp, fontWeight = FontWeight(weight))
    val type = Typography(
        headlineLarge = style(28, 34, 700), // display
        headlineMedium = style(24, 30, 700), // title of a page
        titleLarge = style(18, 24, 650), // section
        titleMedium = style(16, 22, 600), // strong
        bodyLarge = style(16, 22, 600), // name of a song
        bodyMedium = style(16, 23, 400),
        bodySmall = style(14, 19, 400), // second line
        labelLarge = style(14, 18, 600), // on buttons
        labelMedium = style(12, 16, 400), // small
    )
    val shapes = Shapes(
        extraSmall = RoundedCornerShape(8.dp), small = RoundedCornerShape(8.dp),
        medium = Corners.panel, large = Corners.large, extraLarge = RoundedCornerShape(20.dp),
    )
    CompositionLocalProvider(LocalLook provides look) {
        MaterialTheme(colors, shapes, type, content)
    }
}

// --- colours from covers ---------------------------------------------------------------------------

/** For a song or page without a picture: two colours of its own, the same as on the PC. */
fun coverColors(id: String): Pair<Color, Color> {
    val hash = MessageDigest.getInstance("SHA-256").digest(id.toByteArray())
    val number = hash.take(4).fold(0L) { n, b -> n * 256 + (b.toInt() and 0xff) }
    val hue = (number % 360).toFloat()
    return Color.hsl(hue, 105 / 255f, 118 / 255f) to Color.hsl((hue + 38) % 360, 120 / 255f, 62 / 255f)
}

/** The background with a little of a cover in it, so that text on it stays readable. */
fun Look.tinted(cover: Color): Color {
    val max = maxOf(cover.red, cover.green, cover.blue)
    val min = minOf(cover.red, cover.green, cover.blue)
    val light = (max + min) / 2
    val part = max - min
    val saturation = if (part == 0f) 0f else part / (1 - kotlin.math.abs(2 * light - 1)).coerceAtLeast(0.001f)
    val hue = when {
        part == 0f -> 0f
        max == cover.red -> 60 * (((cover.green - cover.blue) / part + 6) % 6)
        max == cover.green -> 60 * ((cover.blue - cover.red) / part + 2)
        else -> 60 * ((cover.red - cover.green) / part + 4)
    }
    val capped = Color.hsl(hue % 360, saturation.coerceIn(0f, 1f), if (isDark) light.coerceAtMost(0.36f) else light.coerceAtLeast(0.64f))
    return mix(background, capped, if (isDark) 0.27f else 0.24f)
}

fun mix(a: Color, b: Color, share: Float) = Color(
    a.red + (b.red - a.red) * share, a.green + (b.green - a.green) * share, a.blue + (b.blue - a.blue) * share,
)
