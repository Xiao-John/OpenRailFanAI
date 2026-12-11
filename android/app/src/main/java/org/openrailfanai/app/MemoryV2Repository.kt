package org.openrailfanai.app

import org.json.JSONArray
import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URL
import java.net.URLEncoder
import java.time.LocalDate
import java.time.ZoneId

internal data class MemorySettings(
    val enabled: Boolean,
    val revision: Long,
    val schemaVersion: Int,
    val advancedEnabled: Boolean = false,
    val crossSessionEnabled: Boolean = false,
)

internal data class MemoryRecordItem(
    val id: String,
    val kind: String,
    val text: String,
    val tags: List<String>,
    val source: String,
    val scope: String,
    val sessionId: String?,
    val validFrom: String?,
    val expiresAt: String?,
    val semanticKey: String?,
    val archived: Boolean,
    val revision: Int,
    val createdAt: String?,
    val updatedAt: String?,
    val evidence: List<String> = emptyList(),
    val undoAvailable: Boolean = false,
)

internal data class MemoryRecordsList(
    val records: List<MemoryRecordItem>,
    val revision: Long,
)

internal data class MemoryDraftResponse(
    val draftId: String,
    val operation: String,
    val recordId: String?,
    val expectedRevision: Int?,
    val fields: JSONObject,
    val status: String,
    val editableFields: List<String>,
)

internal data class MemoryConfirmResponse(
    val status: String,
    val record: MemoryRecordItem?,
    val storeRevision: Long,
)

internal data class MemorySummaryResponse(
    val summary: String,
    val revision: Long,
    val recordsRead: Int,
)

internal class MemoryConflictException(message: String) : IllegalStateException(message)

/**
 * Loopback HTTP client for `/api/memory/v2` (see docs/v2-memory-api.md).
 * All mutations follow the explicit draft -> confirm protocol and never use legacy `personal_memory`.
 */
internal class MemoryV2Repository(private val baseUrl: String) {
    private val base = baseUrl.trim().trimEnd('/')
    @Volatile private var activeSummaryConnection: HttpURLConnection? = null

    fun cancelSummary() {
        activeSummaryConnection?.disconnect()
    }

    fun getSettings(): MemorySettings {
        return parseSettings(requestJson("GET", "/api/memory/v2/settings"))
    }

    fun setEnabled(enabled: Boolean, confirmed: Boolean = true): MemorySettings {
        val body = JSONObject().put("enabled", enabled).put("confirmed", confirmed)
        return parseSettings(requestJson("PATCH", "/api/memory/v2/settings", body))
    }

    fun setAdvancedEnabled(enabled: Boolean): MemorySettings {
        val body = JSONObject().put("advanced_enabled", enabled).put("confirmed", true)
        return parseSettings(requestJson("PATCH", "/api/memory/v2/settings", body))
    }

    fun setCrossSessionEnabled(enabled: Boolean): MemorySettings {
        val body = JSONObject().put("cross_session_enabled", enabled).put("confirmed", true)
        return parseSettings(requestJson("PATCH", "/api/memory/v2/settings", body))
    }

    fun automaticStatus(): JSONObject = requestJson("GET", "/api/memory/v2/automatic")

    fun retractSources(sessionId: String, sourceIds: List<String>) {
        if (sourceIds.isEmpty()) return
        sourceIds.distinct().chunked(120).forEach { batch ->
            requestJson("POST", "/api/memory/v2/sources/retract", JSONObject()
                .put("session_id", sessionId).put("source_ids", JSONArray(batch)))
        }
    }

    fun resumeAutomatic(llmSpec: JSONObject?): JSONObject = requestJson("POST", "/api/memory/v2/automatic/run", llmSpec ?: JSONObject())

    fun undoAutomatic(record: MemoryRecordItem, sessionId: String?): Long {
        val body = JSONObject().put("expected_revision", record.revision).put("confirmed", true)
        (record.sessionId ?: sessionId)?.let { body.put("session_id", it) }
        return requestJson("POST", "/api/memory/v2/records/${URLEncoder.encode(record.id, "UTF-8")}/undo", body).getLong("store_revision")
    }

    private fun parseSettings(json: JSONObject) = MemorySettings(
        enabled = json.optBoolean("enabled", false),
        revision = json.optLong("revision", 0L),
        schemaVersion = json.optInt("schema_version", 1),
        advancedEnabled = json.optBoolean("advanced_enabled", false),
        crossSessionEnabled = json.optBoolean("cross_session_enabled", false),
    )

