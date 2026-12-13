package org.openrailfanai.app

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.test.platform.app.InstrumentationRegistry
import org.junit.Assume.assumeTrue
import org.junit.Rule
import org.junit.Test

/** Explicit, opt-in checks against the installed Python backend and included dictionary. */
class RailFeaturesDeviceTest {
    @get:Rule val compose = createAndroidComposeRule<MainComposeActivity>()

    private fun waitFor(tag: String, timeout: Long = 45_000) {
        compose.waitUntil(timeout) { compose.onAllNodesWithTag(tag).fetchSemanticsNodes().isNotEmpty() }
    }

    @Test fun newsCommandRendersLiveHeadlinesInChat() {
        assumeTrue(InstrumentationRegistry.getArguments().getString("liveRailwayQuery") == "true")
        waitFor("main-input-field", 90_000)
        compose.onNodeWithTag("main-new-control").performClick()
        waitFor("chat-welcome")
        compose.onNodeWithTag("main-input-field").performTextReplacement("铁路新闻")
        compose.waitUntil(90_000) {
            compose.onAllNodes(hasTestTag("main-submit-control") and isEnabled()).fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNodeWithTag("main-submit-control").performClick()
        waitFor("assistant-ai-disclaimer")
        compose.onNodeWithTag("rail-news-headline-0").performScrollTo().assertIsDisplayed()
        compose.onNodeWithTag("rail-news-refresh").performScrollTo().assertIsDisplayed()
    }

    @Test fun installedDictionarySupportsRouteComparisonAndStationMatches() {
        assumeTrue(InstrumentationRegistry.getArguments().getString("bundledRouteQuery") == "true")
        // Startup only exposes the workspace after the embedded service passed its health check.
        waitFor("tab-tools", 90_000)
        compose.onNodeWithTag("tab-tools").performClick()
        waitFor("tool-card-rail-route")
        compose.onNodeWithTag("tool-card-rail-route").performScrollTo().performClick()
        compose.onNodeWithTag("rail-route-mode-compare").performClick()
        compose.onNodeWithTag("rail-compare-example").performClick()
        waitFor("rail-compare-option-2")
        compose.onNodeWithTag("rail-comparison-diagram").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("同向共用轨道", substring = true).performScrollTo().assertIsDisplayed()
        compose.onNodeWithTag("route-spots-toggle").performScrollTo().performClick()
        waitFor("route-spots-station-0")
        compose.onAllNodesWithTag("clean-photo-spot-card").onFirst().performScrollTo().assertIsDisplayed()
    }
}
