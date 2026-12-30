package org.openrailfanai.app

import org.json.JSONArray
import org.json.JSONObject

/** Preserve the full transcript on disk and bound only the wire representation. */
internal fun historyText(text: String): String {
    if (text.length <= 16_000) return text
    val prefix = text.take(15_990).dropLastWhile { it.isHighSurrogate() }
    return prefix + "…[历史已截断]"
}

data class ChatMessage(val role: String, val content: String) {
    fun toJson() = JSONObject().put("role", role).put("content", historyText(content))
}

data class UiContextPayload(
    val sourcePage: String,
    val summary: String,
    val payload: JSONObject? = null,
) {
    companion object {
        fun restore(value: JSONObject): UiContextPayload = UiContextPayload(
            value.getString("source_page"), value.optString("summary"), value.optJSONObject("payload"),
        )
    }

    fun toJson(): JSONObject = JSONObject()
        .put("source_page", sourcePage)
        .put("summary", summary)
        .also { obj -> payload?.let { obj.put("payload", it) } }
}

data class ChatStreamRequest(
    val message: String,
    val history: List<ChatMessage> = emptyList(),
    val sessionId: String,
    val displayAction: JSONObject? = null,
    val llmSpec: JSONObject? = null,
    val clientCapabilities: List<String> = emptyList(),
    val agentFiles: JSONArray? = null,
    val memoryMode: String = "off",
    val memoryExcludeIds: List<String> = emptyList(),
    val thinkingEnabled: Boolean = false,
    val uiContext: UiContextPayload? = null,
    val memorySourceId: String? = null,
) {
    fun toJson(): JSONObject = JSONObject()
        .put("message", message)
        .put("history", JSONArray().also { array -> history.forEach { array.put(it.toJson()) } })
        .put("session_id", sessionId)
        .put("memory_mode", if (memoryMode == "local") "local" else "off")
        .put("thinking_enabled", thinkingEnabled)
        .put("client_capabilities", JSONArray().also { array -> clientCapabilities.distinct().forEach { array.put(it) } })
        .also { body ->
            memorySourceId?.let { body.put("memory_source_id", it) }
            if (memoryExcludeIds.isNotEmpty()) {
                body.put("memory_exclude_ids", JSONArray(memoryExcludeIds.distinct().take(64)))
            }
            displayAction?.let { body.put("display_action", it) }
            uiContext?.let { body.put("ui_context", it.toJson()) }
            llmSpec?.let { spec ->
                val keys = spec.keys()
                while (keys.hasNext()) { val key = keys.next(); body.put(key, spec.opt(key)) }
            }
            // Explicit per-turn thinking toggle always wins over any provider default field.
            body.put("thinking_enabled", thinkingEnabled)
        }
}

data class MemoryContextRef(
    val id: String,
    val revision: Int,
    val kind: String,
    val source: String,
) {
    fun toJson(): JSONObject = JSONObject()
        .put("id", id)
        .put("revision", revision)
        .put("kind", kind)
        .put("source", source)
}

data class MemoryContextInfo(
    val mode: String = "off",
    val enabled: Boolean = false,
    val revision: Long? = null,
    val refs: List<MemoryContextRef> = emptyList(),
    val stale: Boolean = false,
    val meaning: String? = null,
    val sessionRefs: List<String> = emptyList(),
) {
    fun toJson(): JSONObject = JSONObject()
        .put("mode", mode)
        .put("enabled", enabled)
        .put("stale", stale)
        .put("refs", JSONArray().also { arr -> refs.forEach { arr.put(it.toJson()) } })
        .put("session_refs", JSONArray(sessionRefs))
        .also { obj ->
            revision?.let { obj.put("revision", it) }
            meaning?.let { obj.put("meaning", it) }
        }
}

object MemoryContextParser {
    fun parse(obj: JSONObject?): MemoryContextInfo? {
        if (obj == null) return null
        val stale = obj.optBoolean("stale", false)
        val refs = if (stale) emptyList() else buildList {
            val arr = obj.optJSONArray("refs")
            if (arr != null) {
                for (i in 0 until arr.length()) {
                    val item = arr.optJSONObject(i) ?: continue
                    val id = item.optString("id").takeIf(String::isNotBlank) ?: continue
                    add(
                        MemoryContextRef(
                            id = id,
                            revision = item.optInt("revision", 1),
                            kind = item.optString("kind", "note"),
                            source = item.optString("source", "user"),
                        )
                    )
                }
            }
        }
        return MemoryContextInfo(
            mode = obj.optString("mode", "off"),
            enabled = obj.optBoolean("enabled", false),
            revision = if (obj.has("revision") && !obj.isNull("revision")) obj.optLong("revision") else null,
            refs = refs,
            stale = stale,
            meaning = obj.optString("meaning").takeIf(String::isNotBlank),
            sessionRefs = if (stale) emptyList() else buildList {
                val sessions = obj.optJSONArray("session_refs") ?: JSONArray()
                for (index in 0 until sessions.length()) sessions.optString(index).takeIf(String::isNotBlank)?.let(::add)
            },
        )
    }
}

data class MemoryCandidateResult(
    val status: String,
    val draftId: String,
    val operation: String,
    val recordId: String?,
    val expectedRevision: Int?,
    val kind: String,
    val text: String,
    val tags: List<String>,
    val source: String,
    val scope: String,
    val sessionId: String?,
    val validFrom: String?,
    val expiresAt: String?,
    val semanticKey: String?,
    val archived: Boolean?,
    val editableFields: List<String>,
)

data class MemorySearchItem(
    val id: String,
    val kind: String,
    val text: String,
    val tags: List<String>,
    val source: String,
    val scope: String,
    val revision: Int,
    val expiresAt: String?,
    val matchedReasons: List<String>,
)

data class MemorySearchResult(
    val status: String,
    val revision: Long?,
    val items: List<MemorySearchItem>,
    val truncated: Boolean,
)