    fun listRecords(sessionId: String? = null, includeArchived: Boolean = false): MemoryRecordsList {
        val params = mutableListOf<String>()
        sessionId?.takeIf(String::isNotBlank)?.let {
            params.add("session_id=${URLEncoder.encode(it, "UTF-8")}")
        }
        if (includeArchived) params.add("include_archived=true")
        val suffix = if (params.isEmpty()) "" else "?" + params.joinToString("&")
        val json = requestJson("GET", "/api/memory/v2/records$suffix")
        return MemoryRecordsList(
            records = parseRecordsArray(json.optJSONArray("records")),
            revision = json.optLong("revision", 0L),
        )
    }

    fun proposeDraft(
        sessionId: String,
        operation: String,
        recordId: String? = null,
        expectedRevision: Int? = null,
        fields: JSONObject = JSONObject(),
    ): MemoryDraftResponse {
        val body = JSONObject()
            .put("session_id", sessionId.ifBlank { "default" })
            .put("operation", operation)
            .put("fields", fields)
        if (!recordId.isNullOrBlank()) body.put("record_id", recordId)
        if (expectedRevision != null) body.put("expected_revision", expectedRevision)
        val json = requestJson("POST", "/api/memory/v2/drafts", body)
        return parseDraft(json)
    }

    fun confirmDraft(
        draftId: String,
        sessionId: String,
        confirmed: Boolean = true,
        edits: JSONObject = JSONObject(),
    ): MemoryConfirmResponse {
        val body = JSONObject()
            .put("session_id", sessionId.ifBlank { "default" })
            .put("confirmed", confirmed)
            .put("edits", edits)
        val encoded = URLEncoder.encode(draftId, "UTF-8")
        val json = requestJson("POST", "/api/memory/v2/drafts/$encoded/confirm", body)
        return MemoryConfirmResponse(
            status = json.optString("status", "saved"),
            record = json.optJSONObject("record")?.let(::parseRecord),
            storeRevision = json.optLong("store_revision", 0L),
        )
    }

    fun createAndConfirm(
        sessionId: String,
        text: String,
        kind: String = "note",
        source: String = "user",
        scope: String = "global",
        tags: List<String> = emptyList(),
        expiresAt: String? = null,
    ): MemoryConfirmResponse {
        val cleanText = text.trim()
        require(cleanText.isNotBlank() && cleanText.length <= 2100) { "每条记忆需为 1–2100 字，请先精简内容" }
        val fields = JSONObject()
            .put("kind", kind)
            .put("text", cleanText)
            .put("source", source.take(100))
            .put("scope", scope)
        if (scope == "session" && sessionId.isNotBlank()) {
            fields.put("session_id", sessionId)
        }
        if (tags.isNotEmpty()) {
            fields.put("tags", JSONArray(tags.take(16)))
        }
        val normalizedExpiry = normalizeExpiryIso(expiresAt)
        if (kind == "plan") {
            require(!normalizedExpiry.isNullOrBlank()) { "计划类记忆必须提供有效截止日期（如 2026-12-31）" }
            fields.put("expires_at", normalizedExpiry)
        } else if (!normalizedExpiry.isNullOrBlank()) {
            fields.put("expires_at", normalizedExpiry)
        }
        val draft = proposeDraft(sessionId = sessionId, operation = "create", fields = fields)
        return confirmDraft(draftId = draft.draftId, sessionId = sessionId, confirmed = true)
    }

    fun updateAndConfirm(
        sessionId: String,
        recordId: String,
        expectedRevision: Int,
        fields: JSONObject,
    ): MemoryConfirmResponse {
        val draft = proposeDraft(
            sessionId = sessionId,
            operation = "update",
            recordId = recordId,
            expectedRevision = expectedRevision,
            fields = fields,
        )
        return confirmDraft(draftId = draft.draftId, sessionId = sessionId, confirmed = true)
    }

    fun deleteAndConfirm(sessionId: String, recordId: String, expectedRevision: Int): MemoryConfirmResponse {
        val draft = proposeDraft(
            sessionId = sessionId,
            operation = "delete",
            recordId = recordId,
            expectedRevision = expectedRevision,
            fields = JSONObject(),
        )
        return confirmDraft(draftId = draft.draftId, sessionId = sessionId, confirmed = true)
    }

