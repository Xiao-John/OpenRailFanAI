package org.openrailfanai.app

import android.util.Log
import android.content.Context
import org.json.JSONArray
import org.json.JSONObject
import java.io.BufferedReader
import java.io.InputStreamReader
import java.net.HttpURLConnection
import java.net.URL
import java.nio.charset.StandardCharsets
import java.util.UUID
import java.util.concurrent.ConcurrentHashMap

/** Owns the HTTP/SSE contract with the existing FastAPI chat endpoint. */
class ChatRepository(private val baseUrl: String, context: Context? = null) {
    private class StreamHandle(private val worker: Thread) {
        @Volatile var connection: HttpURLConnection? = null
        @Volatile private var cancelled = false
        private var finished = false

        fun cancel() {
            val active = synchronized(this) {
                if (finished || cancelled) return
                cancelled = true
                worker.interrupt()
                connection
            }
            runCatching { active?.disconnect() }
        }

        // Interruptible platform calls can clear the thread flag. Cancellation
        // belongs to the request and must still prevent an upload afterwards.
        fun checkActive() {
            if (cancelled || worker.isInterrupted) throw InterruptedException("Request cancelled")
        }

        @Synchronized fun finish() { finished = true }
    }

    private val appContext = context?.applicationContext
    private val activeStreams = ConcurrentHashMap<String, StreamHandle>()
    @Volatile private var capabilitiesChecked = false
    @Volatile private var supportedCapabilities: List<String> = emptyList()

    fun cancel(requestId: String? = null) {
        if (requestId != null) {
            activeStreams[requestId]?.cancel()
            return
        }
        activeStreams.values.toList().forEach { it.cancel() }
    }

    fun stream(request: ChatStreamRequest, onEvent: (JSONObject) -> Unit): ChatStreamOutcome =
        stream(request, requestId = UUID.randomUUID().toString(), onEvent = onEvent)

    fun stream(request: ChatStreamRequest, requestId: String, onEvent: (JSONObject) -> Unit): ChatStreamOutcome {
        val handle = StreamHandle(Thread.currentThread())
        check(activeStreams.putIfAbsent(requestId, handle) == null) { "该请求正在处理中" }
        return try {
            handle.checkActive()
            streamRequest(request, handle, onEvent)
        } catch (error: Exception) {
            handle.checkActive()
            throw error
        } finally {
            handle.finish()
            activeStreams.remove(requestId, handle)
        }
    }

