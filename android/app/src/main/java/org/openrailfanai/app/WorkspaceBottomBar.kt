package org.openrailfanai.app

import androidx.compose.animation.animateColorAsState
import androidx.compose.animation.core.tween
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicText
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.role
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.selected
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp

internal enum class WorkspaceTab(val label: String, val icon: String, val tag: String) {
    CHAT("对话", "chat", "tab-chat"),
    TOOLS("工具", "grid", "tab-tools"),
    RAILLOG("运转本", "book", "tab-raillog"),
}

/**
 * Bottom workspace navigation: icon over label, with a soft pill indicator behind the active icon.
 * The bar itself draws only its own surface; the caller consumes the system safe area once.
 */
@Composable
internal fun WorkspaceBottomBar(
    selected: WorkspaceTab,
    onSelect: (WorkspaceTab) -> Unit,
    modifier: Modifier = Modifier,
) {
    Column(
        modifier = modifier
            .fillMaxWidth()
            .background(RailTheme.surface)
            .testTag("workspace-bottom-bar"),
    ) {
        Box(
            Modifier
                .fillMaxWidth()
                .height(0.75.dp)
                .background(RailTheme.outlineSubtle),
        )
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .padding(horizontal = 8.dp, vertical = 4.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            WorkspaceTab.entries.forEach { tab ->
                val active = tab == selected
                val indicator by animateColorAsState(
                    if (active) RailTheme.accentContainer else RailTheme.accentContainer.copy(alpha = 0f),
                    tween(160), label = "tab-indicator",
                )
                val tint = if (active) RailTheme.accentOnContainer else RailTheme.inkTertiary
                Column(
                    modifier = Modifier
                        .weight(1f)
                        .heightIn(min = 56.dp)
                        .clip(RoundedCornerShape(16.dp))
                        .clickable(role = Role.Tab) { onSelect(tab) }
                        .semantics {
                            contentDescription = tab.label
                            role = Role.Tab
                            this.selected = active
                        }
                        .testTag(tab.tag)
                        .padding(vertical = 6.dp),
                    horizontalAlignment = Alignment.CenterHorizontally,
                    verticalArrangement = Arrangement.spacedBy(3.dp, Alignment.CenterVertically),
                ) {
                    Box(
                        Modifier
                            .size(width = 56.dp, height = 30.dp)
                            .clip(RoundedCornerShape(15.dp))
                            .background(indicator),
                        contentAlignment = Alignment.Center,
                    ) {
                        RailIcon(name = tab.icon, modifier = Modifier.size(22.dp), tint = tint)
                    }
                    BasicText(
                        text = tab.label,
                        style = TextStyle(
                            color = if (active) RailTheme.inkPrimary else RailTheme.inkTertiary,
                            fontSize = 12.sp,
                            lineHeight = 15.sp,
                            fontWeight = if (active) FontWeight.SemiBold else FontWeight.Medium,
                        ),
                    )
                }
            }
        }
    }
}
