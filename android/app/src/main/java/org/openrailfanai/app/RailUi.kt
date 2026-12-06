package org.openrailfanai.app

import androidx.compose.animation.animateColorAsState
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.animation.core.tween
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.interaction.collectIsPressedAsState
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.RowScope
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicText
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.shadow
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Shape
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.role
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.selected
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp

/**
 * OpenRailFanAI 2.0 "Signal" component kit.
 *
 * One shared vocabulary for every screen: tonal cards with a soft shadow (hairline in dark mode),
 * tinted icon tiles, pill chips, a single button family, and consistent headers. All interactive
 * pieces keep a ≥44dp touch target and clip before clickable, per docs/ui-design-boundaries.md.
 */

enum class RailTone { NEUTRAL, ACCENT, POSITIVE, WARNING, DANGER, INFO, VIOLET }

/** (container, content) for a semantic tone. */
fun RailTone.colors(): Pair<Color, Color> = when (this) {
    RailTone.NEUTRAL -> RailTheme.surfaceVariant to RailTheme.inkSecondary
    RailTone.ACCENT -> RailTheme.accentContainer to RailTheme.accentOnContainer
    RailTone.POSITIVE -> RailTheme.positiveContainer to RailTheme.positive
    RailTone.WARNING -> RailTheme.warningContainer to RailTheme.warning
    RailTone.DANGER -> RailTheme.dangerContainer to RailTheme.danger
    RailTone.INFO -> RailTheme.infoContainer to RailTheme.info
    RailTone.VIOLET -> RailTheme.violetContainer to RailTheme.violet
}

/** Soft elevation in light mode; hairline outline in dark mode where shadows disappear. */
fun Modifier.railElevation(shape: Shape, level: Int = 1): Modifier {
    val elevation = when (level) { 0 -> 0.dp; 1 -> 2.dp; 2 -> 8.dp; else -> 16.dp }
    return if (RailTheme.dark || level == 0) {
        this.border(0.75.dp, RailTheme.outlineSubtle, shape)
    } else {
        this.shadow(elevation, shape, clip = false, ambientColor = RailTheme.shadowColor, spotColor = RailTheme.shadowColor)
    }
}

/** Short press feedback (scale 0.97) — finite, no looping motion. */
@Composable
fun Modifier.railPressScale(interaction: MutableInteractionSource): Modifier {
    val pressed by interaction.collectIsPressedAsState()
    val scale by animateFloatAsState(if (pressed) 0.97f else 1f, tween(110), label = "press-scale")
    return graphicsLayer { scaleX = scale; scaleY = scale }
}

/** Base card: tonal surface + soft elevation. Optional click with press feedback. */
@Composable
fun RailCard(
    modifier: Modifier = Modifier,
    onClick: (() -> Unit)? = null,
    color: Color = RailTheme.surface,
    shape: Shape = RoundedCornerShape(RailTheme.cardRadius),
    elevation: Int = 1,
    contentPadding: PaddingValues = PaddingValues(16.dp),
    tag: String? = null,
    content: @Composable ColumnScope.() -> Unit,
) {
    val interaction = remember { MutableInteractionSource() }
    var m = modifier
    if (onClick != null) m = m.railPressScale(interaction)
    m = m.railElevation(shape, elevation).clip(shape).background(color)
    if (onClick != null) m = m.clickable(interactionSource = interaction, indication = null, role = Role.Button, onClick = onClick)
    if (tag != null) m = m.testTag(tag)
    Column(m.padding(contentPadding), content = content)
}

/** Rounded-square tinted tile holding an icon. */
@Composable
fun RailIconTile(
    icon: String,
    modifier: Modifier = Modifier,
    tone: RailTone = RailTone.ACCENT,
    size: Dp = 40.dp,
    iconSize: Dp = 20.dp,
    radius: Dp = RailTheme.tileRadius * (size.value / 44f),
) {
    val (bg, fg) = tone.colors()
    Box(
        modifier.size(size).clip(RoundedCornerShape(radius)).background(bg),
        contentAlignment = Alignment.Center,
    ) { RailIcon(icon, Modifier.size(iconSize), fg) }
}

/** Card header: icon tile + title/subtitle + optional trailing slot. */
@Composable
fun RailCardHeader(
    title: String,
    modifier: Modifier = Modifier,
    icon: String? = null,
    tone: RailTone = RailTone.ACCENT,
    subtitle: String? = null,
    trailing: (@Composable RowScope.() -> Unit)? = null,
) {
    Row(modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
        if (icon != null) RailIconTile(icon, tone = tone, size = 36.dp, iconSize = 18.dp)
        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
            BasicText(title, maxLines = 1, overflow = TextOverflow.Ellipsis, style = RailTheme.titleStyle())
            if (!subtitle.isNullOrBlank()) BasicText(subtitle, maxLines = 2, overflow = TextOverflow.Ellipsis, style = RailTheme.captionStyle())
        }
        trailing?.invoke(this)
    }
}

