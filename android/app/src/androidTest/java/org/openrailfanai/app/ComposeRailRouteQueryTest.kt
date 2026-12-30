package org.openrailfanai.app

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.createComposeRule
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import java.net.ServerSocket
import java.net.URLDecoder
import java.util.concurrent.CopyOnWriteArrayList
import kotlin.concurrent.thread

class ComposeRailRouteQueryTest {
    @get:Rule val compose = createComposeRule()

    @Test fun workbenchQueryDisplaysV2NodesAndDecimalKilometers() {
        RailRouteHttpFixture().use { fixture ->
            compose.setContent { UsabilityCaptureRoot {
                ToolsWorkbenchScreen(fixture.url, {}, { _, _ -> }, {}, {}, applySystemInsets = false, onSettings = {}, onCardAction = { _, _, _ -> })
            } }
            compose.onNodeWithTag("tool-card-rail-route").performScrollTo().performClick()
            compose.onNodeWithText("北京→上海").performClick()
            compose.waitUntil(8_000) { compose.onAllNodesWithTag("rail-route-distance").fetchSemanticsNodes().isNotEmpty() }
            compose.onNodeWithTag("rail-route-distance").performScrollTo()
            compose.onNodeWithText("1317.8 km").assertIsDisplayed()
            compose.onNodeWithText("京沪高铁").assertIsDisplayed()
            compose.onNodeWithText("北京 → 南京南").assertIsDisplayed()
            compose.onNodeWithText("南京南 → 上海").assertIsDisplayed()
            assertTrue(fixture.requests.single().startsWith("GET /api/rail-route?"))
            assertTrue(fixture.requests.single().contains("mode=shortest"))
            compose.onNodeWithTag("usability-capture-root").logUsabilityCapture("rail-route-workbench-v2")
        }
    }

    @Test fun viaStationsAreOrderedReversibleAndSharedWithoutThePolyline() {
        var context: UiContextPayload? = null
        RailRouteHttpFixture().use { fixture ->
            compose.setContent { UsabilityCaptureRoot {
                RailRouteToolView(fixture.url, {}, { _, ctx -> context = ctx })
            } }
            compose.onNodeWithTag("rail-route-from-input").performTextInput("上海")
            compose.onNodeWithTag("rail-route-to-input").performTextInput("北京")
            compose.onNodeWithTag("rail-route-via-toggle").performScrollTo().performClick()
            compose.onNodeWithTag("rail-route-via-input").performTextInput("南京南，济南西")
            compose.onNodeWithTag("rail-route-swap-btn").performClick()
            compose.onNodeWithTag("rail-route-via-input").assertTextContains("济南西、南京南")
            compose.onNodeWithTag("rail-route-query-btn").performClick()
            compose.waitUntil(8_000) { compose.onAllNodesWithTag("rail-route-diagram").fetchSemanticsNodes().isNotEmpty() }
            val url = URLDecoder.decode(fixture.requests.single(), "UTF-8")
            assertTrue(url, url.contains("from_station=北京&to_station=上海&mode=shortest&via_stations=济南西&via_stations=南京南"))
            compose.onNodeWithText("经由 济南西 → 南京南").assertIsDisplayed()
            compose.onNodeWithText("轨道几何里程").assertIsDisplayed()
            compose.onNodeWithText("经由 · 济南西").assertIsDisplayed()
            compose.onNodeWithTag("rail-route-next-stop").performClick()
            compose.onNodeWithText("经由 · 南京南").assertIsDisplayed()
            compose.onNodeWithText("累计 1018.2 km").assertIsDisplayed()
            compose.onNodeWithTag("usability-capture-root").logUsabilityCapture("rail-route-via")
            compose.onNodeWithTag("rail-route-previous-stop").performClick()
            compose.onNodeWithText("经由 · 济南西").assertIsDisplayed()
            compose.onNodeWithTag("workbench-ask-ai").performClick()
            compose.runOnIdle {
                val payload = requireNotNull(context?.payload)
                assertEquals("osm_track_geometry", payload.getString("mileage_basis"))
                assertEquals("济南西", payload.getJSONArray("via_stations").getString(0))
                assertFalse(payload.has("geometry"))
                assertTrue(context!!.summary.contains("济南西 → 南京南"))
            }
            compose.onNodeWithTag("rail-route-to-input").performTextReplacement("上海虹桥")
            compose.onNodeWithTag("rail-route-diagram").assertDoesNotExist()
            compose.onNodeWithTag("workbench-ask-ai").assertIsNotEnabled()
        }
    }