    fun archiveAndConfirm(sessionId: String, recordId: String, expectedRevision: Int): MemoryConfirmResponse {
        val draft = proposeDraft(
            sessionId = sessionId,
            operation = "archive",
            recordId = recordId,
            expectedRevision = expectedRevision,
            fields = JSONObject(),
        )
        return confirmDraft(draftId = draft.draftId, sessionId = sessionId, confirmed = true)
    }

    fun clear(confirmed: Boolean = true): JSONObject {
        return requestJson("POST", "/api/memory/v2/clear", JSONObject().put("confirmed", confirmed))
    }

    fun exportJson(): String {
        return requestJson("GET", "/api/memory/v2/export").toString(2)
    }

    fun summarize(
        spec: JSONObject,
        sessionId: String? = null,
        expectedRevision: Long? = null,
    ): MemorySummaryResponse {
        require(spec.optString("model").isNotBlank()) { "请先选择并保存当前对话模型" }
        val body = JSONObject(spec.toString())
            .put("memory_mode", "local")
        body.remove("personal_memory")
        body.remove("records")
        body.remove("input_types")
        if (!sessionId.isNullOrBlank()) body.put("session_id", sessionId)
        if (expectedRevision != null) body.put("expected_revision", expectedRevision)
        val conn = openConnection("POST", "/api/memory/v2/summary", readTimeoutMs = 95_000)
        activeSummaryConnection = conn
        try {
            conn.doOutput = true
            conn.outputStream.use { it.write(body.toString().toByteArray(Charsets.UTF_8)) }
            val code = conn.responseCode
            val text = (if (code in 200..299) conn.inputStream else conn.errorStream)
                ?.bufferedReader()?.use { it.readText() }.orEmpty()
            if (code !in 200..299) {
                val detail = extractDetail(text)
                if (code == 409) throw MemoryConflictException(detail.ifBlank { "记忆在总结期间发生变更，已丢弃旧摘要，请刷新重试。" })
                throw IllegalStateException(when (code) {
                    413 -> detail.ifBlank { "当前模型窗口不足以完整读取记忆，请更换更大窗口模型或整理记忆。" }
                    422 -> detail.ifBlank { "记忆总结请求参数无效。" }
                    502 -> detail.ifBlank { "模型未返回完整总结，请重试。" }
                    503 -> detail.ifBlank { "当前模型暂不可用，请检查模型设置。" }
                    504 -> detail.ifBlank { "记忆总结超时，请稍后重试。" }
                    else -> detail.ifBlank { "生成总结失败（HTTP $code）" }
                })
            }
            val result = JSONObject(text)
            return MemorySummaryResponse(
                summary = result.optString("summary"),
                revision = result.optLong("revision", expectedRevision ?: 0L),
                recordsRead = result.optInt("records_read", 0),
            )
        } finally {
            conn.disconnect()
            if (activeSummaryConnection === conn) activeSummaryConnection = null
        }
    }

    private fun openConnection(method: String, path: String, readTimeoutMs: Int = 15_000): HttpURLConnection {
        val conn = URL(base + path).openConnection() as HttpURLConnection
        conn.requestMethod = method
        conn.connectTimeout = 10_000
        conn.readTimeout = readTimeoutMs
        conn.setRequestProperty("Accept", "application/json")
        if (method != "GET") {
            conn.setRequestProperty("Content-Type", "application/json; charset=utf-8")
        }
        return conn
    }

    private fun requestJson(method: String, path: String, body: JSONObject? = null): JSONObject {
        val conn = openConnection(method, path)
        try {
            if (body != null) {
                conn.doOutput = true
                conn.outputStream.use { it.write(body.toString().toByteArray(Charsets.UTF_8)) }
            }
            val code = conn.responseCode
            val text = (if (code in 200..299) conn.inputStream else conn.errorStream)
                ?.bufferedReader()?.use { it.readText() }.orEmpty()
            if (code !in 200..299) {
                val detail = extractDetail(text)
                if (code == 409) throw MemoryConflictException(detail.ifBlank { "记忆已被更新，请刷新后重试。" })
                throw IllegalStateException(detail.ifBlank { "记忆操作失败（HTTP $code）" })
            }
            return if (text.isBlank()) JSONObject() else JSONObject(text)
        } finally {
            conn.disconnect()
        }
    }