/** Section label above a group, with optional trailing text action. */
@Composable
fun RailSectionHeader(
    title: String,
    modifier: Modifier = Modifier,
    actionLabel: String? = null,
    onAction: (() -> Unit)? = null,
) {
    Row(modifier.fillMaxWidth().heightIn(min = 32.dp), verticalAlignment = Alignment.CenterVertically) {
        BasicText(title, Modifier.weight(1f), style = RailTheme.overlineStyle())
        if (actionLabel != null && onAction != null) {
            Box(
                Modifier.heightIn(min = 44.dp).clip(RoundedCornerShape(10.dp)).clickable(role = Role.Button, onClick = onAction)
                    .padding(horizontal = 8.dp),
                contentAlignment = Alignment.Center,
            ) { BasicText(actionLabel, style = RailTheme.labelStyle(RailTheme.accent)) }
        }
    }
}

/** Large page title used at the top of workspace tabs. */
@Composable
fun RailLargeTitle(title: String, modifier: Modifier = Modifier, subtitle: String? = null, trailing: (@Composable RowScope.() -> Unit)? = null) {
    Row(modifier.fillMaxWidth().padding(top = 8.dp, bottom = 4.dp), verticalAlignment = Alignment.CenterVertically) {
        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(4.dp)) {
            BasicText(title, style = RailTheme.displayStyle())
            if (!subtitle.isNullOrBlank()) BasicText(subtitle, style = RailTheme.cardBodyStyle(RailTheme.inkSecondary))
        }
        trailing?.invoke(this)
    }
}

/** Compact 56dp top bar for pushed sub-pages. */
@Composable
fun RailTopBar(
    title: String,
    modifier: Modifier = Modifier,
    subtitle: String? = null,
    onBack: (() -> Unit)? = null,
    backTag: String? = null,
    actions: (@Composable RowScope.() -> Unit)? = null,
) {
    Row(modifier.fillMaxWidth().heightIn(min = 56.dp), verticalAlignment = Alignment.CenterVertically) {
        if (onBack != null) RailIconButton("back", "返回", onBack, tag = backTag)
        Column(Modifier.weight(1f).padding(start = if (onBack != null) 4.dp else 0.dp), verticalArrangement = Arrangement.spacedBy(1.dp)) {
            BasicText(title, maxLines = 1, overflow = TextOverflow.Ellipsis, style = RailTheme.titleStyle().copy(fontWeight = FontWeight.Bold))
            if (!subtitle.isNullOrBlank()) BasicText(subtitle, maxLines = 1, overflow = TextOverflow.Ellipsis, style = RailTheme.captionStyle())
        }
        actions?.invoke(this)
    }
}

/** 44dp circular icon button; optional tonal container. */
@Composable
fun RailIconButton(
    icon: String,
    contentDescription: String,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
    tint: Color = RailTheme.inkPrimary,
    container: Color? = null,
    enabled: Boolean = true,
    size: Dp = 44.dp,
    iconSize: Dp = 22.dp,
    tag: String? = null,
) {
    var m = modifier.size(size).clip(CircleShape)
    if (container != null) m = m.background(container)
    m = m.clickable(enabled = enabled, role = Role.Button, onClick = onClick)
        .semantics { this.contentDescription = contentDescription; role = Role.Button }
    if (tag != null) m = m.testTag(tag)
    Box(m, contentAlignment = Alignment.Center) {
        RailIcon(icon, Modifier.size(iconSize), if (enabled) tint else RailTheme.inkTertiary)
    }
}

enum class RailButtonStyle { PRIMARY, TONAL, OUTLINE, GHOST, DANGER }

