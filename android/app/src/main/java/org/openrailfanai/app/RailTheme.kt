package org.openrailfanai.app

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicText
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp

/**
 * OpenRailFanAI 2.0 Design System (Daylight Rail / Night Dispatch).
 *
 * Uses calm tonal surfaces, restrained high-speed rail accents, tabular numerals for timetables/fares,
 * and CR 2026 speed-tier badges without harsh 1dp gray grids everywhere.
 */
object RailTheme {
    val dark: Boolean get() = NativeColors.dark

    // ---- Surfaces: layered tonal planes; cards separate by tone + soft shadow, not grids. ----
    val canvas: Color get() = if (dark) Color(0xFF0A0D12) else Color(0xFFF3F4F7)
    val surface: Color get() = if (dark) Color(0xFF131820) else Color(0xFFFFFFFF)
    val surfaceVariant: Color get() = if (dark) Color(0xFF1B212B) else Color(0xFFF0F2F5)
    val surfaceSunken: Color get() = if (dark) Color(0xFF0F131A) else Color(0xFFE9ECF1)
    val surfaceRaised: Color get() = if (dark) Color(0xFF19202A) else Color(0xFFFFFFFF)
    val outlineSubtle: Color get() = if (dark) Color(0xFF232B37) else Color(0xFFE6E9EE)
    val outlineStrong: Color get() = if (dark) Color(0xFF344052) else Color(0xFFD2D8E0)
    val scrim: Color get() = if (dark) Color(0x99000000) else Color(0x66101828)

    // ---- Ink ----
    val inkPrimary: Color get() = if (dark) Color(0xFFEAEFF6) else Color(0xFF0D1321)
    val inkSecondary: Color get() = if (dark) Color(0xFF9BA7B9) else Color(0xFF4E5A6D)
    val inkTertiary: Color get() = if (dark) Color(0xFF6B778A) else Color(0xFF8590A2)
    val onAccent: Color get() = Color.White

    // ---- Brand: CR rail blue, confident but calm. ----
    val accent: Color get() = if (dark) Color(0xFF7398FF) else Color(0xFF2458E6)
    val accentStrong: Color get() = if (dark) Color(0xFF9AB5FF) else Color(0xFF1A44BF)
    val accentFill: Color get() = if (dark) Color(0xFF3F6BF0) else Color(0xFF2458E6)
    val accentContainer: Color get() = if (dark) Color(0xFF18243F) else Color(0xFFE8EEFD)
    val accentOnContainer: Color get() = if (dark) Color(0xFFB7CBFF) else Color(0xFF1A44BF)

    // ---- Signal tones ----
    val positive: Color get() = if (dark) Color(0xFF41CC8F) else Color(0xFF0E8657)
    val positiveContainer: Color get() = if (dark) Color(0xFF11301F) else Color(0xFFE3F5EC)
    val warning: Color get() = if (dark) Color(0xFFF2A64C) else Color(0xFFAD5A00)
    val warningContainer: Color get() = if (dark) Color(0xFF33240F) else Color(0xFFFFF1DE)
    val danger: Color get() = if (dark) Color(0xFFF37474) else Color(0xFFCF3636)
    val dangerContainer: Color get() = if (dark) Color(0xFF3A1A1C) else Color(0xFFFDEBEB)
    val info: Color get() = if (dark) Color(0xFF5CC8DB) else Color(0xFF0B6F82)
    val infoContainer: Color get() = if (dark) Color(0xFF10303A) else Color(0xFFE2F4F7)
    val violet: Color get() = if (dark) Color(0xFFB39BFF) else Color(0xFF6440D8)
    val violetContainer: Color get() = if (dark) Color(0xFF261D45) else Color(0xFFF0EBFE)

    // ---- Shape scale ----
    val cardRadius = 20.dp
    val tileRadius = 14.dp
    val controlRadius = 14.dp
    val badgeRadius = 8.dp
    val composerRadius = 26.dp
    val sheetRadius = 28.dp

