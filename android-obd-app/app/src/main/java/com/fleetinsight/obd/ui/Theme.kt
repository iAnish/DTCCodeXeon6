package com.fleetinsight.obd.ui

import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.graphics.Color

/** Palette shared with the dashboard and the talk deck. */
object Palette {
    val Navy = Color(0xFF0B1B2B)
    val Panel = Color(0xFF12283D)
    val Line = Color(0xFF2A4A6B)
    val Text = Color(0xFFF4F6F8)
    val Soft = Color(0xFFB8C7D6)
    val Blue = Color(0xFF4FB3FF)
    val Amber = Color(0xFFF5A623)
    val Ok = Color(0xFF3DDC97)
    val Critical = Color(0xFFFF6B6B)

    fun level(level: String?): Color = when (level) {
        "ok" -> Ok
        "watch" -> Color(0xFF8FD3FF)
        "warning" -> Amber
        "critical" -> Critical
        else -> Soft
    }
}

@Composable
fun FleetTheme(content: @Composable () -> Unit) {
    MaterialTheme(
        colorScheme = darkColorScheme(
            primary = Palette.Blue,
            onPrimary = Palette.Navy,
            secondary = Palette.Amber,
            background = Palette.Navy,
            onBackground = Palette.Text,
            surface = Palette.Panel,
            onSurface = Palette.Text,
            surfaceVariant = Palette.Panel,
            onSurfaceVariant = Palette.Soft,
            outline = Palette.Line,
            error = Palette.Critical,
        ),
        content = content,
    )
}
