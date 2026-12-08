package org.openrailfanai.app

import androidx.activity.compose.setContent
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.text.BasicText
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.state.ToggleableState
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.unit.dp
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test

class AdvancedMemoryInteractionTest {
    @get:Rule val compose = createAndroidComposeRule<MainComposeActivity>()

    @Test fun expandedControlsFollowMasterAndRetainChoices() {
        var master by mutableStateOf(true)
        var automatic by mutableStateOf(false)
        var crossSession by mutableStateOf(false)
        var writes = 0
        compose.runOnUiThread { compose.activity.setContent { UsabilityCaptureRoot {
            Column(Modifier.fillMaxSize().background(RailTheme.canvas).padding(20.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                BasicText("个人记忆", style = RailTheme.titleStyle())
                AdvancedMemoryOptions(master, false, automatic, crossSession,
                    { automatic = it; writes++ }, { crossSession = it; writes++ })
            }
        } } }
        compose.onNodeWithText("自动记忆").assertDoesNotExist()
        compose.onNodeWithTag("usability-capture-root").logUsabilityCapture("advanced-memory-collapsed")
        compose.onNodeWithTag("advanced-memory-section").performClick()
        compose.onNodeWithText("自动记忆").assertIsOff().performClick().assertIsOn()
        compose.onNodeWithText("跨对话访问").assertIsOff().performClick().assertIsOn()
        compose.onNodeWithTag("usability-capture-root").logUsabilityCapture("advanced-memory-expanded")
        compose.runOnIdle { master = false }
        compose.onNodeWithTag("advanced-memory-section").assertIsNotEnabled()
        compose.onNodeWithText("自动记忆").assertIsNotEnabled().assertIsOn()
        compose.onNodeWithText("跨对话访问").assertIsNotEnabled().assertIsOn()
        compose.onNodeWithTag("usability-capture-root").logUsabilityCapture("advanced-memory-disabled")
        compose.runOnIdle { master = true }
        compose.onNodeWithText("自动记忆").assertIsEnabled().assertIsOn()
        compose.onNodeWithText("跨对话访问").assertIsEnabled().assertIsOn()
        assertEquals(2, writes)
        assertTrue(compose.onNodeWithText("自动记忆").fetchSemanticsNode().boundsInRoot.height >= 44)
    }

    @Test fun nativeMemoryPagePersistsSubswitchesAndDisablesThemWithMaster() {
        compose.waitUntil(30_000) { compose.onAllNodesWithContentDescription("打开侧栏").fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithContentDescription("打开侧栏").performClick()
        compose.onNodeWithText("记忆", useUnmergedTree = false).performClick()
        compose.waitUntil(30_000) { compose.onAllNodesWithText("启用跨对话记忆").fetchSemanticsNodes().isNotEmpty() }
        val master = compose.onNodeWithText("启用跨对话记忆")
        master.performScrollTo()
        if (master.fetchSemanticsNode().config[SemanticsProperties.ToggleableState] == ToggleableState.On) {
            master.performClick()
            compose.waitUntil(10_000) { compose.onAllNodesWithText("已关闭，后续对话", substring = true).fetchSemanticsNodes().isNotEmpty() }
        }
        master.performScrollTo().assertIsOff()
        compose.onNodeWithTag("advanced-memory-section").performScrollTo().assertIsNotEnabled()
        master.performScrollTo().performClick()
        compose.waitUntil(10_000) { !compose.onNodeWithTag("advanced-memory-section").fetchSemanticsNode().config.contains(androidx.compose.ui.semantics.SemanticsProperties.Disabled) }
        compose.onNodeWithTag("advanced-memory-section").performScrollTo().performClick()
        val automatic = compose.onNodeWithText("自动记忆").performScrollTo()
        if (automatic.fetchSemanticsNode().config[SemanticsProperties.ToggleableState] == ToggleableState.On) {
            automatic.performClick()
            compose.waitUntil(10_000) { compose.onAllNodesWithText("已关闭自动记忆。", substring = true).fetchSemanticsNodes().isNotEmpty() }
        }
        automatic.performClick()
        compose.waitUntil(10_000) { compose.onAllNodesWithText("已开启自动记忆", substring = true).fetchSemanticsNodes().isNotEmpty() }
        val cross = compose.onNodeWithText("跨对话访问").performScrollTo()
        if (cross.fetchSemanticsNode().config[SemanticsProperties.ToggleableState] == ToggleableState.On) {
            cross.performClick()
            compose.waitUntil(10_000) { compose.onAllNodesWithText("已关闭跨对话访问。", substring = true).fetchSemanticsNodes().isNotEmpty() }
        }
        cross.performClick()
        compose.waitUntil(10_000) { compose.onAllNodesWithText("已开启跨对话访问", substring = true).fetchSemanticsNodes().isNotEmpty() }
        master.performScrollTo().performClick()
        compose.waitUntil(10_000) { compose.onAllNodesWithText("已关闭，后续对话", substring = true).fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithTag("advanced-memory-section").performScrollTo().assertIsNotEnabled()
        compose.onNodeWithText("自动记忆").assertIsNotEnabled().assertIsOn()
        compose.onNodeWithText("跨对话访问").assertIsNotEnabled().assertIsOn()
    }
}