data class ScheduleStop(
    val stationNo: String?,
    val station: String?,
    val arriveTime: String?,
    val startTime: String?,
    val stopoverTime: String?,
)

data class ReformAlias(
    val old: String,
    val new: String,
    val origin: String? = null,
    val destination: String? = null,
    val effectiveDate: String? = null,
)

data class TrainMeta(
    val code: String?,
    val prefix: String? = null,
    val tier: String? = null,
    val tierLabel: String? = null,
    val maxSpeedKmh: Int? = null,
    val isEmu: Boolean? = null,
    val reformAlias: ReformAlias? = null,
)

data class ToolStep(
    val callId: String,
    val tool: String,
    val label: String,
    val status: String, // "running" | "ok" | "empty" | "error"
    val summary: String = "",
    val durationMs: Long? = null,
    val sources: List<String> = emptyList(),
) {
    fun toJson(): JSONObject = JSONObject()
        .put("call_id", callId)
        .put("tool", tool)
        .put("label", label)
        .put("status", status)
        .put("summary", summary)
        .also { obj ->
            durationMs?.let { obj.put("duration_ms", it) }
            if (sources.isNotEmpty()) obj.put("sources", JSONArray(sources))
        }
}

data class RailCodeAliasItem(
    val oldCode: String,
    val newCode: String,
    val origin: String? = null,
    val destination: String? = null,
    val effectiveDate: String? = null,
    val phase: String? = null,
    val direction: String? = null,
    val reusedWarning: Boolean = false,
    val newTier: String? = null,
    val newTierLabel: String? = null,
    val source: String? = null,
)

data class RailCodeAliasResult(
    val status: String,
    val query: String?,
    val ambiguous: Boolean,
    val items: List<RailCodeAliasItem>,
    val sources: List<String>,
    val note: String? = null,
)

data class StationScreenRow(
    val trainCode: String,
    val fromStation: String? = null,
    val toStation: String? = null,
    val arriveTime: String? = null,
    val departTime: String? = null,
    val platform: String? = null,
    val waitingRoom: String? = null,
    val trainModel: String? = null,
    val bureau: String? = null,
    val direction: String? = null, // "origin" | "pass" | "terminal" | null
    val statusText: String? = null,
    val trainMeta: TrainMeta? = null,
)

data class StationScreenResult(
    val status: String,
    val station: String?,
    val date: String?,
    val fetchedAt: String?,
    val total: Int,
    val rows: List<StationScreenRow>,
    val sources: List<String>,
    val note: String? = null,
    val error: String? = null,
)

data class RailRouteSegment(
    val lineName: String,
    val fromStation: String? = null,
    val toStation: String? = null,
    val distanceKm: Double? = null,
    val stations: List<String> = emptyList(),
)

data class RailRoutePoint(val latitude: Double, val longitude: Double)

data class RailRouteStop(
    val name: String,
    val telecode: String?,
    val cumulativeKm: Double?,
    val isVia: Boolean,
    val geometryIndex: Int?,
)

data class RailRouteOverlay(val role: String, val points: List<RailRoutePoint>)

data class RailRouteOption(
    val label: String,
    val route: RailRouteResult,
    val deltaKm: Double?,
    val sharedKm: Double?,
    val differenceNote: String?,
    val overlay: List<RailRouteOverlay>,
)

data class RailRouteResult(
    val status: String,
    val fromStation: String?,
    val toStation: String?,
    val mode: String, // "shortest" | "designated" | "compare"
    val modeLabel: String?,
    val lineName: String?,
    val totalDistanceKm: Double?,
    val segments: List<RailRouteSegment>,
    val stations: List<String>,
    val sources: List<String>,
    val note: String? = null,
    val error: String? = null,
    val mileageBasis: String? = null,
    val confident: Boolean = true,
    val partial: Boolean = false,
    val viaStations: List<String> = emptyList(),
    val stops: List<RailRouteStop> = emptyList(),
    val geometry: List<RailRoutePoint> = emptyList(),
    val options: List<RailRouteOption> = emptyList(),
)

data class RailLogEntry(
    val id: String = "",
    val date: String,
    val trainCode: String,
    val fromStation: String = "",
    val toStation: String = "",
    val emuNo: String? = null,
    val emuModel: String? = null,
    val mileageKm: Int? = null,
    val notes: String? = null,
    val trainMeta: TrainMeta? = null,
) {
    fun toJson(): JSONObject = JSONObject()
        .put("id", id)
        .put("date", date)
        .put("train_code", trainCode)
        .put("from_station", fromStation)
        .put("to_station", toStation)
        .also { obj ->
            emuNo?.takeIf(String::isNotBlank)?.let { obj.put("emu_no", it) }
            emuModel?.takeIf(String::isNotBlank)?.let { obj.put("emu_model", it) }
            mileageKm?.let { obj.put("mileage_km", it) }
            notes?.takeIf(String::isNotBlank)?.let { obj.put("notes", it) }
        }
}

data class RailLogSummaryResult(
    val status: String,
    val totalMileageKm: Int,
    val totalTrips: Int,
    val uniqueStations: Int,
    val uniqueEmuModels: Int,
    val entries: List<RailLogEntry>,
    val sources: List<String>,
    val note: String? = null,
)

data class RailLogDraftResult(
    val status: String,
    val entry: RailLogEntry,
    val reason: String? = null,
    val sources: List<String> = emptyList(),
    val note: String? = null,
)

data class SpottingWindowItem(
    val time: String,
    val trainCode: String,
    val fromStation: String? = null,
    val toStation: String? = null,
    val emuNo: String? = null,
    val trainModel: String? = null,
    val direction: String? = null,
    val note: String? = null,
    val trainMeta: TrainMeta? = null,
)