    // ---- Spacing scale ----
    val gutter = 16.dp
    val space1 = 4.dp
    val space2 = 8.dp
    val space3 = 12.dp
    val space4 = 16.dp
    val space5 = 20.dp
    val space6 = 24.dp

    /** Ambient shadow tint; dark mode uses hairline outlines instead of shadow. */
    val shadowColor: Color get() = if (dark) Color(0x00000000) else Color(0x1A1B2A4A)

    // ---- Type scale (tabular numerals wherever times/fares/codes align). ----
    fun displayStyle(color: Color = inkPrimary) = TextStyle(
        color = color,
        fontSize = 28.sp,
        lineHeight = 34.sp,
        fontWeight = FontWeight.Bold,
        letterSpacing = (-0.4).sp,
    )

    fun headlineStyle(color: Color = inkPrimary) = TextStyle(
        color = color,
        fontSize = 20.sp,
        lineHeight = 26.sp,
        fontWeight = FontWeight.SemiBold,
        letterSpacing = (-0.2).sp,
    )

    fun heroTimeStyle(color: Color = inkPrimary) = TextStyle(
        color = color,
        fontSize = 24.sp,
        lineHeight = 28.sp,
        fontWeight = FontWeight.Bold,
        letterSpacing = (-0.3).sp,
        fontFeatureSettings = "tnum",
    )

    fun titleStyle(color: Color = inkPrimary) = TextStyle(
        color = color,
        fontSize = 17.sp,
        lineHeight = 23.sp,
        fontWeight = FontWeight.SemiBold,
    )

    fun bodyStyle(color: Color = inkPrimary) = TextStyle(
        color = color,
        fontSize = 15.5.sp,
        lineHeight = 24.sp,
        fontWeight = FontWeight.Normal,
    )

    fun cardBodyStyle(color: Color = inkPrimary) = TextStyle(
        color = color,
        fontSize = 14.sp,
        lineHeight = 20.sp,
        fontWeight = FontWeight.Normal,
    )

    fun labelStyle(color: Color = inkPrimary) = TextStyle(
        color = color,
        fontSize = 13.5.sp,
        lineHeight = 18.sp,
        fontWeight = FontWeight.Medium,
    )

    fun tabularStyle(color: Color = inkPrimary, sizeSp: Float = 14f, weight: FontWeight = FontWeight.Medium) = TextStyle(
        color = color,
        fontSize = sizeSp.sp,
        lineHeight = (sizeSp + 5f).sp,
        fontWeight = weight,
        fontFeatureSettings = "tnum",
    )

    fun captionStyle(color: Color = inkSecondary) = TextStyle(
        color = color,
        fontSize = 12.5.sp,
        lineHeight = 17.sp,
        fontWeight = FontWeight.Normal,
    )

    /** Small uppercase-feeling section label (Chinese stays as-is; Latin gets tracking). */
    fun overlineStyle(color: Color = inkTertiary) = TextStyle(
        color = color,
        fontSize = 12.sp,
        lineHeight = 16.sp,
        fontWeight = FontWeight.SemiBold,
        letterSpacing = 0.6.sp,
    )