    private fun streamRequest(request: ChatStreamRequest, handle: StreamHandle, onEvent: (JSONObject) -> Unit): ChatStreamOutcome {
        if (request.displayAction == null && (request.agentFiles != null || AppAgent.fileCommand(request.message))) {
            return runFileAgent(request, handle, onEvent)
        }
        val connection = (URL("$baseUrl/api/chat/stream").openConnection() as HttpURLConnection).apply {
            requestMethod = "POST"
            connectTimeout = 15_000
            readTimeout = 0
            doOutput = true
            setRequestProperty("Content-Type", "application/json; charset=utf-8")
            setRequestProperty("Accept", "text/event-stream")
        }
        val answer = StringBuilder()
        val thinking = StringBuilder()
        var error: String? = null
        var receivedDone = false
        var intent: String? = null
        var sources: List<String> = emptyList()
        var results: List<DisplayResult> = emptyList()
        var displayResultsJson = "[]"
        var usage = JSONObject()
        var latency: Double? = null
        var processLogs: List<String> = emptyList()
        var slots: JSONArray? = null
        val streamedToolSteps = mutableListOf<ToolStep>()
        var finalToolSteps: List<ToolStep> = emptyList()
        var answerPolicy: String? = null
        var planner: String? = null
        var memoryContext: MemoryContextInfo? = null
        var assistantProfile: JSONObject? = null
        var assistantPersonality: JSONObject? = null
        var errorId: String? = null
        var errorType: String? = null
        var errorDetail: String? = null
        val streamedResults = mutableListOf<Pair<String?, DisplayResult>>()
        val streamedResultsRaw = mutableListOf<Pair<String?, JSONObject>>()
        try {
            val capabilities = ensureCapabilities(handle)
            handle.connection = connection
            handle.checkActive()
            val effectiveRequest = request.copy(clientCapabilities = capabilities)
            connection.outputStream.use { it.write(effectiveRequest.toJson().toString().toByteArray(StandardCharsets.UTF_8)) }
            val code = connection.responseCode
            if (code !in 200..299) {
                val errBody = runCatching {
                    connection.errorStream?.bufferedReader(StandardCharsets.UTF_8)?.use { it.readText().take(4096) }
                }.getOrNull().orEmpty()
                val errJson = runCatching { JSONObject(errBody) }.getOrNull()
                throw ChatHttpException(
                    statusCode = code,
                    serverMessage = errJson?.string("detail") ?: errBody.take(300).ifBlank { null },
                    errorId = errJson?.string("error_id"),
                    errorType = errJson?.string("error_type"),
                    errorDetail = errJson?.string("error_detail") ?: errBody.ifBlank { null },
                )
            }
            InputStreamReader(connection.inputStream, StandardCharsets.UTF_8).buffered().use { reader ->
                readSseEvents(reader) { event ->
                    handle.checkActive()
                    when (event.optString("type")) {
                        "tool_call" -> {
                            val step = ToolStep(
                                callId = event.optString("call_id").ifBlank { "tc_${streamedToolSteps.size + 1}" },
                                tool = event.optString("tool", "tool"),
                                label = event.optString("label").ifBlank { event.optString("tool", "工具查询") },
                                status = "running",
                                summary = event.optString("summary", ""),
                            )
                            val idx = streamedToolSteps.indexOfFirst { it.callId == step.callId }
                            if (idx >= 0) streamedToolSteps[idx] = step else streamedToolSteps.add(step)
                        }
                        "tool_result" -> {
                            val step = ToolStepParser.parse(event)
                            val idx = streamedToolSteps.indexOfFirst { it.callId == step.callId }
                            if (idx >= 0) streamedToolSteps[idx] = step else streamedToolSteps.add(step)
                        }
                        "display_result" -> {
                            event.optJSONObject("card")?.let { card ->
                                val cardId = card.optString("card_id").takeIf(String::isNotBlank)
                                val parsed = DisplayResultParser.parseSingle(card)
                                val idx = if (cardId != null) streamedResults.indexOfFirst { it.first == cardId } else -1
                                if (idx >= 0) {
                                    streamedResults[idx] = cardId to parsed
                                    streamedResultsRaw[idx] = cardId to card
                                } else {
                                    streamedResults.add(cardId to parsed)
                                    streamedResultsRaw.add(cardId to card)
                                }
                            }
                        }
                        "memory_context" -> {
                            memoryContext = MemoryContextParser.parse(event)
                        }
                        "assistant_profile" -> {
                            event.optJSONObject("profile")?.let { assistantProfile = it }
                        }
                        "assistant_personality" -> {
                            event.optJSONObject("personality")?.let { assistantPersonality = it }
                        }
                        "answer", "delta" -> answer.append(event.streamText())
                        "think", "thinking" -> thinking.append(event.streamText())
                        "replace" -> { answer.setLength(0); answer.append(event.streamText()) }
                        "error" -> {
                            error = event.optString("message").takeIf(String::isNotBlank)
                            errorId = event.string("error_id") ?: errorId
                            errorType = event.string("error_type") ?: errorType
                            errorDetail = event.string("detail") ?: event.string("error_detail") ?: errorDetail
                        }
                        "done" -> {
                            receivedDone = true
                            if (event.has("answer") && !event.isNull("answer")) {
                                answer.setLength(0)
                                answer.append(event.optString("answer"))
                            }
                            val finalThinking = event.string("thinking")?.takeIf(String::isNotBlank)
                            if (finalThinking != null) { thinking.setLength(0); thinking.append(finalThinking) }
                            intent = event.string("intent")
                            planner = event.string("planner")
                            answerPolicy = event.string("answer_policy")
                            slots = event.optJSONArray("slots")
                            sources = stringArray(event.optJSONArray("sources"))
                            val doneSteps = ToolStepParser.parseArray(event.optJSONArray("tool_steps"))
                            if (doneSteps.isNotEmpty()) finalToolSteps = doneSteps
                            if (event.has("display_results") && !event.isNull("display_results")) {
                                val doneCards = event.optJSONArray("display_results")
                                results = DisplayResultParser.parseArray(doneCards)
                                displayResultsJson = doneCards?.toString() ?: "[]"
                            } else if (streamedResults.isNotEmpty()) {
                                results = streamedResults.map { it.second }
                                displayResultsJson = JSONArray().also { arr -> streamedResultsRaw.forEach { arr.put(it.second) } }.toString()
                            }
                            usage = event.optJSONObject("usage") ?: JSONObject()
                            latency = if (event.has("latency_ms") && !event.isNull("latency_ms")) event.optDouble("latency_ms") else null
                            processLogs = stringArray(event.optJSONArray("process_logs"))
                            event.optJSONObject("memory_context")?.let { mc ->
                                memoryContext = MemoryContextParser.parse(mc)
                            }
                            event.optJSONObject("assistant")?.let { ap ->
                                assistantProfile = ap
                            }
                            event.optJSONObject("personality")?.let { pers ->
                                assistantPersonality = pers
                            }
                            if (event.has("error") && !event.isNull("error")) error = event.optString("error")
                            errorId = event.string("error_id") ?: errorId
                            errorType = event.string("error_type") ?: errorType
                            errorDetail = event.string("error_detail") ?: event.string("detail") ?: errorDetail
                        }
                    }
                    onEvent(event)
                    handle.checkActive()
                }
            }
            if (!receivedDone) {
                error = error ?: "回复传输提前结束，已保留收到的内容，请重试。"
                results = streamedResults.map { it.second }
                displayResultsJson = JSONArray().also { arr -> streamedResultsRaw.forEach { arr.put(it.second) } }.toString()
            }
            val photoSpotJson = if (intent == "photo_spot" && error == null && results.isEmpty() && planner != "agent_v2" && !Thread.currentThread().isInterrupted) {
                PhotoSpotRepository(baseUrl).snapshot(photoScope(slots), sources).toString()
            } else null
            val resolvedSteps = if (finalToolSteps.isNotEmpty()) finalToolSteps else streamedToolSteps.toList()
            return ChatStreamOutcome(answer.toString(), error, intent, sources, results, usage, latency, processLogs, displayResultsJson, photoSpotJson, thinking.toString(), resolvedSteps, answerPolicy, memoryContext, assistantProfile, assistantPersonality, errorId, errorType, errorDetail)
        } catch (e: ChatHttpException) {
            throw e
        } catch (e: Exception) {
            if (Thread.currentThread().isInterrupted) throw InterruptedException("Request cancelled")
            Log.w("RailFanChat", "Chat stream failed (${e.javaClass.simpleName})")
            throw e
        } finally {
            handle.connection = null
            connection.disconnect()
        }
    }