data class SpottingWindowResult(
    val status: String,
    val location: String?,
    val date: String?,
    val windowLabel: String?,
    val spotSummary: String?,
    val items: List<SpottingWindowItem>,
    val sources: List<String>,
    val note: String? = null,
    val error: String? = null,
)

data class TransferLeg(
    val trainCode: String,
    val fromStation: String,
    val toStation: String,
    val departTime: String?,
    val arriveTime: String?,
    val duration: String? = null,
    val trainModel: String? = null,
    val priceSummary: String? = null,
    val distanceKm: Int? = null,
    val trainMeta: TrainMeta? = null,
)

data class TransferGap(
    val station: String,
    val minutes: Int?,
    val sameStation: Boolean = true,
    val riskWarning: String? = null,
)

data class TransferOption(
    val label: String? = null,
    val totalDuration: String? = null,
    val totalDistanceKm: Int? = null,
    val totalPriceSummary: String? = null,
    val legs: List<TransferLeg>,
    val gaps: List<TransferGap> = emptyList(),
    val riskWarning: String? = null,
)

data class TransferPlanResult(
    val status: String,
    val origin: String?,
    val destination: String?,
    val date: String?,
    val options: List<TransferOption>,
    val sources: List<String>,
    val note: String? = null,
    val error: String? = null,
)

data class ScheduleResult(
    val status: String,
    val trainCode: String?,
    val date: String?,
    val fromStation: String?,
    val toStation: String?,
    val startTime: String?,
    val arriveTime: String?,
    val duration: String?,
    val scheduleType: String?,
    val timeBasis: String?,
    val todayTimesAvailable: Boolean?,
    val sampleData: Boolean,
    val stops: List<ScheduleStop>,
    val sources: List<String>,
    val error: String?,
    val requestedTrainCode: String? = null,
    val trainMeta: TrainMeta? = null,
)

data class BatchScheduleResult(val status: String, val items: List<DisplayResult>)
data class RoutingResult(val status: String, val query: String?, val focusDate: String?, val timeSemantics: String?, val records: List<JSONObject>, val sources: List<String>, val sampleData: Boolean, val queryKind: String? = null, val trainMeta: TrainMeta? = null)
data class EmptyResult(val status: String, val date: String?, val query: String?, val historicalRecords: List<JSONObject>, val sources: List<String>)
data class ErrorResult(
    val status: String,
    val message: String?,
    val category: String?,
    val tool: String?,
    val errorId: String? = null,
    val errorType: String? = null,
    val errorDetail: String? = null,
)
data class UnsupportedResult(val kind: String?, val status: String?, val schemaVersion: Int?)
data class FarePrice(val seat: String, val amount: String?, val currency: String)
data class AvailabilitySeat(val seat: String, val availability: String?, val rawValue: String?, val status: String)
data class FareAvailability(val status: String, val seats: List<AvailabilitySeat>, val sources: List<String>,
    val fetchedAt: String?, val error: String?, val note: String?, val startTime: String?, val arriveTime: String?,
    val duration: String?, val timeDiscrepancy: List<String>)
data class FareResult(val status: String, val trainCode: String?, val date: String?,
    val fromStation: String?, val toStation: String?, val startTime: String?, val arriveTime: String?,
    val duration: String?, val prices: List<FarePrice>, val sources: List<String>,
    val fetchedAt: String?, val error: String?, val note: String, val fareBasis: String? = null,
    val fareStatus: String? = null, val fareError: String? = null, val availability: FareAvailability? = null,
    val trainMeta: TrainMeta? = null, val comparison: String? = null) {
    val priceStatus: String get() = fareStatus ?: status
    val priceError: String? get() = if (fareStatus == null) error else fareError
}

sealed interface DisplayResult
internal data class TrainComparisonDisplay(val value: TrainComparison) : DisplayResult
data class TrainScheduleDisplay(val value: ScheduleResult) : DisplayResult
data class TrainBatchDisplay(val value: BatchScheduleResult) : DisplayResult
data class RoutingDisplay(val value: RoutingResult) : DisplayResult
data class EmptyDisplay(val value: EmptyResult) : DisplayResult
data class ErrorDisplay(val value: ErrorResult) : DisplayResult
data class UnsupportedDisplay(val value: UnsupportedResult) : DisplayResult
data class TicketFareDisplay(val value: FareResult) : DisplayResult
data class RailCodeAliasDisplay(val value: RailCodeAliasResult) : DisplayResult
data class StationScreenDisplay(val value: StationScreenResult) : DisplayResult
data class RailNewsDisplay(val value: RailNewsResult) : DisplayResult
data class RailRouteDisplay(val value: RailRouteResult) : DisplayResult
data class RailLogSummaryDisplay(val value: RailLogSummaryResult) : DisplayResult
data class RailLogDraftDisplay(val value: RailLogDraftResult) : DisplayResult
data class SpottingWindowDisplay(val value: SpottingWindowResult) : DisplayResult
data class TransferPlanDisplay(val value: TransferPlanResult) : DisplayResult
data class MemoryCandidatesDisplay(val value: MemoryCandidateResult) : DisplayResult
data class MemoryResultsDisplay(val value: MemorySearchResult) : DisplayResult
data class PhotoSpotsDisplay(val snapshotJson: String) : DisplayResult
data class DataExportDisplay(val snapshotJson: String) : DisplayResult

data class ChatStreamOutcome(
    val answer: String,
    val error: String?,
    val intent: String?,
    val sources: List<String>,
    val displayResults: List<DisplayResult>,
    val usage: JSONObject,
    val latencyMs: Double?,
    val processLogs: List<String>,
    val displayResultsJson: String,
    val photoSpotJson: String? = null,
    val thinking: String = "",
    val toolSteps: List<ToolStep> = emptyList(),
    val answerPolicy: String? = null,
    val memoryContext: MemoryContextInfo? = null,
    val assistantProfile: JSONObject? = null,
    val assistantPersonality: JSONObject? = null,
    val errorId: String? = null,
    val errorType: String? = null,
    val errorDetail: String? = null,
)