    @Test fun namedLineOmitsBlankEndpointsAndWaypointErrorsStayLocal() {
        RailRouteHttpFixture().use { fixture ->
            compose.setContent { UsabilityCaptureRoot { RailRouteToolView(fixture.url, {}, { _, _ -> }) } }
            compose.onNodeWithTag("rail-route-from-input").performTextInput("北京")
            compose.onNodeWithTag("rail-route-to-input").performTextInput("上海")
            compose.onNodeWithTag("rail-route-via-toggle").performClick()
            compose.onNodeWithTag("rail-route-via-input").performTextInput("甲、乙、丙、丁")
            compose.onNodeWithTag("rail-route-query-btn").performClick()
            compose.onNodeWithText("最多可设置 3 个经由站", substring = true).assertIsDisplayed()
            assertTrue(fixture.requests.isEmpty())
            compose.onNodeWithTag("rail-route-mode-designated").performClick()
            compose.onNodeWithTag("rail-route-from-input").performTextClearance()
            compose.onNodeWithTag("rail-route-to-input").performTextClearance()
            compose.onNodeWithTag("rail-route-line-input").performTextInput("京沪线")
            compose.onNodeWithTag("rail-route-query-btn").performClick()
            compose.waitUntil(8_000) { fixture.requests.isNotEmpty() }
            val url = URLDecoder.decode(fixture.requests.single(), "UTF-8")
            assertTrue(url, url.contains("?mode=designated&line_name=京沪线 "))
            assertFalse(url, url.contains("from_station") || url.contains("to_station") || url.contains("via_stations"))
        }
    }

    @Test fun malformedGeometryFallsBackToReadableTimelineAndLongAiContextIsBounded() {
        val data = JSONObject("""{"status":"success","total_km":30.1,"total_km_confident":false,
            "geometry":[[31,120],[null,118],[36,117]],"nodes":[{"station":"甲","geometry_index":0},
            {"station":"乙","geometry_index":2,"line":"甲乙线","segment_km":30.1}]}""")
        val route = DisplayResultParser.railRoute(data)
        assertTrue(route.geometry.isEmpty())
        assertFalse(route.confident)
        assertEquals("甲乙线", route.segments.single().lineName)
        data.put("geometry", org.json.JSONArray("[[31,120],[32,118],[36,117]]"))
        assertEquals(3, DisplayResultParser.railRoute(data).geometry.size)
        data.getJSONArray("nodes").getJSONObject(0).put("geometry_index", 1)
        assertTrue(DisplayResultParser.railRoute(data).geometry.isEmpty())
        data.getJSONArray("nodes").getJSONObject(0).put("geometry_index", 0)
        data.put("geometry", org.json.JSONArray("[[31,120],[32,118,5],[36,117]]"))
        assertTrue(DisplayResultParser.railRoute(data).geometry.isEmpty())
        val longRoute = route.copy(segments = List(900) { RailRouteSegment("示例线路".repeat(80), "出发站", "到达站") })
        val ctx = longRoute.followUpContext()
        assertTrue(ctx.toJson().toString().toByteArray().size < 16384)
        assertTrue(ctx.payload!!.getBoolean("truncated"))
        assertEquals(900, ctx.payload!!.getInt("segment_count"))
    }

    @Test fun suggestionsReplaceOnlyTheLastWaypointAndNeverSubmitTheQuery() {
        RailRouteHttpFixture().use { fixture ->
            compose.setContent { UsabilityCaptureRoot { RailRouteToolView(fixture.url, {}, { _, _ -> }) } }
            compose.onNodeWithTag("rail-route-via-toggle").performClick()
            compose.onNodeWithTag("rail-route-via-input").performTextInput("南京南、vnp")
            compose.waitUntil(8_000) {
                compose.onAllNodesWithTag("rail-route-suggest-北京南").fetchSemanticsNodes().isNotEmpty()
            }
            compose.onNodeWithTag("rail-route-suggest-北京南").performClick()
            compose.onNodeWithTag("rail-route-via-input").assertTextContains("南京南、北京南")
            compose.onNodeWithTag("rail-route-suggestions").assertDoesNotExist()
            assertTrue(fixture.lookups.last().contains("q=vnp&kind=station"))
            assertTrue(fixture.requests.isEmpty())
        }
    }