    companion object {
        private val DATE_ONLY_REGEX = Regex("^\\d{4}-\\d{2}-\\d{2}$")

        /**
         * Per docs/v2-memory-api.md, plain YYYY-MM-DD is parsed as UTC midnight by the server.
         * Convert a user-entered local date to end-of-day (+1 day 00:00:00 in Asia/Shanghai) so
         * "expires on 2026-12-31" remains valid throughout that local day.
         */
        fun normalizeExpiryIso(raw: String?): String? {
            val trimmed = raw?.trim().orEmpty()
            if (trimmed.isEmpty()) return null
            if (DATE_ONLY_REGEX.matches(trimmed)) {
                return runCatching {
                    val nextDay = LocalDate.parse(trimmed).plusDays(1)
                    nextDay.atStartOfDay(ZoneId.of("Asia/Shanghai")).toOffsetDateTime().toString()
                }.getOrDefault(trimmed)
            }
            return trimmed
        }

        fun extractDetail(text: String): String {
            return runCatching {
                val json = JSONObject(text)
                val detail = json.opt("detail")
                when (detail) {
                    is String -> detail
                    is JSONArray -> (0 until detail.length()).mapNotNull {
                        detail.optJSONObject(it)?.optString("msg")?.takeIf(String::isNotBlank)
                    }.joinToString("；")
                    else -> ""
                }
            }.getOrDefault("")
        }

        fun parseRecordsArray(array: JSONArray?): List<MemoryRecordItem> {
            if (array == null) return emptyList()
            return buildList {
                for (i in 0 until array.length()) {
                    array.optJSONObject(i)?.let { add(parseRecord(it)) }
                }
            }
        }

        fun parseRecord(json: JSONObject): MemoryRecordItem {
            val tags = buildList {
                val arr = json.optJSONArray("tags")
                if (arr != null) {
                    for (i in 0 until arr.length()) {
                        arr.optString(i).takeIf(String::isNotBlank)?.let(::add)
                    }
                }
            }
            return MemoryRecordItem(
                id = json.optString("id"),
                kind = json.optString("kind", "note"),
                text = json.optString("text"),
                tags = tags,
                source = json.optString("source", "user"),
                scope = json.optString("scope", "global"),
                sessionId = json.optString("session_id").takeIf(String::isNotBlank),
                validFrom = json.optString("valid_from").takeIf(String::isNotBlank),
                expiresAt = json.optString("expires_at").takeIf(String::isNotBlank),
                semanticKey = json.optString("semantic_key").takeIf(String::isNotBlank),
                archived = json.optBoolean("archived", false),
                revision = json.optInt("revision", 1),
                createdAt = json.optString("created_at").takeIf(String::isNotBlank),
                updatedAt = json.optString("updated_at").takeIf(String::isNotBlank),
                evidence = buildList {
                    val items = json.optJSONArray("evidence") ?: JSONArray()
                    for (index in 0 until items.length()) {
                        val item = items.optJSONObject(index) ?: continue
                        val quote = item.optString("quote")
                        if (quote.isNotBlank()) add("“$quote” · 会话 ${item.optString("session_id").take(8)} · ${item.optString("observed_at").take(10)}")
                    }
                },
                undoAvailable = json.optBoolean("undo_available", false),
            )
        }

        fun parseDraft(json: JSONObject): MemoryDraftResponse {
            val editable = buildList {
                val arr = json.optJSONArray("editable_fields")
                if (arr != null) {
                    for (i in 0 until arr.length()) {
                        arr.optString(i).takeIf(String::isNotBlank)?.let(::add)
                    }
                }
            }
            return MemoryDraftResponse(
                draftId = json.optString("draft_id"),
                operation = json.optString("operation", "create"),
                recordId = json.optString("record_id").takeIf(String::isNotBlank),
                expectedRevision = if (json.has("expected_revision") && !json.isNull("expected_revision")) json.optInt("expected_revision") else null,
                fields = json.optJSONObject("fields") ?: JSONObject(),
                status = json.optString("status", "pending_confirmation"),
                editableFields = editable,
            )
        }

        fun kindLabel(kind: String): String = when (kind) {
            "preference" -> "偏好"
            "profile" -> "资料"
            "plan" -> "计划"
            else -> "备注"
        }

        fun operationLabel(operation: String): String = when (operation) {
            "create" -> "新增记忆"
            "update" -> "更新记忆"
            "delete" -> "删除记忆"
            "archive" -> "归档记忆"
            else -> "记忆变更"
        }

        fun sourceLabel(source: String): String = when (source) {
            "user" -> "用户"
            "assistant" -> "助手回复"
            "agent_proposal" -> "AI 提议"
            "auto_memory" -> "自动记忆"
            else -> source.ifBlank { "用户" }
        }
    }
}