object ToolStepParser {
    fun parseArray(array: JSONArray?): List<ToolStep> {
        if (array == null) return emptyList()
        return buildList {
            for (i in 0 until array.length()) {
                val obj = array.optJSONObject(i) ?: continue
                add(parse(obj))
            }
        }
    }

    fun parse(obj: JSONObject): ToolStep = ToolStep(
        callId = obj.optString("call_id").ifBlank { "step_${obj.optString("tool")}" },
        tool = obj.optString("tool", "tool"),
        label = obj.optString("label").ifBlank { obj.optString("tool", "工具查询") },
        status = obj.optString("status", "ok"),
        summary = obj.optString("summary", ""),
        durationMs = if (obj.has("duration_ms") && !obj.isNull("duration_ms")) obj.optLong("duration_ms") else null,
        sources = obj.optJSONArray("sources").stringArray(),
    )

    fun toJsonArray(steps: List<ToolStep>): JSONArray = JSONArray().also { arr ->
        steps.forEach { arr.put(it.toJson()) }
    }
}

object DisplayResultParser {
    const val SCHEMA_VERSION = 1
    private val SUPPORTED_VERSIONS = setOf(1, 2)

    fun parseSingle(item: JSONObject): DisplayResult = parse(item)

    fun parseArray(array: JSONArray?): List<DisplayResult> = buildList {
        if (array == null) return@buildList
        for (index in 0 until array.length()) {
            val item = array.optJSONObject(index) ?: continue
            add(parse(item))
        }
    }

    private fun parse(item: JSONObject): DisplayResult {
        val kind = item.optString("kind").takeIf(String::isNotEmpty)
        val status = item.optString("status").takeIf(String::isNotEmpty)
        val version = if (item.has("schema_version")) item.optInt("schema_version", -1) else SCHEMA_VERSION
        if (version !in SUPPORTED_VERSIONS) return UnsupportedDisplay(UnsupportedResult(kind, status, version))
        return when (kind) {
            "train_comparison" -> TrainComparison.parse(item)?.let(::TrainComparisonDisplay)
                ?: UnsupportedDisplay(UnsupportedResult(kind, status, version))
            "train_schedule" -> TrainScheduleDisplay(schedule(item))
            "ticket_fare" -> fare(item)?.let(::TicketFareDisplay)
                ?: UnsupportedDisplay(UnsupportedResult(kind, status, version))
            "train_schedule_batch" -> TrainBatchDisplay(
                BatchScheduleResult(status ?: "unknown", parseArray(item.optJSONArray("items")))
            )
            "emu_routing" -> RoutingDisplay(
                RoutingResult(status ?: "unknown", item.string("query"), item.string("focus_date"),
                    item.string("time_semantics"), item.objectArray("records"), item.stringArray("sources"), item.optBoolean("sample_data"), item.string("query_kind"), parseTrainMeta(item.optJSONObject("train_meta")))
            )
            "rail_code_alias" -> RailCodeAliasDisplay(aliasCard(item))
            "station_screen" -> StationScreenDisplay(stationScreen(item))
            "rail_news" -> RailNewsDisplay(RailNewsResult.parse(item))
            "rail_route" -> RailRouteDisplay(railRoute(item))
            "data_export" -> DataExportDisplay(item.toString())
            "raillog_summary" -> RailLogSummaryDisplay(railLogSummary(item))
            "raillog_draft" -> RailLogDraftDisplay(railLogDraft(item))
            "spotting_window" -> SpottingWindowDisplay(spottingWindow(item))
            "transfer_plan" -> TransferPlanDisplay(transferPlan(item))
            "memory_candidates" -> MemoryCandidatesDisplay(memoryCandidates(item))
            "memory_results" -> MemoryResultsDisplay(memoryResults(item))
            "photo_spots" -> {
                val searchObj = JSONObject().apply {
                    put("available", true)
                    put("clean_spots", item.optJSONArray("clean_spots") ?: JSONArray())
                    put("items", item.optJSONArray("items") ?: JSONArray())
                }
                val snap = JSONObject().apply {
                    put("scope", item.optString("scope"))
                    put("search", searchObj)
                    put("documents", item.optJSONArray("documents") ?: JSONArray())
                }
                PhotoSpotsDisplay(snap.toString())
            }
            "empty" -> EmptyDisplay(
                EmptyResult(status ?: "unknown", item.string("date"), item.string("query"), item.objectArray("historical_records"), item.stringArray("sources"))
            )
            "error" -> ErrorDisplay(
                ErrorResult(
                    status ?: "failed",
                    item.string("message"),
                    item.string("category"),
                    item.string("tool"),
                    item.string("error_id"),
                    item.string("error_type"),
                    item.string("error_detail") ?: item.string("detail"),
                ),
            )
            else -> UnsupportedDisplay(UnsupportedResult(kind, status, version))
        }
    }

    private fun parseTrainMeta(obj: JSONObject?): TrainMeta? {
        if (obj == null) return null
        val aliasObj = obj.optJSONObject("reform_alias")
        val alias = aliasObj?.let {
            val old = it.string("old")
            val newCode = it.string("new")
            if (old != null && newCode != null) {
                ReformAlias(old, newCode, it.string("origin"), it.string("destination"), it.string("effective_date"))
            } else null
        }
        return TrainMeta(
            code = obj.string("code"),
            prefix = obj.string("prefix"),
            tier = obj.string("tier"),
            tierLabel = obj.string("tier_label"),
            maxSpeedKmh = if (obj.has("max_speed_kmh") && !obj.isNull("max_speed_kmh")) obj.optInt("max_speed_kmh") else null,
            isEmu = if (obj.has("is_emu") && !obj.isNull("is_emu")) obj.optBoolean("is_emu") else null,
            reformAlias = alias,
        )
    }

