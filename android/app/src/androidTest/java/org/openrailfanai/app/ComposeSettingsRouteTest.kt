package org.openrailfanai.app

import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onAllNodesWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.test.ext.junit.runners.AndroidJUnit4
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith

@RunWith(AndroidJUnit4::class)
class ComposeSettingsRouteTest {
    @get:Rule val compose = createAndroidComposeRule<MainComposeActivity>()

    @Test fun settingsRouteLoadsFromNativeChatScreen() {
        compose.waitUntil(60_000) {
            compose.onAllNodesWithContentDescription("打开侧栏").fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNodeWithContentDescription("打开侧栏").performClick()
        compose.onNodeWithText("设置").performClick()
        compose.waitUntil(30_000) {
            compose.onAllNodesWithText("模型服务").fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNodeWithText("模型服务").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("外观").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("关于").performScrollTo().assertIsDisplayed()
    }
}