/** Single button family. PRIMARY = filled accent; TONAL = accent container; GHOST = text-only. */
@Composable
fun RailButton(
    label: String,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
    style: RailButtonStyle = RailButtonStyle.PRIMARY,
    icon: String? = null,
    enabled: Boolean = true,
    compact: Boolean = false,
    tag: String? = null,
) {
    val (bg, fg) = when (style) {
        RailButtonStyle.PRIMARY -> RailTheme.accentFill to RailTheme.onAccent
        RailButtonStyle.TONAL -> RailTheme.accentContainer to RailTheme.accentOnContainer
        RailButtonStyle.OUTLINE -> Color.Transparent to RailTheme.inkPrimary
        RailButtonStyle.GHOST -> Color.Transparent to RailTheme.accent
        RailButtonStyle.DANGER -> RailTheme.dangerContainer to RailTheme.danger
    }
    val shape = RoundedCornerShape(if (compact) 12.dp else RailTheme.controlRadius)
    val interaction = remember { MutableInteractionSource() }
    val alpha = if (enabled) 1f else 0.42f
    var m = modifier.heightIn(min = if (compact) 44.dp else 48.dp).railPressScale(interaction).clip(shape).background(bg.copy(alpha = bg.alpha * alpha))
    if (style == RailButtonStyle.OUTLINE) m = m.border(1.dp, RailTheme.outlineStrong, shape)
    m = m.clickable(interactionSource = interaction, indication = null, enabled = enabled, role = Role.Button, onClick = onClick)
    if (tag != null) m = m.testTag(tag)
    Row(
        m.padding(horizontal = if (compact) 14.dp else 18.dp, vertical = 10.dp),
        horizontalArrangement = Arrangement.spacedBy(8.dp, Alignment.CenterHorizontally),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        if (icon != null) RailIcon(icon, Modifier.size(if (compact) 16.dp else 18.dp), fg.copy(alpha = alpha))
        BasicText(label, maxLines = 1, overflow = TextOverflow.Ellipsis,
            style = RailTheme.labelStyle(fg.copy(alpha = alpha)).copy(fontWeight = FontWeight.SemiBold))
    }
}

/**
 * Pill chip. Visual pill is 34dp tall, but the touch target is 44dp (outer box) per boundaries.
 */
