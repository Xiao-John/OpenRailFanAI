package org.openrailfanai.app

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.selection.toggleable
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicText
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp

/** The master memory switch controls both presentation and effective access. */
@Composable
internal fun AdvancedMemoryOptions(
    memoryEnabled: Boolean,
    busy: Boolean,
    automaticEnabled: Boolean,
    crossSessionEnabled: Boolean,
    onAutomaticChange: (Boolean) -> Unit,
    onCrossSessionChange: (Boolean) -> Unit,
    content: @Composable ColumnScope.() -> Unit = {},
) {
    var expanded by rememberSaveable { mutableStateOf(false) }
    Column(Modifier.fillMaxWidth().alpha(if (memoryEnabled) 1f else .45f), verticalArrangement = Arrangement.spacedBy(10.dp)) {
        Row(
            Modifier.fillMaxWidth().heightIn(min = 52.dp)
                .testTag("advanced-memory-section")
                .clip(RoundedCornerShape(12.dp))
                .semantics { stateDescription = if (expanded) "已展开" else "已收起" }
                .clickable(enabled = memoryEnabled && !busy, role = Role.Button) { expanded = !expanded },
            verticalAlignment = Alignment.CenterVertically,
        ) {
            BasicText("高级记忆（实验性）", Modifier.weight(1f), style = RailTheme.bodyStyle().copy(fontWeight = FontWeight.Medium))
            RailIcon(if (expanded) "chevron-up" else "chevron-down", Modifier.size(20.dp), RailTheme.inkSecondary)
        }
        if (expanded) {
            AdvancedMemorySwitch("自动记忆", "从新消息整理明确偏好、资料和有期限计划；可查看依据并撤销。", automaticEnabled, memoryEnabled && !busy, onAutomaticChange)
            AdvancedMemorySwitch("跨对话访问", "允许模型按需搜索并读取本机已保存的原始对话，相关片段会发送给当前模型服务商。", crossSessionEnabled, memoryEnabled && !busy, onCrossSessionChange)
            content()
        }
        if (!memoryEnabled) BasicText("开启跨对话记忆后可使用高级功能。", style = RailTheme.captionStyle())
    }
}

@Composable
private fun AdvancedMemorySwitch(label: String, description: String, checked: Boolean, enabled: Boolean, onChange: (Boolean) -> Unit) {
    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
        Row(
            Modifier.fillMaxWidth().heightIn(min = 52.dp).clip(RoundedCornerShape(12.dp))
                .toggleable(value = checked, enabled = enabled, role = Role.Switch, onValueChange = onChange),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            BasicText(label, Modifier.weight(1f), style = RailTheme.bodyStyle())
            Spacer(Modifier.width(12.dp))
            SettingsSwitch(checked, enabled, onChange)
        }
        BasicText(description, style = RailTheme.captionStyle())
    }
}
