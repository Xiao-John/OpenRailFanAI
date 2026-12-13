package org.openrailfanai.app

import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test
import java.io.ByteArrayOutputStream
import java.io.File
import java.net.ServerSocket
import java.nio.charset.StandardCharsets
import java.util.concurrent.CopyOnWriteArrayList
import kotlin.concurrent.thread

class AuditFixRegressionTest {
    private class HttpFixture(private val stream: String) : AutoCloseable {
        private val server = ServerSocket(0)
        val base = "http://127.0.0.1:${server.localPort}"
        val paths = CopyOnWriteArrayList<String>()
        val bodies = CopyOnWriteArrayList<String>()
        private val worker = thread(isDaemon = true) {
            while (!server.isClosed) runCatching { server.accept().use { socket ->
                socket.soTimeout = 5000
                val input = socket.getInputStream().buffered()
                fun line(): String {
                    val bytes = ByteArrayOutputStream()
                    while (true) {
                        val next = input.read()
                        if (next < 0 || next == 10) break
                        if (next != 13) bytes.write(next)
                    }
                    return bytes.toString("US-ASCII")
                }
                val path = line().split(' ').getOrElse(1) { "/" }
                paths.add(path)
                var length = 0
                while (true) {
                    val header = line()
                    if (header.isEmpty()) break
                    if (header.startsWith("Content-Length:", true)) length = header.substringAfter(':').trim().toInt()
                }
                val body = ByteArray(length)
                var offset = 0
                while (offset < length) {
                    val read = input.read(body, offset, length - offset)
                    if (read < 0) break
                    offset += read
                }
                bodies.add(String(body, StandardCharsets.UTF_8))
                val payload = when (path) {
                    "/api/sessions" -> """{"supported_client_capabilities":[]}"""
                    "/api/agent/run" -> """{"handled":true,"answer":"FILE_RESPONSE","files":[],"usage":{}}"""
                    else -> stream
                }.toByteArray(StandardCharsets.UTF_8)
                socket.getOutputStream().use { output ->
                    output.write("HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nContent-Length: ${payload.size}\r\nConnection: close\r\n\r\n".toByteArray(StandardCharsets.US_ASCII))
                    output.write(payload)
                }
            } }
        }
        override fun close() { server.close(); worker.join(1000) }
    }

    @Test fun memoryDeletionDeliveryUsesTheCommittedOperationUntilBackendAcknowledgesIt() {
        val dir = createTempDir(prefix = "memory-http-")
        try {
            val store = ConversationStore(dir, true)
            val id = store.create().id
            store.delete(id)
            val issued = HttpFixture("""{"status":"unexpected"}""").use { fixture ->
                assertFalse(store.memoryRetractions.deliver(MemoryV2Repository(fixture.base)::retractSources))
                assertEquals(listOf("/api/memory/v2/sources/retract"), fixture.paths.toList())
                JSONObject(fixture.bodies.single()).also {
                    assertTrue(it.getBoolean("all_sources"))
                    assertEquals(id, it.getString("session_id"))
                }.getString("operation_id")
            }
            HttpFixture("""{"status":"unchanged"}""").use { fixture ->
                assertTrue(ConversationStore(dir, true).memoryRetractions.deliver(MemoryV2Repository(fixture.base)::retractSources))
                assertEquals(issued, JSONObject(fixture.bodies.single()).getString("operation_id"))
                assertFalse(File(dir, "state.json").readText().contains(MEMORY_RETRACTION_PREFIX))
            }
        } finally { dir.deleteRecursively() }
    }

    @Test fun liveTextMatchesStreamAggregationAndFinalSnapshotWinsOnce() {
        val chunks = listOf(
            """{"type":"think","delta":"检"}""",
            """{"type":"thinking","thinking":"索"}""",
            """{"type":"answer","delta":"初稿"}""",
            """{"type":"replace","text":"上海"}""",
            """{"type":"delta","delta":"虹桥"}""",
        )
        fun stream(done: String) = (chunks + done).joinToString("") { "data: $it\n\n" }
        val machine = ChatStateMachine()
        val first = machine.begin("查询 G1", "stream-1")
        val pending = ChatDeltaBuffer(first)
        HttpFixture(stream("""{"type":"done","answer":"最终正文","thinking":"最终思考"}""")).use { fixture ->
            val outcome = ChatRepository(fixture.base).stream(ChatStreamRequest("查询 G1", sessionId = "one")) { event ->
                event.streamText()?.let { pending.append(event.getString("type"), it) }
            }
            assertTrue(pending.flush(machine, close = true))
            assertEquals("上海虹桥", machine.state.answer)
            assertEquals("检索", machine.state.thinking)
            assertTrue(machine.complete(first, outcome))
            assertEquals("最终正文", machine.state.answer)
            assertEquals("最终思考", machine.state.thinking)
            assertFalse(machine.complete(first, outcome))
        }
        val second = machine.begin("查询 G2", "stream-2")
        assertEquals("", machine.state.answer)
        assertEquals("", machine.state.thinking)
        HttpFixture(stream("""{"type":"done","thinking":null}""")).use { fixture ->
            val outcome = ChatRepository(fixture.base).stream(ChatStreamRequest("查询 G2", sessionId = "one")) {}
            assertTrue(machine.complete(second, outcome))
            assertEquals("上海虹桥", machine.state.answer)
            assertEquals("检索", machine.state.thinking)
        }
    }