    private fun aliasCard(item: JSONObject): RailCodeAliasResult = RailCodeAliasResult(
        status = item.optString("status", "success"),
        query = item.string("query"),
        ambiguous = item.optBoolean("ambiguous", false),
        items = item.optJSONArray("items").objectArray().mapNotNull { row ->
            val oldCode = row.string("old_code") ?: return@mapNotNull null
            val newCode = row.string("new_code") ?: return@mapNotNull null
            RailCodeAliasItem(
                oldCode = oldCode,
                newCode = newCode,
                origin = row.string("origin"),
                destination = row.string("destination"),
                effectiveDate = row.string("effective_date"),
                phase = row.string("phase"),
                direction = row.string("direction"),
                reusedWarning = row.optBoolean("reused_warning", false),
                newTier = row.string("new_tier"),
                newTierLabel = row.string("new_tier_label"),
                source = row.string("source"),
            )
        },
        sources = item.stringArray("sources"),
        note = item.string("note"),
    )

    internal fun stationScreen(item: JSONObject): StationScreenResult {
        val rawRows = item.optJSONArray("rows") ?: item.optJSONArray("trains")
        val rows = rawRows.objectArray().mapNotNull { row ->
            val code = row.string("train_code") ?: row.string("code") ?: return@mapNotNull null
            StationScreenRow(
                trainCode = code,
                fromStation = row.string("from_station") ?: row.string("origin"),
                toStation = row.string("to_station") ?: row.string("destination") ?: row.string("terminal"),
                arriveTime = row.string("arrive_time") ?: row.string("arrival_time"),
                departTime = row.string("depart_time") ?: row.string("start_time") ?: row.string("departure_time"),
                platform = row.string("platform") ?: row.string("ticket_gate"),
                waitingRoom = row.string("waiting_room") ?: row.string("wicket"),
                trainModel = row.string("train_model") ?: row.string("emu_type") ?: row.string("model"),
                bureau = row.string("bureau") ?: row.string("depot"),
                direction = row.string("direction") ?: row.string("stop_type"),
                statusText = row.string("status_text") ?: row.string("state"),
                trainMeta = parseTrainMeta(row.optJSONObject("train_meta")),
            )
        }
        return StationScreenResult(
            status = item.optString("status", if (rows.isNotEmpty()) "success" else "empty"),
            station = item.string("station") ?: item.string("station_name"),
            date = item.string("date"),
            fetchedAt = item.string("fetched_at"),
            total = if (item.has("total") && !item.isNull("total")) item.optInt("total", rows.size) else rows.size,
            rows = rows,
            sources = item.stringArray("sources"),
            note = item.string("note"),
            error = item.string("error"),
        )
    }

    private fun routeGeometry(raw: JSONArray?): List<RailRoutePoint> {
        if (raw == null || raw.length() !in 2..256) return emptyList()
        // Never remove individual vertices. That would silently shift every
        // station's geometry_index and join distant points across a gap.
        val points = List(raw.length()) { i ->
            val pair = raw.optJSONArray(i) ?: return emptyList()
            if (pair.length() != 2) return emptyList()
            val lat = (pair.opt(0) as? Number)?.toDouble() ?: return emptyList()
            val lon = (pair.opt(1) as? Number)?.toDouble() ?: return emptyList()
            if (lat !in -90.0..90.0 || lon !in -180.0..180.0) return emptyList()
            RailRoutePoint(lat, lon)
        }
        return points.takeIf { it.any { point -> point != points.first() } }.orEmpty()
    }

    private fun routeOverlay(raw: JSONArray?): List<RailRouteOverlay> {
        if (raw == null || raw.length() !in 1..128 ||
            raw.optJSONObject(0)?.string("role") !in setOf("baseline", "shared")) return emptyList()
        var count = 0
        return List(raw.length()) { index ->
            val part = raw.optJSONObject(index) ?: return emptyList()
            val role = part.string("role") ?: return emptyList()
            if (role !in setOf("shared", "baseline", "alternative")) return emptyList()
            val points = routeGeometry(part.optJSONArray("points"))
            count += points.size
            if (points.isEmpty() || count > 640) return emptyList()
            RailRouteOverlay(role, points)
        }
    }

