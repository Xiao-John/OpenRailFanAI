package org.openrailfanai.app

import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertTextEquals
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.test.performTextReplacement
import androidx.test.platform.app.InstrumentationRegistry
import java.io.File
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test

class ComposeProviderDiscoveryTest {
    @get:Rule val compose = createComposeRule()

    private fun waitFor(label: String) {
        compose.waitUntil(12_000) { compose.onAllNodesWithText(label, substring = true).fetchSemanticsNodes().isNotEmpty() }
    }

    @Test fun editingDiscoversWithoutSavingOrSendingChatAndAllowsManualRecovery() {
        val context = InstrumentationRegistry.getInstrumentation().targetContext
        val dir = File(context.cacheDir, "model-discovery-${System.nanoTime()}").apply { mkdirs() }
        val repo = MainSettingsRepository(dir, isolated = true)
        val provider = ProviderConfig("fixture", "测试模型服务", "https://first.invalid/v1",
            model = "keep-me", key = "fixture-only", custom = true)
        ModelServer().use { server ->
            try {
                repo.save(listOf(provider), provider.id, rememberKey = false)
                compose.setContent {
                    MainSettingsScreen(repo, server.client, onBack = {}, onCopy = {}, onPaste = { "" },
                        keyError = false, onKeyEdited = {}, onShare = {}, onExport = {}, onOpenUrl = {},
                        onThemeChanged = {})
                }
                compose.onNodeWithTag("provider-edit-fixture").performScrollTo().performClick()
                waitFor("检测到 2 个候选对话模型")
                compose.onNodeWithContentDescription("模型名称 输入框").assertTextEquals("keep-me")
                compose.onNodeWithTag("settings-model-picker").performScrollTo().performClick()
                compose.onNodeWithText("chat-b").assertIsDisplayed().performClick()
                compose.onNodeWithContentDescription("模型名称 输入框").assertTextEquals("chat-b")
                assertEquals(1, server.paths.count { it.startsWith("POST ") })
                server.payload = """{"ok":true,"models":[]}"""
                compose.onNodeWithTag("settings-model-refresh").performScrollTo().performClick()
                waitFor("服务未返回模型")
                compose.onNodeWithContentDescription("模型名称 输入框").performScrollTo().performTextReplacement("manual-model")
                server.payload = """{"ok":true,"models":["another"]}"""
                compose.onNodeWithContentDescription("接口地址 输入框").performScrollTo().performTextReplacement("https://second.invalid/v1")
                waitFor("服务地址已更换")
                assertEquals(2, server.paths.count { it.startsWith("POST ") })
                compose.onNodeWithContentDescription("API Key输入框").performScrollTo().performTextReplacement("new-fixture")
                waitFor("检测到 1 个候选对话模型")
                compose.onNodeWithTag("settings-model-picker").performScrollTo().performClick()
                compose.onNodeWithText("another").assertIsDisplayed()
                compose.onNodeWithText("取消").performClick()
                compose.onNodeWithContentDescription("模型名称 输入框").assertTextEquals("manual-model")
                assertEquals("keep-me", repo.entries().single().model)
                // Other sections also read their local update status when the settings page opens.
                val posts = server.paths.filter { it.startsWith("POST ") }
                assertEquals(3, posts.size)
                assertTrue(posts.all { it.startsWith("POST /api/providers/models ") })
                assertTrue(server.paths.none { it.contains("/api/chat") || it.contains("/providers/test") })
            } finally {
                dir.deleteRecursively()
            }
        }
    }
}