    @Test fun followupReplacesOnlyItsOwnStreamedCardsAndDoesNotRepeatThemAtCompletion() {
        val prior = PhotoSpotsDisplay("previous")
        val update = PhotoSpotsDisplay("update")
        val machine = ChatStateMachine(ChatUiState(phase = ChatPhase.COMPLETED, results = listOf(prior)))
        val id = machine.begin("更新", "followup", preserveResults = true)
        machine.onEvent(id, "display_result", displayCard = PhotoSpotsDisplay("initial"), displayCardId = "same-card")
        machine.onEvent(id, "display_result", displayCard = update, displayCardId = "same-card")
        assertEquals(listOf(prior, update), machine.state.results)
        val done = ChatStreamOutcome("完成", null, null, emptyList(), listOf(update), JSONObject(), null, emptyList(), "[]")
        assertTrue(machine.complete(id, done))
        assertEquals(listOf(prior, update), machine.state.results)
        val next = machine.begin("新提问", "unrelated")
        assertTrue(machine.state.results.isEmpty())
        machine.onEvent(next, "display_result", displayCard = update, displayCardId = "same-card")
        assertEquals(listOf(update), machine.state.results)
    }

    @Test fun newsDoneCompletesWithoutConsumingTrailingEvents() {
        val data = listOf(
            """{"type":"done","answer":"铁路新闻","error":null}""",
            """{"type":"error","message":"late error"}""",
            """{"type":"done","answer":"late snapshot"}""",
        ).joinToString("") { "data: $it\n\n" }
        HttpFixture(data).use { fixture ->
            val events = mutableListOf<String>()
            val result = ChatRepository(fixture.base).stream(ChatStreamRequest("铁路新闻", sessionId = "one")) {
                events.add(it.getString("type"))
            }
            assertEquals(listOf("done"), events)
            assertEquals("铁路新闻", result.answer)
            assertNull(result.error)
        }
    }

    @Test fun prematureEofFailsAndRetainsPartialAnswerAndCards() {
        val card = """{"schema_version":2,"kind":"train_schedule","status":"success","train_code":"G1","date":"2026-12-11","stops":[]}"""
        val data = "data: {\"type\":\"display_result\",\"card\":$card}\n\n" +
            "data: {\"type\":\"answer\",\"delta\":\"部分正文\"}\n\n"
        HttpFixture(data).use { fixture ->
            val outcome = ChatRepository(fixture.base).stream(ChatStreamRequest("查询 G1", sessionId = "one")) {}
            assertEquals("部分正文", outcome.answer)
            assertTrue(outcome.error.orEmpty().contains("提前结束"))
            assertEquals(1, outcome.displayResults.size)
            assertEquals(1, org.json.JSONArray(outcome.displayResultsJson).length())
            val state = ChatStateMachine()
            val id = state.begin("查询 G1")
            state.complete(id, outcome)
            assertEquals(ChatPhase.FAILED, state.state.phase)
        }
    }

    @Test fun doneCompletesAndDatabaseExportsUseTheMainToolLoop() {
        val complete = "data: {\"type\":\"done\",\"answer\":\"DATA_RESPONSE\",\"error\":null,\"display_results\":[]}\n\n"
        HttpFixture(complete).use { fixture ->
            val repository = ChatRepository(fixture.base)
            val result = repository.stream(ChatStreamRequest("导出上海局 CR400BF 动车组档案为CSV", sessionId = "one")) {}
            assertEquals("DATA_RESPONSE", result.answer)
            assertNull(result.error)
            assertTrue(fixture.paths.contains("/api/chat/stream"))
            assertFalse(fixture.paths.contains("/api/agent/run"))
            fixture.paths.clear()
            val file = repository.stream(ChatStreamRequest("把上面的动车组档案整理导出CSV", sessionId = "one")) {}
            assertEquals("file_tool", file.intent)
            assertTrue(fixture.paths.contains("/api/agent/run"))
        }
    }
}
