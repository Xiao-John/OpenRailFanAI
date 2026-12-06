package org.openrailfanai.app

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.graphics.Color

/** Palette for the native Main surface; preference changes update all composed routes. */
object NativeColors {
    var preference by mutableStateOf("auto")
    var systemDark by mutableStateOf(false)
    val dark: Boolean get() = preference == "dark" || (preference == "auto" && systemDark)
    val ink: Color get() = RailTheme.inkPrimary
    val muted: Color get() = RailTheme.inkSecondary
    val line: Color get() = RailTheme.outlineSubtle
    val blue: Color get() = RailTheme.accent
    val panel: Color get() = RailTheme.surfaceVariant
    val surface: Color get() = RailTheme.surface
    val background: Color get() = RailTheme.canvas
    val selected: Color get() = RailTheme.accentContainer
    val danger: Color get() = RailTheme.danger
}
