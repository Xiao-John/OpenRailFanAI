package org.openrailfanai.app

import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.height
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.createComposeRule
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import java.net.URLDecoder

class ComposeRailNewsTest {
    @get:Rule val compose = createComposeRule()

    private fun fixture(channel: String = "all", status: String = "success") = JSONObject()
        .put("kind", "rail_news").put("schema_version", 2).put("status", status).put("channel", channel)
        .put("total", 6).put("keyword", "成都")
        .put("feeds", JSONArray().put(JSONObject().put("source", "铁路12306").put("state", "stale")
            .put("fetched_at", "2026-12-11T22:03:00+00:00").put("url", "https://www.12306.cn/mormhweb/zxdt/index_zxdt.html")))
        .put("items", JSONArray().also { rows ->
            if (status in setOf("success", "partial")) repeat(6) { i ->
                rows.put(JSONObject().put("title", if (i == 0) "成都局关于加开旅客列车的公告" else "成都局列车运行调整（$i）")
                    .put("published_at", "2026-12-12").put("source", "铁路12306").put("topic", "公告")
                    .put("url", "https://www.12306.cn/mormhweb/zxdt_news/202612/t20261212_$i.html"))
            }
        })

    @Test fun standaloneCommandsAndBoundedCards() {
        assertEquals("rail_news", railNewsAction(" 铁路新闻 ")!!.getString("kind"))
        assertEquals("成都", railNewsAction("铁路新闻：成都")!!.getString("keyword"))
        assertNull(railNewsAction("铁路新闻解读"))
        assertNull(railNewsAction("铁路新闻：\n成都"))
        val card = fixture().put("limit", 6)
        card.getJSONArray("items").put(JSONObject().put("title", "无效标题").put("url", "https://example.org/story"))
        val parsed = DisplayResultParser.parseArray(JSONArray().put(card)).single() as RailNewsDisplay
        assertEquals(6, parsed.value.items.size)
        assertTrue(parsed.value.refreshAction().getBoolean("refresh"))
        assertEquals(6, parsed.value.refreshAction().getInt("limit"))
        assertEquals(10, RailNewsResult.parse(fixture().put("limit", 21)).refreshAction().getInt("limit"))
        assertEquals(5, parsed.value.followUpContext().payload!!.getJSONArray("items").length())
        compose.setContent { UsabilityCaptureRoot { RailNewsCard(parsed.value) } }
        compose.onNodeWithText("成都局列车运行调整（5）").assertDoesNotExist()
        compose.onNodeWithTag("rail-news-toggle").performClick()
        compose.onNodeWithText("成都局列车运行调整（5）").assertExists()
        compose.onNodeWithText("缓存于 12-12 06:03", substring = true).assertExists()
    }

    @Test fun immediateFollowUpKeepsTheDisplayedOrderAndOriginalUrls() {
        val cards = JSONArray().put(fixture())
        val text = railNewsHistory("共 6 条", cards)
        assertTrue(text.contains("正文待核实"))
        assertTrue(text.contains("6. 2026-12-12 · 铁路12306"))
        assertTrue(text.indexOf("关于加开") < text.indexOf("调整（1）"))
        assertTrue(text.endsWith("t20261212_5.html"))
        assertEquals("无结果", railNewsHistory("无结果", JSONArray().put(fixture(status = "empty"))))
        val big = "字".repeat(15_999)
        assertEquals(big, railNewsHistory(big, cards))
    }

    @Test fun openingStoredNewsWhileViewportShrinksKeepsTheLastReplyInView() {
        val height = mutableStateOf(640.dp)
        val messages = List(3) {
            listOf(StoredMessage("user", "铁路新闻", null),
                StoredMessage("assistant", "列表已更新", JSONObject()
                    .put("displayResults", JSONArray().put(fixture()))))
        }.flatten()
        compose.setContent {
            Box(Modifier.height(height.value)) {
                MainChatScreen("", true, ChatUiState(), messages, "", {}, {}, null, {}, {}, {}, {},
                    { _, _, _ -> }, {}, {}, applySystemInsets = false)
            }
        }
        for (size in listOf(640, 390, 330, 460, 640)) {
            compose.runOnIdle { height.value = size.dp }
            compose.onNodeWithTag("assistant-ai-disclaimer").assertIsDisplayed()
            compose.onNodeWithTag("return-to-bottom").assertDoesNotExist()
        }
    }

    @Test fun newsToolLoadsFiltersRefreshesAndHandsOffToChat() {
        var context: UiContextPayload? = null
        WorkbenchFixture { path, _ ->
            val channel = if ("channel=notice" in path) "notice" else "all"
            JSONObject().put("cards", JSONArray().put(fixture(channel, "partial"))).toString()
        }.use { fixture ->
            compose.setContent { UsabilityCaptureRoot {
                ToolsWorkbenchScreen(fixture.url, {}, { _, ctx -> context = ctx }, {}, {}, applySystemInsets = false,
                    onSettings = {}, onCardAction = { _, _, _ -> })
            } }
            compose.onNodeWithTag("tool-card-rail-news").performScrollTo().performClick()
            fun awaitCard(count: Int) {
                compose.waitUntil(8_000) { fixture.requests.size >= count &&
                    compose.onAllNodesWithTag("rail-news-headline-0").fetchSemanticsNodes().isNotEmpty() }
            }
            awaitCard(1)
            assertTrue(fixture.requests.single().startsWith("GET /api/rail-news?channel=all"))
            compose.onNodeWithTag("rail-news-keyword").performTextInput("成都")
            compose.onNodeWithTag("rail-news-notice").performClick()
            awaitCard(2)
            assertTrue(URLDecoder.decode(fixture.requests.last(), "UTF-8").contains("keyword=成都"))
            assertTrue(fixture.requests.last().contains("channel=notice"))
            compose.onNodeWithTag("rail-news-refresh").performClick()
            awaitCard(3)
            assertTrue(fixture.requests.last().contains("refresh=true"))
            compose.onNodeWithText("成都局关于加开旅客列车的公告").assertIsDisplayed()
            compose.onNodeWithTag("usability-capture-root").logUsabilityCapture("rail-news-workbench")
            compose.onNodeWithTag("workbench-ask-ai").performClick()
            assertEquals("rail_news", context?.sourcePage)
            assertEquals(5, context?.payload?.getJSONArray("items")?.length())
        }
    }
}
