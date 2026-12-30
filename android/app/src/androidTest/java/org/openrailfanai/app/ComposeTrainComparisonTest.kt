package org.openrailfanai.app

import android.graphics.Bitmap
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.asAndroidBitmap
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.unit.dp
import androidx.test.platform.app.InstrumentationRegistry
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test

class ComposeTrainComparisonTest {
    @get:Rule val compose = createComposeRule()
    private var ticket: JSONObject? = null
    private var question = ""

    // Same rows and component order as a live model reply with local GTFS.
    private fun fixture(name: String = "comparison-timeline.json"): JSONObject {
        val context = InstrumentationRegistry.getInstrumentation().context
        return context.assets.open(name).bufferedReader().use { JSONObject(it.readText()) }
    }

    private fun show(card: JSONObject) {
        val display = DisplayResultParser.parseSingle(card) as TrainComparisonDisplay
        compose.setContent {
            Column(Modifier.fillMaxSize().background(RailTheme.canvas).verticalScroll(rememberScrollState()).padding(12.dp)) {
                TrainComparisonCard(display.value, Modifier.fillMaxWidth(),
                    { action, _, _ -> ticket = action }, { question = it })
            }
        }
        compose.waitForIdle()
    }

    private fun tap(tag: String) = compose.onNodeWithTag(tag).performScrollTo().performClick()

    @Test fun timelineFiltersSortAndPassExactSelectedTrainToNextAction() {
        show(fixture())
        compose.onNodeWithTag("compare-count").assertTextEquals("3/4 趟")
        compose.onNodeWithTag("compare-timeline-G1").assertDoesNotExist()
        compose.onNodeWithTag("compare-after-value").assertTextEquals("12:00")
        capture("comparison.png")
        tap("compare-sort-duration")
        compose.onNodeWithTag("compare-current").assertTextContains("G11", substring = true)
        tap("compare-timeline-G9")
        tap("compare-ask")
        assertTrue(question, question.contains("G9") && question.contains("12:00") && question.contains("按用时"))
        tap("compare-tickets")
        assertEquals("G9", ticket?.getString("train"))
        assertEquals("南京南", ticket?.getString("from_station"))
        assertEquals("上海虹桥", ticket?.getString("to_station"))
        assertEquals("2026-12-29", ticket?.getString("date"))
        tap("compare-clear")
        compose.onNodeWithTag("compare-count").assertTextEquals("4/4 趟")
        compose.onNodeWithTag("compare-after").performScrollTo().performTouchInput {
            swipe(center, Offset(width - 1f, center.y), 350)
        }
        compose.onNodeWithTag("compare-count").assertTextEquals("0/4 趟")
        compose.onNodeWithTag("compare-tickets").assertDoesNotExist()
        tap("compare-clear")
        compose.onNodeWithTag("compare-count").assertTextEquals("4/4 趟")
    }

    @Test fun differentModelLayoutOmitsUnrequestedViewsAndRestoresOrdering() {
        val card = fixture().put("layout", JSONArray("""[["stops"],["sort"],["table"],["actions"]]"""))
            .put("sort", "stops").removeAfter()
        show(card)
        compose.onNodeWithTag("compare-timeline").assertDoesNotExist()
        compose.onNodeWithTag("compare-after").assertDoesNotExist()
        val first = compose.onNodeWithTag("compare-stops-G1").fetchSemanticsNode().boundsInRoot.top
        val next = compose.onNodeWithTag("compare-table-G1").fetchSemanticsNode().boundsInRoot.top
        assertTrue(first < next)
        tap("compare-stops-G11")
        tap("compare-ask")
        assertTrue(question, "G11" in question && "按停站" in question && "最早" !in question)
    }

    @Test fun savedArrivalFilterStaysInlineAndPassesSelectionToComposer() {
        val intro = "要在 14:00 前到上海虹桥，G1 和 G7 都符合。\n"
        val card = fixture("comparison-arrival.json").put("answer_offset_utf16", intro.length)
        val meta = JSONObject().put("displayResults", JSONArray().put(card))
        val message = StoredMessage("assistant", intro + "\n想在北京多留一会儿，选 **G7**。它比 G1 晚出发 2 小时 30 分钟。", meta)
        compose.setContent {
            UsabilityCaptureRoot {
                MainChatScreen(status = "完成", connected = true, chatState = ChatUiState(), messages = listOf(message),
                    input = "", onInputChange = {}, onOpenHistory = {}, onNewConversation = {}, onSubmit = {},
                    onStop = {}, onReadingChange = {}, onAction = { _, _, _ -> }, onRetry = {}, onSettings = {},
                    onFollowup = { question = it }, applySystemInsets = false, autoScrollToLatest = false)
            }
        }
        compose.onNodeWithTag("compare-before-value").assertTextEquals("14:00")
        compose.onNodeWithTag("compare-count").assertTextEquals("2/4 趟")
        compose.onNodeWithTag("compare-table-G9").assertDoesNotExist()
        compose.onAllNodesWithTag("main-assistant-avatar").assertCountEquals(1)
        val tableTop = compose.onNodeWithTag("compare-table").fetchSemanticsNode().boundsInRoot.top
        fun top(text: String) = compose.onNodeWithText(text, substring = true).fetchSemanticsNode().boundsInRoot.top
        assertTrue(top("都符合") < tableTop && tableTop < top("多留一会儿"))
        tap("compare-table-G7")
        capture("comparison-chat.png")
        tap("compare-ask")
        assertTrue(question, "G7" in question && "最晚 14:00 到达" in question && "北京南" in question)
    }

    private fun capture(name: String) {
        if (InstrumentationRegistry.getArguments().getString("captureComparison") != "1") return
        val bitmap = compose.onRoot().captureToImage().asAndroidBitmap()
        InstrumentationRegistry.getInstrumentation().targetContext.openFileOutput(name, 0).use {
            bitmap.compress(Bitmap.CompressFormat.PNG, 100, it)
        }
    }

    private fun JSONObject.removeAfter() = apply { remove("after") }
}
