package org.openrailfanai.app

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.createComposeRule
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import java.net.URLDecoder

class ComposeRailComparisonTest {
    @get:Rule val compose = createComposeRule()

    private fun comparison(): JSONObject {
        val base = JSONObject("""{
            "kind":"rail_route","mode":"shortest","status":"success","label":"最短径路",
            "from_station":"北京南","to_station":"上海虹桥","total_km":1295.5,
            "mileage_basis":"osm_track_geometry","total_km_confident":true,
            "nodes":[{"station":"北京南"},{"station":"徐州东","line":"京沪高铁"},
                     {"station":"上海虹桥","line":"沪宁城际线"}],"sources":["local://dict.db/rail_graph"]
        }""")
        val via = JSONObject(base.toString()).put("label", "经南京南").put("total_km", 1297.3)
            .put("via_stations", JSONArray().put("南京南")).put("shared_km", 699.4).put("delta_km", 1.8)
            .put("difference_note", "在徐州东首次分开，在距起点 1282.1 km 处最后汇合。")
            .put("overlay", JSONArray("""[
                {"role":"shared","points":[[39.9,116.4],[37.9,116.8],[34.2,117.3]]},
                {"role":"baseline","points":[[34.2,117.3],[32.2,120.2],[31.2,121.4]]},
                {"role":"alternative","points":[[34.2,117.3],[32.0,118.8],[31.2,121.4]]}]"""))
        via.getJSONArray("nodes").getJSONObject(1).put("station", "南京南").put("is_via", true)
        val line = JSONObject(base.toString()).put("mode", "designated").put("line_name", "京沪高铁")
            .put("label", "京沪高铁").put("total_km", 1309.6).put("delta_km", 14.1)
            .put("difference_note", "未能逐站核对指定线路的轨迹，仅对比资料里程。")
        return JSONObject().put("mode", "compare").put("status", "success").put("kind", "rail_route")
            .put("from_station", "北京南").put("to_station", "上海虹桥")
            .put("options", JSONArray().put(base).put(via).put(line))
    }

    @Test fun compareSwitchingAndChatUseOnlyCompatibleFacts() {
        var context: UiContextPayload? = null
        WorkbenchFixture { _, _ -> JSONObject().put("cards", JSONArray().put(comparison())).toString() }.use { fixture ->
            compose.setContent { UsabilityCaptureRoot {
                RailRouteToolView(fixture.url, {}, { _, ctx -> context = ctx })
            } }
            compose.onNodeWithTag("rail-route-mode-compare").performClick()
            compose.onNodeWithTag("rail-compare-example").performClick()
            compose.waitUntil(8_000) { compose.onAllNodesWithTag("rail-comparison").fetchSemanticsNodes().isNotEmpty() }
            val url = URLDecoder.decode(fixture.requests.single(), "UTF-8")
            assertTrue(url, url.contains("mode=compare&line_name=京沪高铁&via_stations=南京南"))
            compose.onNodeWithText("+1.8 km").assertIsDisplayed()
            compose.onNodeWithText("+14.1 km").assertIsDisplayed()
            compose.onNodeWithTag("rail-comparison-diagram").performScrollTo().assertIsDisplayed()
            compose.onNodeWithText("同向共用轨道 699.4 km").performScrollTo().assertIsDisplayed()
            compose.onNodeWithTag("usability-capture-root").logUsabilityCapture("rail-route-compare")
            compose.onNodeWithTag("rail-compare-option-2").performClick()
            compose.onNodeWithTag("rail-comparison-diagram").assertDoesNotExist()
            compose.onNodeWithText("逐站核对", substring = true).assertIsDisplayed()
            compose.onNodeWithTag("workbench-ask-ai").performClick()
            val payload = requireNotNull(context?.payload)
            assertEquals(3, payload.getJSONArray("options").length())
            assertFalse(payload.toString().contains("overlay"))
            assertTrue(payload.toString().toByteArray().size < 16384)
            compose.onNodeWithTag("rail-route-line-input").performScrollTo().performTextReplacement("京沪线")
            compose.onNodeWithTag("rail-comparison").assertDoesNotExist()
            compose.onNodeWithTag("workbench-ask-ai").assertIsNotEnabled()
        }
    }

    @Test fun photoSpotsLoadOnDemandAndDoNotFollowAnotherRoute() {
        val spot = JSONObject("""{"name":"万芳桥","matched_station":"北京南","city":"北京",
            "pub_time":"2021-02-09","confidence":"L3_needs_review","status":"active",
            "stations":["北京南"],"url":"https://www.bilibili.com/read/cv123","location_hint":"桥上人行道",
            "article_title":"北京南站周边拍车记录"}""")
        WorkbenchFixture { path, _ ->
            if ("POST /api/rail-route/spots" in path) {
                JSONObject().put("items", JSONArray().put(spot)).put("status", "success").put("total", 1).toString()
            } else JSONObject().put("cards", JSONArray().put(comparison())).toString()
        }.use { fixture ->
            compose.setContent { UsabilityCaptureRoot { RailRouteToolView(fixture.url, {}, { _, _ -> }) } }
            compose.onNodeWithTag("rail-route-mode-compare").performClick()
            compose.onNodeWithTag("rail-compare-example").performClick()
            compose.waitUntil(8_000) { compose.onAllNodesWithTag("route-spots-toggle").fetchSemanticsNodes().isNotEmpty() }
            assertEquals(1, fixture.requests.size)
            compose.onNodeWithTag("route-spots-toggle").performScrollTo().performClick()
            compose.waitUntil(8_000) { compose.onAllNodesWithTag("clean-photo-spot-card").fetchSemanticsNodes().isNotEmpty() }
            assertEquals(2, fixture.requests.size)
            val payload = JSONObject(fixture.bodies.last())
            assertEquals("南京南", payload.getJSONArray("stations").getString(1))
            assertFalse(payload.has("geometry"))
            compose.onNodeWithText("万芳桥").performScrollTo().assertIsDisplayed()
            compose.onNodeWithText("原文 2021-02-09 · 待复核", substring = true).performScrollTo().assertIsDisplayed()
            compose.onNodeWithTag("clean-photo-spot-card").performScrollTo()
            compose.onNodeWithTag("usability-capture-root").logUsabilityCapture("rail-route-spots")
            compose.onNodeWithTag("route-spots-station-0").performClick()
            compose.onNodeWithTag("clean-photo-spot-card").assertDoesNotExist()
            compose.onNodeWithTag("rail-compare-option-0").performScrollTo().performClick()
            compose.onNodeWithTag("route-spots-panel").assertDoesNotExist()
            compose.onNodeWithTag("route-spots-toggle").performScrollTo().performClick()
            compose.waitUntil(8_000) { fixture.requests.size == 3 }
            assertEquals("徐州东", JSONObject(fixture.bodies.last()).getJSONArray("stations").getString(1))
        }
    }

    @Test fun differentMileageBasesAndInvalidOverlayNeverProduceComparativeGraphics() {
        val input = comparison()
        val options = input.getJSONArray("options")
        options.getJSONObject(1).put("mileage_basis", "passenger_tariff_route")
        val parsed = DisplayResultParser.railRoute(input).options[1]
        assertNull(parsed.deltaKm)
        assertNull(parsed.sharedKm)
        assertTrue(parsed.overlay.isEmpty())
        options.getJSONObject(1).put("mileage_basis", "osm_track_geometry")
            .getJSONArray("overlay").getJSONObject(0).put("role","alternative")
        assertTrue(DisplayResultParser.railRoute(input).options[1].overlay.isEmpty())
    }
}