    internal fun railRoute(item: JSONObject, allowCompare: Boolean = true): RailRouteResult {
        fun JSONObject.kilometers(vararg keys: String): Double? = keys.firstNotNullOfOrNull { key ->
            if (has(key) && !isNull(key)) optDouble(key, Double.NaN).takeIf { it.isFinite() && it >= 0 } else null
        }
        val nodes = item.optJSONArray("nodes").objectArray().filter { !it.string("station").isNullOrBlank() }
        val stations = item.stringArray("stations").ifEmpty { nodes.mapNotNull { it.string("station") } }
        val legacySegments = item.optJSONArray("segments").objectArray().mapNotNull { seg ->
            val name = seg.string("line_name") ?: seg.string("name") ?: return@mapNotNull null
            RailRouteSegment(
                lineName = name,
                fromStation = seg.string("from_station") ?: seg.string("start"),
                toStation = seg.string("to_station") ?: seg.string("end"),
                distanceKm = seg.kilometers("distance_km"),
                stations = seg.stringArray("stations"),
            )
        }
        // V2 cards carry ordered topology nodes; the incoming line and distance
        // belong to the edge ending at each node. Keep every station visible.
        val segments = legacySegments.ifEmpty {
            nodes.zipWithNext { from, to ->
                RailRouteSegment(
                    lineName = to.string("line") ?: item.string("line_name") ?: "未命名线路",
                    fromStation = from.string("station"),
                    toStation = to.string("station"),
                    distanceKm = to.kilometers("segment_km"),
                    stations = listOfNotNull(from.string("station"), to.string("station")),
                )
            }
        }
        val mode = when (item.string("mode")) {
            "compare" -> if (allowCompare) "compare" else "shortest"
            "designated", "designated_line" -> "designated"
            else -> "shortest"
        }
        val options: List<RailRouteOption> = if (mode == "compare") {
            val raw = item.optJSONArray("options")
            if (raw == null || raw.length() !in 2..3) emptyList() else buildList<RailRouteOption> {
                for (i in 0 until raw.length()) {
                    val option = raw.optJSONObject(i) ?: return@buildList clear()
                    val route = railRoute(option, allowCompare = false)
                    val base = firstOrNull()?.route
                    val comparable = base?.status == "success" && route.status == "success" &&
                        base.confident && route.confident && !base.partial && !route.partial &&
                        base.totalDistanceKm != null && route.totalDistanceKm != null &&
                        base.fromStation == route.fromStation && base.toStation == route.toStation &&
                        base.mileageBasis == "osm_track_geometry" && base.mileageBasis == route.mileageBasis
                    add(RailRouteOption(
                        label = option.string("label") ?: route.modeLabel.orEmpty(),
                        route = route,
                        deltaKm = (option.opt("delta_km") as? Number)?.toDouble()?.takeIf { comparable && it.isFinite() },
                        sharedKm = option.kilometers("shared_km").takeIf { comparable },
                        differenceNote = option.string("difference_note"),
                        overlay = if (comparable) routeOverlay(option.optJSONArray("overlay")) else emptyList(),
                    ))
                }
            }
        } else emptyList()
        val points = routeGeometry(item.optJSONArray("geometry"))
        val stops = nodes.map { node ->
            RailRouteStop(
                name = node.string("station").orEmpty(),
                telecode = node.string("telecode"),
                cumulativeKm = node.kilometers("cumulative_km").takeIf { node.optBoolean("cumulative_confirmed", true) },
                isVia = node.optBoolean("is_via"),
                geometryIndex = (node.opt("geometry_index") as? Number)?.let { index ->
                    index.toInt().takeIf { it in points.indices && it.toDouble() == index.toDouble() }
                },
            )
        }
        // The graph may omit dense intermediate anchors, never either terminus.
        val anchors = stops.mapNotNull { it.geometryIndex }
        val geometry = points.takeIf {
            stops.firstOrNull()?.geometryIndex == 0 && stops.lastOrNull()?.geometryIndex == points.lastIndex &&
                anchors.zipWithNext().all { (a, b) -> a < b }
        }.orEmpty()
        val status = item.string("status") ?: if (segments.isNotEmpty() || stations.isNotEmpty()) "success" else "empty"
        return RailRouteResult(
            status = status,
            fromStation = item.string("from_station") ?: item.string("origin"),
            toStation = item.string("to_station") ?: item.string("destination"),
            mode = mode,
            modeLabel = item.string("mode_label") ?: if (mode == "designated") "指定线路径路" else "铁路最短径路",
            lineName = item.string("line_name"),
            totalDistanceKm = item.kilometers("total_km", "total_distance_km", "distance_km"),
            segments = segments,
            stations = stations,
            sources = item.stringArray("sources"),
            note = item.string("note") ?: item.string("message")?.takeIf { status == "empty" },
            error = item.string("error") ?: item.stringArray("errors").joinToString("；").takeIf(String::isNotBlank)
                ?: item.string("message")?.takeIf { status in setOf("failed", "error") },
            mileageBasis = item.string("mileage_basis"),
            confident = item.optBoolean("total_km_confident", true),
            partial = item.optBoolean("is_partial", status == "partial"),
            viaStations = item.stringArray("via_stations").ifEmpty { stops.filter { it.isVia }.map { it.name } },
            stops = stops,
            geometry = geometry,
            options = options,
        )
    }

    internal fun railLogEntry(row: JSONObject): RailLogEntry = RailLogEntry(
        id = row.string("id").orEmpty(),
        date = row.string("date").orEmpty(),
        trainCode = row.string("train_code") ?: row.string("train") ?: "",
        fromStation = row.string("from_station") ?: row.string("origin") ?: "",
        toStation = row.string("to_station") ?: row.string("destination") ?: "",
        emuNo = row.string("emu_no"),
        emuModel = row.string("emu_model") ?: row.string("train_model"),
        mileageKm = row.string("mileage_km")?.toDoubleOrNull()?.toInt(),
        notes = row.string("notes") ?: row.string("note"),
        trainMeta = parseTrainMeta(row.optJSONObject("train_meta")),
    )

    internal fun railLogSummary(item: JSONObject): RailLogSummaryResult {
        val entries = item.optJSONArray("entries").objectArray().map(::railLogEntry)
        return RailLogSummaryResult(
            status = item.optString("status", "success"),
            totalMileageKm = item.optInt("total_mileage_km", entries.sumOf { it.mileageKm ?: 0 }),
            totalTrips = item.optInt("total_trips", entries.size),
            uniqueStations = item.optInt("unique_stations", entries.flatMap { listOf(it.fromStation, it.toStation) }.filter(String::isNotBlank).distinct().size),
            uniqueEmuModels = item.optInt("unique_emu_models", entries.mapNotNull { it.emuModel ?: it.emuNo }.filter(String::isNotBlank).distinct().size),
            entries = entries,
            sources = item.stringArray("sources"),
            note = item.string("note"),
        )
    }

    internal fun railLogDraft(item: JSONObject): RailLogDraftResult {
        val rawEntry = item.optJSONObject("entry") ?: item
        return RailLogDraftResult(
            status = item.optString("status", "pending_confirmation"),
            entry = railLogEntry(rawEntry),
            reason = item.string("reason"),
            sources = item.stringArray("sources"),
            note = item.string("note"),
        )
    }