    /** Resolves CR 2026 speed-tier badge (background, foreground) from tier key or train code prefix. */
    fun tierColors(tier: String?, trainCode: String? = null): Pair<Color, Color> {
        val normalizedTier = tier?.lowercase()?.trim().orEmpty()
        val prefix = trainCode?.trim()?.uppercase()?.takeWhile { it.isLetter() }.orEmpty()
        return when {
            normalizedTier == "high_speed_x" || (normalizedTier.isEmpty() && prefix == "X") ->
                if (dark) Color(0xFF3D1A1E) to Color(0xFFFF8F8F) else Color(0xFFFDE8E8) to Color(0xFFB3261E)
            normalizedTier == "high_speed_g" || (normalizedTier.isEmpty() && prefix == "G") ->
                if (dark) Color(0xFF18243F) to Color(0xFF8FAEFF) else Color(0xFFE8EEFD) to Color(0xFF1A44BF)
            normalizedTier in setOf("high_speed_t", "high_speed_k") ->
                if (dark) Color(0xFF10303A) to Color(0xFF66D2E4) else Color(0xFFE2F4F7) to Color(0xFF0B6F82)
            normalizedTier in setOf("emu_d", "intercity_c", "suburban_s") ||
                (normalizedTier.isEmpty() && prefix in setOf("D", "C", "S")) ->
                if (dark) Color(0xFF11301F) to Color(0xFF6CD8A0) else Color(0xFFE3F5EC) to Color(0xFF0E7A4F)
            normalizedTier == "tourist_y" || (normalizedTier.isEmpty() && prefix == "Y") ->
                if (dark) Color(0xFF33240F) to Color(0xFFF5BA6A) else Color(0xFFFFF1DE) to Color(0xFF9A5200)
            else ->
                if (dark) Color(0xFF222A36) to Color(0xFFC8D2E0) else Color(0xFFEDF0F4) to Color(0xFF3A4759)
        }
    }

    /** Coarse category for CR 2026 multi-card filtering: high_speed | emu | conventional. */
    fun filterBucket(tier: String?, trainCode: String?): String {
        val t = tier?.lowercase()?.trim().orEmpty()
        if (t.startsWith("high_speed_")) return "high_speed"
        if (t in setOf("emu_d", "intercity_c", "suburban_s")) return "emu"
        if (t.startsWith("conventional_") || t == "tourist_y") return "conventional"
        val prefix = trainCode?.trim()?.uppercase()?.takeWhile { it.isLetter() }.orEmpty()
        return when (prefix) {
            "X", "G" -> "high_speed"
            "D", "C", "S" -> "emu"
            else -> "conventional"
        }
    }
}

/** CR 2026 train code badge with optional reform lineage pill (e.g. V25 [原 K285]). */
@Composable
fun TrainTierBadge(
    trainCode: String,
    trainMeta: TrainMeta? = null,
    requestedOldCode: String? = null,
    modifier: Modifier = Modifier,
) {
    val (bg, fg) = RailTheme.tierColors(trainMeta?.tier, trainCode)
    val oldCode = trainMeta?.reformAlias?.old?.takeIf { it.isNotBlank() && !it.equals(trainCode, ignoreCase = true) }
        ?: requestedOldCode?.takeIf { it.isNotBlank() && !it.equals(trainCode, ignoreCase = true) }
    Row(
        modifier = modifier,
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(6.dp),
    ) {
        Row(
            modifier = Modifier
                .background(bg, RoundedCornerShape(RailTheme.badgeRadius))
                .padding(start = 7.dp, end = 9.dp, top = 3.dp, bottom = 3.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(5.dp),
        ) {
            // Tier stripe: a short vertical bar echoes the livery band on CR EMU noses.
            androidx.compose.foundation.layout.Box(
                Modifier
                    .size(width = 3.dp, height = 13.dp)
                    .background(fg, RoundedCornerShape(2.dp)),
            )
            BasicText(
                text = trainCode,
                style = TextStyle(
                    color = fg,
                    fontSize = 15.sp,
                    lineHeight = 20.sp,
                    fontWeight = FontWeight.Bold,
                    letterSpacing = 0.2.sp,
                    fontFeatureSettings = "tnum",
                ),
            )
        }
        trainMeta?.tierLabel?.takeIf(String::isNotBlank)?.let { label ->
            BasicText(
                text = label,
                style = RailTheme.captionStyle(RailTheme.inkSecondary),
            )
        }
        if (oldCode != null) {
            BasicText(
                text = "原 $oldCode",
                modifier = Modifier
                    .background(RailTheme.surfaceVariant, RoundedCornerShape(999.dp))
                    .padding(horizontal = 8.dp, vertical = 3.dp),
                style = TextStyle(
                    color = RailTheme.inkSecondary,
                    fontSize = 11.5.sp,
                    fontWeight = FontWeight.Medium,
                    fontFeatureSettings = "tnum",
                ),
            )
        }
    }
}
