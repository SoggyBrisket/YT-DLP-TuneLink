package tunelink.ui

import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.StrokeJoin
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.graphics.vector.addPathNodes
import androidx.compose.ui.unit.dp

/** The app's own icons, on a 24 by 24 grid. Most are the PC's: pc/src/tunelink/ui/icons.py. */
object Icons {
    val Home: ImageVector by lazy {
        lines(
            "M4 11l8-7 8 7v8.5a1 1 0 0 1-1 1h-4.5V14h-5v6.5H5a1 1 0 0 1-1-1z",
        )
    }
    val Search: ImageVector by lazy {
        lines(
            "M10.5 4a6.5 6.5 0 1 0 0 13a6.5 6.5 0 0 0 0-13zM15.3 15.3L20.5 20.5",
        )
    }
    val Library: ImageVector by lazy {
        lines(
            "M5 4v16M10 4v16M14.5 4.6l5 14.8",
        )
    }
    val Mic: ImageVector by lazy {
        lines("M12 3.5a3 3 0 0 0-3 3v5a3 3 0 0 0 6 0v-5a3 3 0 0 0-3-3zM6 11.5a6 6 0 0 0 12 0M12 17.5v3")
    }
    val Headset: ImageVector by lazy {
        lines("M4 15v-3a8 8 0 0 1 16 0v3M4 14h3v6h-3zM17 14h3v6h-3z")
    }
    val Devices: ImageVector by lazy {
        lines(
            "M3 5.5h12.5v3M3 5.5v9.5h9M7 19h5M15 10.5h6v10h-6zM17.5 18h1",
        )
    }
    val Settings: ImageVector by lazy {
        lines(
            "M4 7h9M18 7h2M4 17h2M11 17h9M15.5 4.7a2.3 2.3 0 1 0 0 4.6a2.3 2.3 0 0 0 0-4.6zM8.5 14.7a" +
            "2.3 2.3 0 1 0 0 4.6a2.3 2.3 0 0 0 0-4.6z",
        )
    }
    val Music: ImageVector by lazy {
        lines(
            "M9 17.5V5.5l10-2v12M6.5 15a2.5 2.5 0 1 0 0 5a2.5 2.5 0 0 0 0-5zM16.5 13a2.5 2.5 0 1 0 0 " +
            "5a2.5 2.5 0 0 0 0-5z",
        )
    }
    val Video: ImageVector by lazy {
        lines(
            "M3 6.5h18v11H3zM10 9.5l5 2.5-5 2.5z",
        )
    }
    val Playlist: ImageVector by lazy {
        lines(
            "M4 6h12M4 11h12M4 16h6M17 19v-6l4 1.5M15 17a2 2 0 1 0 0 4a2 2 0 0 0 0-4z",
        )
    }
    val Lyrics: ImageVector by lazy {
        lines(
            "M4 5h16v11h-8l-4 4v-4H4zM8 9h8M8 12.5h5",
        )
    }
    val Plus: ImageVector by lazy {
        lines(
            "M12 5v14M5 12h14",
        )
    }
    val Check: ImageVector by lazy {
        lines(
            "M5 12.5l4.5 4.5L19 7.5",
        )
    }
    val Download: ImageVector by lazy {
        lines(
            "M12 4v11M7.5 11l4.5 4.5L16.5 11M5 20h14",
        )
    }
    val Close: ImageVector by lazy {
        lines(
            "M6 6l12 12M18 6L6 18",
        )
    }
    val Back: ImageVector by lazy {
        lines(
            "M14.5 5.5L8 12l6.5 6.5",
        )
    }
    val Down: ImageVector by lazy {
        lines(
            "M5.5 9.5L12 16l6.5-6.5",
        )
    }
    val Queue: ImageVector by lazy {
        lines(
            "M4 6h16M4 11h16M4 16h9M16 14.5v6l4.5-3z",
        )
    }
    val Shuffle: ImageVector by lazy {
        lines(
            "M3 7h3.5c4.5 0 6 10 10.5 10h3.5M3 17h3.5c1.7 0 3-1.4 4-3.2M13.2 9.5C14.2 8 15.4 7 17 7h3" +
            ".5M18 4.5L20.5 7 18 9.5M18 14.5l2.5 2.5-2.5 2.5",
        )
    }
    val Repeat: ImageVector by lazy {
        lines(
            "M17 3.5L20 6.5 17 9.5M20 6.5H7.5a3.5 3.5 0 0 0-3.5 3.5v1.5M7 20.5L4 17.5 7 14.5M4 17.5h1" +
            "2.5a3.5 3.5 0 0 0 3.5-3.5v-1.5",
        )
    }
    val Like: ImageVector by lazy {
        lines(
            "M7 11v9H4.5A1.5 1.5 0 0 1 3 18.5v-6A1.5 1.5 0 0 1 4.5 11zM7 11l3.6-7.4c1.5 0 2.7 1.2 2.7" +
            " 2.7V9.5h5.1c1.3 0 2.3 1.2 2.1 2.5l-1 6c-.2 1.2-1.2 2-2.3 2H7",
        )
    }
    val Dislike: ImageVector by lazy {
        lines(
            "M7 11v9H4.5A1.5 1.5 0 0 1 3 18.5v-6A1.5 1.5 0 0 1 4.5 11zM7 11l3.6-7.4c1.5 0 2.7 1.2 2.7" +
            " 2.7V9.5h5.1c1.3 0 2.3 1.2 2.1 2.5l-1 6c-.2 1.2-1.2 2-2.3 2H7",
            isTurned = true,
        )
    }
    val Play: ImageVector by lazy {
        solid(
            "M7 4.2c0-.8.9-1.3 1.6-.9l11.5 7.8c.6.4.6 1.3 0 1.7L8.6 20.7c-.7.5-1.6 0-1.6-.8z",
        )
    }
    val Pause: ImageVector by lazy {
        solid(
            "M6 4h4.2v16H6zM13.8 4H18v16h-4.2z",
        )
    }
    val Next: ImageVector by lazy {
        solid(
            "M5 5.2c0-.8.9-1.2 1.5-.8L15 11V5h3v14h-3v-6l-8.5 6.6c-.6.4-1.5 0-1.5-.8z",
        )
    }
    val Previous: ImageVector by lazy {
        solid(
            "M19 5.2c0-.8-.9-1.2-1.5-.8L9 11V5H6v14h3v-6l8.5 6.6c.6.4 1.5 0 1.5-.8z",
        )
    }
    val More: ImageVector by lazy {
        solid(
            "M5 10.2a1.8 1.8 0 1 0 0 3.6a1.8 1.8 0 0 0 0-3.6zM12 10.2a1.8 1.8 0 1 0 0 3.6a1.8 1.8 0 0" +
            " 0 0-3.6zM19 10.2a1.8 1.8 0 1 0 0 3.6a1.8 1.8 0 0 0 0-3.6z",
        )
    }
    val Delete: ImageVector by lazy {
        lines(
            "M5 7h14M10 7V4.5h4V7M7 7l.8 12.5h8.4L17 7M10.3 10.5v5.5M13.7 10.5v5.5",
        )
    }
    val Edit: ImageVector by lazy {
        lines(
            "M4.5 19.5l.8-3.8L16 5l3 3L8.3 18.7zM14 7l3 3",
        )
    }
    val Drag: ImageVector by lazy {
        lines(
            "M5 9.5h14M5 14.5h14",
        )
    }
    val Scan: ImageVector by lazy {
        lines(
            "M4 8.5V4h4.5M15.5 4H20v4.5M20 15.5V20h-4.5M8.5 20H4v-4.5M4 12h16",
        )
    }
    val Refresh: ImageVector by lazy {
        lines(
            "M19 12a7 7 0 1 1-2.2-5.1L19 9M19 4.5V9h-4.5",
        )
    }
    val Earlier: ImageVector by lazy {
        lines(
            "M5 4.5v5h5M5.4 9.3a7.8 7.8 0 1 1-1 5.2",
        )
    }
    val Later: ImageVector by lazy {
        lines(
            "M19 4.5v5h-5M18.6 9.3a7.8 7.8 0 1 0 1 5.2",
        )
    }
    val Warning: ImageVector by lazy {
        lines(
            "M12 4a8 8 0 1 0 0 16a8 8 0 0 0 0-16zM12 8v4.8M12 15.8v.2",
        )
    }
    val Expand: ImageVector by lazy {
        lines(
            "M14 4.5h5.5V10M10 19.5H4.5V14M19 5l-5.5 5.5M5 19l5.5-5.5",
        )
    }

    private fun lines(path: String, isTurned: Boolean = false) = draw(path, isTurned) { nodes ->
        addPath(
            nodes, stroke = SolidColor(Color.Black), strokeLineWidth = 1.8f,
            strokeLineCap = StrokeCap.Round, strokeLineJoin = StrokeJoin.Round,
        )
    }

    private fun solid(path: String) = draw(path, false) { addPath(it, fill = SolidColor(Color.Black)) }

    private fun draw(
        path: String,
        isTurned: Boolean,
        add: ImageVector.Builder.(List<androidx.compose.ui.graphics.vector.PathNode>) -> Unit,
    ): ImageVector = ImageVector.Builder(
        defaultWidth = 24.dp, defaultHeight = 24.dp, viewportWidth = 24f, viewportHeight = 24f,
    ).apply {
        if (isTurned) addGroup(rotate = 180f, pivotX = 12f, pivotY = 12f)
        add(addPathNodes(path))
        if (isTurned) clearGroup()
    }.build()
}