    internal fun spottingWindow(item: JSONObject): SpottingWindowResult {
        val rows = (item.optJSONArray("items") ?: item.optJSONArray("trains")).objectArray().mapNotNull { row ->
            val code = row.string("train_code") ?: row.string("code") ?: return@mapNotNull null
            SpottingWindowItem(
                time = row.string("time") ?: row.string("pass_time") ?: row.string("depart_time") ?: row.string("arrive_time") ?: "—",
                trainCode = code,
                fromStation = row.string("from_station") ?: row.string("origin"),
                toStation = row.string("to_station") ?: row.string("destination"),
                emuNo = row.string("emu_no"),
                trainModel = row.string("train_model") ?: row.string("emu_type"),
                direction = row.string("direction"),
                note = row.string("note"),
                trainMeta = parseTrainMeta(row.optJSONObject("train_meta")),
            )
        }
        return SpottingWindowResult(
            status = item.optString("status", if (rows.isNotEmpty()) "success" else "empty"),
            location = item.string("location") ?: item.string("station") ?: item.string("spot_name"),
            date = item.string("date"),
            windowLabel = item.string("window_label") ?: item.string("window"),
            spotSummary = item.string("spot_summary"),
            items = rows,
            sources = item.stringArray("sources"),
            note = item.string("note"),
            error = item.string("error"),
        )
    }

    internal fun transferPlan(item: JSONObject): TransferPlanResult {
        val rawOptions = item.optJSONArray("options") ?: JSONArray().also { arr ->
            if (item.has("legs")) arr.put(item)
        }
        val options = rawOptions.objectArray().mapNotNull { opt ->
            val legs = opt.optJSONArray("legs").objectArray().mapNotNull { leg ->
                val code = leg.string("train_code") ?: leg.string("code") ?: return@mapNotNull null
                TransferLeg(
                    trainCode = code,
                    fromStation = leg.string("from_station") ?: leg.string("origin") ?: "—",
                    toStation = leg.string("to_station") ?: leg.string("destination") ?: "—",
                    departTime = leg.string("depart_time") ?: leg.string("start_time"),
                    arriveTime = leg.string("arrive_time"),
                    duration = leg.string("duration"),
                    trainModel = leg.string("train_model") ?: leg.string("emu_no"),
                    priceSummary = leg.string("price_summary") ?: leg.string("price"),
                    distanceKm = if (leg.has("distance_km") && !leg.isNull("distance_km")) leg.optInt("distance_km") else null,
                    trainMeta = parseTrainMeta(leg.optJSONObject("train_meta")),
                )
            }
            if (legs.isEmpty()) return@mapNotNull null
            val gaps = opt.optJSONArray("gaps").objectArray().map { gap ->
                TransferGap(
                    station = gap.string("station").orEmpty(),
                    minutes = if (gap.has("minutes") && !gap.isNull("minutes")) gap.optInt("minutes") else null,
                    sameStation = gap.optBoolean("same_station", true),
                    riskWarning = gap.string("risk_warning"),
                )
            }
            TransferOption(
                label = opt.string("label"),
                totalDuration = opt.string("total_duration"),
                totalDistanceKm = if (opt.has("total_distance_km") && !opt.isNull("total_distance_km")) opt.optInt("total_distance_km") else null,
                totalPriceSummary = opt.string("total_price_summary"),
                legs = legs,
                gaps = gaps,
                riskWarning = opt.string("risk_warning"),
            )
        }
        return TransferPlanResult(
            status = item.optString("status", if (options.isNotEmpty()) "success" else "empty"),
            origin = item.string("origin") ?: item.string("from_station"),
            destination = item.string("destination") ?: item.string("to_station"),
            date = item.string("date"),
            options = options,
            sources = item.stringArray("sources"),
            note = item.string("note"),
            error = item.string("error"),
        )
    }

    private fun fare(item: JSONObject): FareResult? {
        val status = item.string("status")?.takeIf { it in setOf("success", "partial", "empty", "failed") } ?: return null
        val fields = listOf("train_code", "date", "from_station", "to_station", "start_time", "arrive_time", "duration", "fetched_at", "error", "note", "fare_basis", "fare_error")
        if (fields.any { item.has(it) && !item.isNull(it) && item.opt(it) !is String }) return null
        val values = item.optJSONArray("prices") ?: return null
        val prices = buildList {
            for (i in 0 until values.length()) {
                val price = values.optJSONObject(i) ?: return null
                val seat = (price.opt("seat") as? String)?.takeIf(String::isNotBlank) ?: return null
                val currency = (price.opt("currency") as? String)?.takeIf(String::isNotBlank) ?: return null
                val amount = if (price.isNull("amount")) null else price.opt("amount") as? String ?: return null
                if (amount != null && !Regex("[0-9]+(?:\\.[0-9]+)?").matches(amount)) return null
                add(FarePrice(seat, amount, currency))
            }
        }
        val singleStatuses = setOf("success", "partial", "empty", "failed", "not_requested")
        val fareStatus = if (item.has("fare_status")) item.string("fare_status")?.takeIf { it in singleStatuses } ?: return null else null
        val priceStatus = fareStatus ?: status
        if (priceStatus in setOf("empty", "failed", "not_requested") && prices.isNotEmpty()) return null
        if (priceStatus == "success" && (prices.isEmpty() || prices.any { it.amount == null })) return null
        val availability = if (item.has("availability") && !item.isNull("availability")) {
            val raw = item.optJSONObject("availability") ?: return null
            val state = raw.string("status")?.takeIf { it in singleStatuses } ?: return null
            if (listOf("fetched_at", "error", "note", "start_time", "arrive_time", "duration").any {
                raw.has(it) && !raw.isNull(it) && raw.opt(it) !is String
            }) return null
            val rows = raw.optJSONArray("seats") ?: return null
            val seats = buildList {
                for (i in 0 until rows.length()) {
                    val row = rows.optJSONObject(i) ?: return null
                    val seat = (row.opt("seat") as? String)?.takeIf(String::isNotBlank) ?: return null
                    val seatStatus = row.string("status")?.takeIf { it in setOf("available", "unavailable", "waitlist", "unknown") } ?: return null
                    for (key in listOf("availability", "raw_value")) {
                        val v = row.opt(key)
                        if (v != null && v != JSONObject.NULL && v !is String && v !is Number) return null
                    }
                    add(AvailabilitySeat(seat, row.string("availability"), row.string("raw_value"), seatStatus))
                }
            }
            if (state in setOf("empty", "failed", "not_requested") && seats.isNotEmpty()) return null
            FareAvailability(state, seats, raw.stringArray("sources"), raw.string("fetched_at"), raw.string("error"),
                raw.string("note"), raw.string("start_time"), raw.string("arrive_time"), raw.string("duration"), raw.stringArray("time_discrepancy"))
        } else null
        return FareResult(status, item.string("train_code"), item.string("date"), item.string("from_station"),
            item.string("to_station"), item.string("start_time"), item.string("arrive_time"), item.string("duration"),
            prices, item.stringArray("sources"), item.string("fetched_at"), item.string("error"), item.string("note").orEmpty(), item.string("fare_basis"), fareStatus, item.string("fare_error"), availability, parseTrainMeta(item.optJSONObject("train_meta")), item.string("comparison"))
    }