    private fun runFileAgent(request: ChatStreamRequest, handle: StreamHandle, onEvent: (JSONObject) -> Unit): ChatStreamOutcome {
        val declared = request.llmSpec?.optJSONArray("input_types") ?: JSONArray().put("text")
        val imageEnabled = (0 until declared.length()).any { declared.optString(it) == "image" }
        var files = request.agentFiles ?: JSONArray()
        fun localOcr() {
            handle.checkActive()
            onEvent(JSONObject().put("type", "stage").put("stage", "local_ocr").put("msg", "正在设备上识别图片文字…"))
            handle.checkActive()
            files = ImageTextRecognizer.convert(appContext ?: error("设备端 OCR 需要应用上下文"), files)
            handle.checkActive()
        }
        val hasImages = (0 until files.length()).any { i -> files.optJSONObject(i)?.let { AppAgent.isImage(it.optString("name"), it.optString("mime")) } == true }
        if (!imageEnabled && hasImages) localOcr()
        val body = request.toJson().put("actions", JSONArray().put("files"))
            .put("files", files).put("input_types", if (imageEnabled) JSONArray().put("text").put("image") else JSONArray().put("text"))
        var payload = agentResponse(body, handle)
        if (payload.optBoolean("needs_local_ocr")) {
            if (!imageEnabled) error("本地识别后仍无法处理附件，请重新导入。")
            localOcr()
            payload = agentResponse(body.put("files", files).put("input_types", JSONArray().put("text")), handle)
            if (payload.optBoolean("needs_local_ocr")) error("无法处理图片，请换清晰图片后重试。")
        }
        if (!payload.optBoolean("handled")) throw IllegalStateException("未识别出文件操作")
        handle.checkActive()
        val outputs = payload.optJSONArray("files") ?: JSONArray()
        for (i in 0 until outputs.length()) {
            onEvent(JSONObject().put("type", "agent_file").put("file", outputs.getJSONObject(i)))
            handle.checkActive()
        }
        val answer = payload.optString("answer", "文件草稿已生成，请选择保存位置。")
        onEvent(JSONObject().put("type", "answer").put("delta", answer))
        return ChatStreamOutcome(answer, null, "file_tool", emptyList(), emptyList(), payload.optJSONObject("usage") ?: JSONObject(), null, emptyList(), "[]")
    }