@Composable
fun RailChip(
    label: String,
    selected: Boolean,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
    icon: String? = null,
    enabled: Boolean = true,
    tag: String? = null,
) {
    val bg by animateColorAsState(if (selected) RailTheme.inkPrimary else RailTheme.surfaceVariant, tween(140), label = "chip-bg")
    val fg = if (selected) RailTheme.surface else RailTheme.inkSecondary
    val interaction = remember { MutableInteractionSource() }
    var outer = modifier.heightIn(min = 44.dp)
        .clip(RoundedCornerShape(22.dp))
        .clickable(interactionSource = interaction, indication = null, enabled = enabled, role = Role.Tab, onClick = onClick)
        .semantics { this.selected = selected }
    if (tag != null) outer = outer.testTag(tag)
    Box(outer, contentAlignment = Alignment.Center) {
        Row(
            Modifier.railPressScale(interaction).height(34.dp).clip(RoundedCornerShape(17.dp)).background(bg)
                .padding(horizontal = 14.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            if (icon != null) RailIcon(icon, Modifier.size(15.dp), fg)
            BasicText(label, maxLines = 1, style = RailTheme.labelStyle(fg).copy(fontWeight = if (selected) FontWeight.SemiBold else FontWeight.Medium))
        }
    }
}

/** Non-interactive status pill with semantic tone. */
@Composable
fun RailStatusPill(text: String, modifier: Modifier = Modifier, tone: RailTone = RailTone.NEUTRAL, icon: String? = null, dot: Boolean = false) {
    val (bg, fg) = tone.colors()
    Row(
        modifier.clip(RoundedCornerShape(999.dp)).background(bg).padding(horizontal = 9.dp, vertical = 4.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(5.dp),
    ) {
        if (dot) Box(Modifier.size(6.dp).clip(CircleShape).background(fg))
        if (icon != null) RailIcon(icon, Modifier.size(13.dp), fg)
        BasicText(text, maxLines = 1, style = RailTheme.captionStyle(fg).copy(fontWeight = FontWeight.Medium))
    }
}

/** Hairline divider. */
@Composable
fun RailDivider(modifier: Modifier = Modifier, inset: Dp = 0.dp) {
    Box(modifier.fillMaxWidth().padding(start = inset).height(0.75.dp).background(RailTheme.outlineSubtle))
}

/** 52dp filled search/text field with leading icon and optional trailing slot. */
@Composable
fun RailTextField(
    value: String,
    onValueChange: (String) -> Unit,
    placeholder: String,
    modifier: Modifier = Modifier,
    leadingIcon: String? = "search",
    singleLine: Boolean = true,
    keyboardOptions: KeyboardOptions = KeyboardOptions.Default,
    keyboardActions: KeyboardActions = KeyboardActions.Default,
    contentDescription: String = placeholder,
    tag: String? = null,
    trailing: (@Composable RowScope.() -> Unit)? = null,
) {
    val shape = RoundedCornerShape(RailTheme.controlRadius)
    Row(
        modifier.fillMaxWidth().heightIn(min = 52.dp).clip(shape).background(RailTheme.surfaceVariant)
            .padding(start = if (leadingIcon != null) 14.dp else 16.dp, end = 4.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        if (leadingIcon != null) RailIcon(leadingIcon, Modifier.size(18.dp), RailTheme.inkTertiary)
        var fieldModifier = Modifier.weight(1f).padding(vertical = 14.dp).semantics { this.contentDescription = contentDescription }
        if (tag != null) fieldModifier = fieldModifier.testTag(tag)
        BasicTextField(
            value = value,
            onValueChange = onValueChange,
            singleLine = singleLine,
            textStyle = RailTheme.bodyStyle().copy(lineHeight = RailTheme.bodyStyle().fontSize * 1.3f),
            cursorBrush = SolidColor(RailTheme.accent),
            keyboardOptions = keyboardOptions,
            keyboardActions = keyboardActions,
            modifier = fieldModifier,
            decorationBox = { inner ->
                Box {
                    if (value.isEmpty()) BasicText(placeholder, maxLines = 1, overflow = TextOverflow.Ellipsis, style = RailTheme.bodyStyle(RailTheme.inkTertiary))
                    inner()
                }
            },
        )
        trailing?.invoke(this)
    }
}

/** 56dp list row: icon tile + title/subtitle + trailing (defaults to chevron when clickable). */
@Composable
fun RailListRow(
    title: String,
    modifier: Modifier = Modifier,
    icon: String? = null,
    tone: RailTone = RailTone.NEUTRAL,
    subtitle: String? = null,
    onClick: (() -> Unit)? = null,
    tag: String? = null,
    trailing: (@Composable RowScope.() -> Unit)? = null,
) {
    var m = modifier.fillMaxWidth().heightIn(min = 56.dp).clip(RoundedCornerShape(14.dp))
    if (onClick != null) m = m.clickable(role = Role.Button, onClick = onClick)
    if (tag != null) m = m.testTag(tag)
    Row(m.padding(horizontal = 12.dp, vertical = 8.dp), verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
        if (icon != null) RailIconTile(icon, tone = tone, size = 36.dp, iconSize = 18.dp)
        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
            BasicText(title, maxLines = 1, overflow = TextOverflow.Ellipsis, style = RailTheme.bodyStyle().copy(fontWeight = FontWeight.Medium, lineHeight = RailTheme.bodyStyle().fontSize * 1.35f))
            if (!subtitle.isNullOrBlank()) BasicText(subtitle, maxLines = 1, overflow = TextOverflow.Ellipsis, style = RailTheme.captionStyle())
        }
        when {
            trailing != null -> trailing()
            onClick != null -> RailIcon("chevron", Modifier.size(18.dp), RailTheme.inkTertiary)
        }
    }
}

/** Centered empty / error state with icon tile, copy and optional action. */
@Composable
fun RailEmptyState(
    icon: String,
    title: String,
    modifier: Modifier = Modifier,
    body: String? = null,
    tone: RailTone = RailTone.NEUTRAL,
    actionLabel: String? = null,
    onAction: (() -> Unit)? = null,
) {
    Column(
        modifier.fillMaxWidth().padding(vertical = 28.dp, horizontal = 16.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        RailIconTile(icon, tone = tone, size = 52.dp, iconSize = 24.dp)
        BasicText(title, style = RailTheme.titleStyle())
        if (!body.isNullOrBlank()) BasicText(body, style = RailTheme.cardBodyStyle(RailTheme.inkSecondary).copy(textAlign = androidx.compose.ui.text.style.TextAlign.Center))
        if (actionLabel != null && onAction != null) RailButton(actionLabel, onAction, Modifier.widthIn(min = 120.dp).padding(top = 4.dp), style = RailButtonStyle.TONAL, compact = true)
    }
}

/** Key/value stat block used in summaries (e.g. 运转本 trips / mileage). */
@Composable
fun RailStat(value: String, label: String, modifier: Modifier = Modifier, valueColor: Color = RailTheme.inkPrimary) {
    Column(modifier, verticalArrangement = Arrangement.spacedBy(2.dp)) {
        BasicText(value, maxLines = 1, style = RailTheme.heroTimeStyle(valueColor).copy(fontSize = androidx.compose.ui.unit.TextUnit(22f, androidx.compose.ui.unit.TextUnitType.Sp)))
        BasicText(label, maxLines = 1, style = RailTheme.captionStyle())
    }
}