    private fun memoryCandidates(item: JSONObject): MemoryCandidateResult {
        val data = item.optJSONObject("data") ?: item
        val fields = data.optJSONObject("fields") ?: JSONObject()
        return MemoryCandidateResult(
            status = item.optString("status", data.optString("status", "pending_confirmation")),
            draftId = data.optString("draft_id"),
            operation = data.optString("operation", "create"),
            recordId = data.string("record_id"),
            expectedRevision = if (data.has("expected_revision") && !data.isNull("expected_revision")) data.optInt("expected_revision") else null,
            kind = fields.string("kind") ?: "note",
            text = fields.string("text").orEmpty(),
            tags = fields.stringArray("tags"),
            source = fields.string("source") ?: "agent_proposal",
            scope = fields.string("scope") ?: "global",
            sessionId = fields.string("session_id") ?: data.string("session_id"),
            validFrom = fields.string("valid_from"),
            expiresAt = fields.string("expires_at"),
            semanticKey = fields.string("semantic_key"),
            archived = if (fields.has("archived") && !fields.isNull("archived")) fields.optBoolean("archived") else null,
            editableFields = data.stringArray("editable_fields"),
        )
    }

    private fun memoryResults(item: JSONObject): MemorySearchResult {
        val data = item.optJSONObject("data") ?: item
        val reasonsMap = data.optJSONObject("matched_reasons") ?: JSONObject()
        val items = data.optJSONArray("records").objectArray().map { rec ->
            val id = rec.optString("id")
            val reasons = reasonsMap.optJSONArray(id).stringArray()
            MemorySearchItem(
                id = id,
                kind = rec.optString("kind", "note"),
                text = rec.optString("text"),
                tags = rec.stringArray("tags"),
                source = rec.optString("source", "user"),
                scope = rec.optString("scope", "global"),
                revision = rec.optInt("revision", 1),
                expiresAt = rec.string("expires_at"),
                matchedReasons = reasons,
            )
        }
        return MemorySearchResult(
            status = item.optString("status", if (items.isEmpty()) "empty" else "success"),
            revision = if (data.has("revision") && !data.isNull("revision")) data.optLong("revision") else null,
            items = items,
            truncated = data.optBoolean("truncated", false),
        )
    }

    private fun schedule(item: JSONObject): ScheduleResult = ScheduleResult(
        status = item.optString("status", "unknown"),
        trainCode = item.string("train_code"), date = item.string("date"),
        fromStation = item.string("from_station"), toStation = item.string("to_station"),
        startTime = item.string("start_time"), arriveTime = item.string("arrive_time"),
        duration = item.string("duration"), scheduleType = item.string("schedule_type"),
        timeBasis = item.string("time_basis"),
        todayTimesAvailable = if (item.has("today_times_available") && !item.isNull("today_times_available")) item.optBoolean("today_times_available") else null,
        sampleData = item.optBoolean("sample_data"),
        stops = item.optJSONArray("stops").objectArray().map { stop ->
            ScheduleStop(stop.string("station_no"), stop.string("station"), stop.string("arrive_time"),
                stop.string("start_time"), stop.string("stopover_time"))
        },
        sources = item.stringArray("sources"),
        error = item.string("error"),
        requestedTrainCode = item.string("requested_train_code"),
        trainMeta = parseTrainMeta(item.optJSONObject("train_meta")),
    )

    private fun JSONObject.string(key: String): String? = opt(key)?.takeUnless { it == JSONObject.NULL }?.toString()?.takeIf(String::isNotEmpty)

    private fun JSONObject.objectArray(key: String): List<JSONObject> = optJSONArray(key).objectArray()
    private fun JSONObject.stringArray(key: String): List<String> = optJSONArray(key).stringArray()

    private fun JSONArray?.objectArray(): List<JSONObject> {
        if (this == null) return emptyList()
        return (0 until length()).mapNotNull { optJSONObject(it) }
    }
}

private fun JSONArray?.stringArray(): List<String> {
    if (this == null) return emptyList()
    return (0 until length()).mapNotNull { optString(it).takeIf(String::isNotBlank) }
}

private fun JSONObject.string(key: String): String? = opt(key)?.takeUnless { it == JSONObject.NULL }?.toString()?.takeIf(String::isNotEmpty)
private fun JSONObject.objectArray(key: String): List<JSONObject> {
    val array = optJSONArray(key) ?: return emptyList()
    return (0 until array.length()).mapNotNull { array.optJSONObject(it) }
}