    private fun agentResponse(body: JSONObject, handle: StreamHandle): JSONObject {
        handle.checkActive()
        val connection = (URL("$baseUrl/api/agent/run").openConnection() as HttpURLConnection).apply {
            requestMethod = "POST"; connectTimeout = 15_000; readTimeout = 120_000; doOutput = true
            setRequestProperty("Content-Type", "application/json; charset=utf-8")
        }
        handle.connection = connection
        try {
            handle.checkActive()
            connection.outputStream.use { it.write(body.toString().toByteArray(StandardCharsets.UTF_8)) }
            if (connection.responseCode !in 200..299) throw ChatHttpException(connection.responseCode)
            return connection.inputStream.bufferedReader(StandardCharsets.UTF_8).use { JSONObject(it.readText()) }
        } finally { connection.disconnect(); handle.connection = null }
    }

    /** Probe once per backend instance; unknown or failed probes keep legacy delivery safe. */
    private fun ensureCapabilities(handle: StreamHandle): List<String> {
        if (capabilitiesChecked) return supportedCapabilities
        synchronized(this) {
            if (capabilitiesChecked) return supportedCapabilities
            val known = setOf(
                "ticket_fare_availability_v1",
                "agent_v2",
                "rail_code_lookup_v1",
                "display_schema_v2",
                "ui_context_v1",
                "station_screen_v2",
                "rail_news_v1",
                "rail_route_v2",
                "raillog_v1",
                "ocr_extract_v1",
                "spotting_window_v1",
                "transfer_plan_v1",
                "memory_v2",
                "assistant_profile_v1",
                "assistant_personality_v1",
                "prompt_bundle_v1",
                "interaction_timing_v1",
            )
            val probe = (URL("$baseUrl/api/sessions").openConnection() as HttpURLConnection).apply {
                connectTimeout = 4_000; readTimeout = 4_000; requestMethod = "GET"
            }
            handle.connection = probe
            try {
                handle.checkActive()
                if (probe.responseCode in 200..299) {
                    val json = probe.inputStream.bufferedReader(StandardCharsets.UTF_8).use { JSONObject(it.readText()) }
                    val values = json.optJSONArray("supported_client_capabilities")
                    supportedCapabilities = (0 until (values?.length() ?: 0))
                        .mapNotNull { values?.optString(it)?.takeIf { cap -> cap in known } }
                        .distinct()
                }
                capabilitiesChecked = true
            } catch (_: Exception) {
                handle.checkActive()
                supportedCapabilities = emptyList()
            } finally {
                handle.connection = null
                probe.disconnect()
            }
            return supportedCapabilities
        }
    }

    private fun readSseEvents(reader: BufferedReader, consume: (JSONObject) -> Unit) {
        val dataLines = mutableListOf<String>()
        fun dispatch(): Boolean {
            if (dataLines.isEmpty()) return false
            val payload = dataLines.joinToString("\n")
            dataLines.clear()
            val event = runCatching { JSONObject(payload) }.getOrElse {
                Log.w("RailFanChat", "Ignored malformed SSE JSON")
                return false
            }
            consume(event)
            return event.optString("type") == "done"
        }
        while (true) {
            val line = reader.readLine() ?: break
            if (line.isEmpty()) {
                // The final snapshot is authoritative even if the connection stays open.
                if (dispatch()) return
            } else if (!line.startsWith(":")) {
                when {
                    line.startsWith("data:") -> dataLines += line.removePrefix("data:").removePrefix(" ")
                    line.startsWith("data ") -> dataLines += line.removePrefix("data ")
                }
            }
        }
        dispatch()
    }

    private fun stringArray(array: JSONArray?): List<String> {
        if (array == null) return emptyList()
        return (0 until array.length()).mapNotNull { index -> array.opt(index)?.takeUnless { it == JSONObject.NULL }?.toString() }
    }
}

class ChatHttpException(
    val statusCode: Int,
    val serverMessage: String? = null,
    val errorId: String? = null,
    val errorType: String? = null,
    val errorDetail: String? = null,
) : Exception(serverMessage?.let { "HTTP $statusCode: $it" } ?: "HTTP $statusCode")

private fun JSONObject.string(key: String): String? =
    opt(key)?.takeUnless { it == JSONObject.NULL }?.toString()?.takeIf(String::isNotEmpty)

/** Live frames and the durable outcome must decode the same SSE text. */
internal fun JSONObject.streamText(type: String = optString("type")): String? = when (type) {
    "answer", "delta" -> string("delta").orEmpty()
    "think", "thinking" -> string("delta") ?: string("thinking").orEmpty()
    "replace" -> string("text").orEmpty()
    else -> null
}