    @Test fun legacyRouteCardsAndV2FailuresRemainReadable() {
        val legacy = DisplayResultParser.railRoute(JSONObject("""{"stations":["北京","上海"],"total_distance_km":1463,"segments":[{"line_name":"京沪线","from_station":"北京","to_station":"上海","distance_km":1463}]}"""))
        assertEquals(1463.0, legacy.totalDistanceKm!!, 0.001)
        assertEquals(listOf("北京", "上海"), legacy.stations)
        assertEquals("京沪线", legacy.segments.single().lineName)
        val failure = DisplayResultParser.railRoute(JSONObject("""{"schema_version":2,"status":"failed","nodes":[],"errors":["轨网中未找到车站"]}"""))
        assertEquals("轨网中未找到车站", failure.error)
        assertNull(failure.totalDistanceKm)
    }
}

private class RailRouteHttpFixture : AutoCloseable {
    private val socket = ServerSocket(0)
    val url = "http://127.0.0.1:${socket.localPort}"
    val requests = CopyOnWriteArrayList<String>()
    val lookups = CopyOnWriteArrayList<String>()
    private val worker = thread(isDaemon = true) {
        while (!socket.isClosed) runCatching {
            socket.accept().use { connection ->
                connection.soTimeout = 5_000
                val reader = connection.getInputStream().bufferedReader()
                val request = reader.readLine().orEmpty()
                val suggestion = request.startsWith("GET /api/rail-route/suggestions?")
                if (suggestion) lookups += request else requests += request
                while (!reader.readLine().isNullOrEmpty()) { }
                val body = (if (suggestion) {
                    if ("q=vnp" in request) """{"suggestions":[{"name":"北京南","telecode":"VNP"}]}"""
                    else """{"suggestions":[]}"""
                } else if (request.contains("via_stations=")) {
                    """{"status":"ok","cards":[{"kind":"rail_route","status":"success","mode":"shortest",
                        "mode_label":"经由最短径路","mileage_basis":"osm_track_geometry","total_km":1317.8,
                        "from_station":"北京","to_station":"上海","via_stations":["济南西","南京南"],
                        "geometry":[[39.9,116.4],[39.4,116.7],[39,117.1],[37.4,116.3],[36.7,116.9],
                        [35.5,116.8],[34.2,117.3],[33,117.5],[32,118.8],[31.6,120.2],[31.2,121.4]],
                        "nodes":[{"station":"北京","telecode":"BJP","geometry_index":0,"cumulative_km":0},
                        {"station":"济南西","telecode":"JGK","line":"京沪高铁","geometry_index":4,"is_via":true,"segment_km":405,"cumulative_km":405},
                        {"station":"南京南","telecode":"NKH","line":"京沪高铁","geometry_index":8,"is_via":true,"segment_km":613.2,"cumulative_km":1018.2},
                        {"station":"上海","telecode":"SHH","line":"沪宁城际线","geometry_index":10,"segment_km":299.6,"cumulative_km":1317.8}],
                        "sources":["local://dict.db/rail_graph"],"note":"轨网示意，途经节点不代表列车停站。"}]}"""
                } else """{"status":"ok","cards":[{"schema_version":2,"kind":"rail_route","status":"success","from_station":"北京","to_station":"上海","mode":"shortest","mode_label":"铁路最短径路","mileage_basis":"osm_track_geometry","total_km":1317.8,"total_km_confident":true,"nodes":[{"station":"北京","segment_km":0,"cumulative_km":0},{"station":"南京南","line":"京沪高铁","segment_km":1018.2,"cumulative_km":1018.2},{"station":"上海","line":"沪宁城际线","segment_km":299.6,"cumulative_km":1317.8}],"sources":["local://dict.db/rail_graph"],"note":"本地轨网几何里程供参考"}]}""").toByteArray(Charsets.UTF_8)
                connection.getOutputStream().use { output ->
                    output.write("HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: ${body.size}\r\nConnection: close\r\n\r\n".toByteArray())
                    output.write(body)
                }
            }
        }
    }
    override fun close() { socket.close(); worker.join(1_000) }
}
