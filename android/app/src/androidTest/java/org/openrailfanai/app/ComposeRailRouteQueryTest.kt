package org.openrailfanai.app

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.createComposeRule
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import java.net.ServerSocket
import java.util.concurrent.CopyOnWriteArrayList
import kotlin.concurrent.thread

class ComposeRailRouteQueryTest {
    @get:Rule val compose = createComposeRule()

    @Test fun workbenchQueryDisplaysV2NodesAndDecimalKilometers() {
        RailRouteHttpFixture().use { fixture ->
            compose.setContent { UsabilityCaptureRoot {
                ToolsWorkbenchScreen(fixture.url, {}, { _, _ -> }, {}, {}, applySystemInsets = false)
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
    private val worker = thread(isDaemon = true) {
        while (!socket.isClosed) runCatching {
            socket.accept().use { connection ->
                connection.soTimeout = 5_000
                val reader = connection.getInputStream().bufferedReader()
                requests += reader.readLine().orEmpty()
                while (!reader.readLine().isNullOrEmpty()) { }
                val body = """{"status":"ok","cards":[{"schema_version":2,"kind":"rail_route","status":"success","from_station":"北京","to_station":"上海","mode":"shortest","mode_label":"铁路最短径路","mileage_basis":"osm_track_geometry","total_km":1317.8,"total_km_confident":true,"nodes":[{"station":"北京","segment_km":0,"cumulative_km":0},{"station":"南京南","line":"京沪高铁","segment_km":1018.2,"cumulative_km":1018.2},{"station":"上海","line":"沪宁城际线","segment_km":299.6,"cumulative_km":1317.8}],"sources":["local://dict.db/rail_graph"],"note":"本地轨网几何里程供参考"}]}""".toByteArray(Charsets.UTF_8)
                connection.getOutputStream().use { output ->
                    output.write("HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: ${body.size}\r\nConnection: close\r\n\r\n".toByteArray())
                    output.write(body)
                }
            }
        }
    }
    override fun close() { socket.close(); worker.join(1_000) }
}
