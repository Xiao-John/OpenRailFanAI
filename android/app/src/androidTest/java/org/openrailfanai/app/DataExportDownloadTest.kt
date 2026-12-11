package org.openrailfanai.app

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.createComposeRule
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import java.net.ServerSocket
import java.util.concurrent.atomic.AtomicReference
import kotlin.concurrent.thread

class DataExportDownloadTest {
    @get:Rule val compose = createComposeRule()

    @Test fun curatedExportKeepsTheOriginalFilterColumnsAndSortForDownload() {
        val params = JSONObject("""{"dataset":"emu_archive","filters":{"bureau":"上海"},"keyword":"CR400","columns":["trainset_no","bureau"],"sort_by":"trainset_no","sort_dir":"desc","limit":25,"format":"csv"}""")
        val card = JSONObject().put("kind", "data_export").put("schema_version", 2).put("status", "success")
            .put("label", "动车组档案").put("filename", "openrailfanai_emu_archive.csv")
            .put("exported_rows", 1).put("total_matched", 8).put("format", "csv").put("query_params", params)
        val display = DisplayResultParser.parseSingle(card) as DataExportDisplay
        val socket = ServerSocket(0)
        val posted = AtomicReference<String>()
        val body = "\uFEFFtrainset_no,bureau\r\nCR400-1,上海\r\n".toByteArray(Charsets.UTF_8)
        val worker = thread(isDaemon = true) {
            socket.accept().use { connection ->
                connection.soTimeout = 5_000
                val input = java.io.DataInputStream(connection.getInputStream().buffered())
                fun headerLine(): String = buildString {
                    while (true) {
                        val next = input.read()
                        check(next != -1) { "Incomplete HTTP headers" }
                        if (next == 10) break
                        if (next != 13) append(next.toChar())
                    }
                }
                assertEquals("POST /api/data-export/download HTTP/1.1", headerLine())
                var length = 0
                while (true) {
                    val line = headerLine()
                    if (line.isEmpty()) break
                    if (line.startsWith("Content-Length:", true)) length = line.substringAfter(':').trim().toInt()
                }
                val received = ByteArray(length)
                input.readFully(received)
                posted.set(received.toString(Charsets.UTF_8))
                connection.getOutputStream().use { output ->
                    output.write(("HTTP/1.1 200 OK\r\nContent-Type: text/csv; charset=utf-8\r\nX-Export-Filename: openrailfanai_emu_archive.csv\r\nX-Export-Rows: 1\r\nX-Export-Total: 8\r\nContent-Length: ${body.size}\r\nConnection: close\r\n\r\n").toByteArray())
                    output.write(body)
                }
            }
        }
        try {
            val result = WorkbenchRepository("http://127.0.0.1:${socket.localPort}").downloadExport(JSONObject(display.snapshotJson).getJSONObject("query_params"))
            worker.join(5_000)
            assertFalse(worker.isAlive)
            val query = JSONObject(posted.get())
            assertEquals("上海", query.getJSONObject("filters").getString("bureau"))
            assertEquals(params.getJSONArray("columns").toString(), query.getJSONArray("columns").toString())
            assertEquals("trainset_no", query.getString("sort_by"))
            assertEquals("desc", query.getString("sort_dir"))
            assertEquals(25, query.getInt("limit"))
            assertArrayEquals(body, result.bytes)
            assertEquals(1, result.exportedRows)
            assertEquals(8, result.totalMatched)
            compose.setContent { DataExportCard(JSONObject(display.snapshotJson), "http://127.0.0.1:1") }
            compose.onNodeWithTag("data-export-save").assertIsEnabled()
            compose.onNodeWithText("动车组档案").assertIsDisplayed()
            compose.onNodeWithText("1 / 共命中 8 条 · CSV").assertIsDisplayed()
        } finally { socket.close(); worker.join(1_000) }
    }
}
