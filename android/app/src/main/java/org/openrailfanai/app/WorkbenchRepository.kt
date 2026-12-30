package org.openrailfanai.app

import org.json.JSONArray
import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URL
import java.net.URLEncoder
import java.nio.charset.StandardCharsets

data class CapabilityInvokeResult(
    val status: String,
    val summary: String,
    val cards: List<DisplayResult>,
    val observation: JSONObject?,
    val rawJson: JSONObject,
    val arguments: JSONObject = JSONObject(),
) {
    val date: String get() = observation?.optJSONArray("results")?.optJSONObject(0)
        ?.optJSONObject("query_context")?.optString("date")?.takeIf { it.isNotBlank() }
        ?: arguments.optString("date")

    /** Attach the query that produced this result, even after the form has changed. */
    fun snapshot(): JSONObject {
        val data = JSONObject(arguments.toString()).put("summary", summary.take(800))
        if (date.isNotBlank()) data.put("date", date)
        val cards = rawJson.optJSONArray("cards") ?: return data
        val selected = JSONArray()
        data.put("cards", selected)
        for (i in 0 until cards.length()) {
            val item = cards.optJSONObject(i) ?: continue
            val compact = JSONObject()
            for (key in listOf("train_code", "from_station", "to_station", "date", "duration",
                    "start_time", "arrive_time", "prices", "fare_basis", "comparison", "fetched_at", "status")) {
                if (item.has(key)) compact.put(key, item.opt(key))
            }
            item.optJSONObject("availability")?.let { compact.put("seats", it.optJSONArray("seats")) }
            for (key in listOf("stops", "records", "clean_spots")) {
                item.optJSONArray(key)?.let { rows ->
                    val subset = JSONArray()
                    for (j in 0 until minOf(rows.length(), 12)) {
                        val row = rows.optJSONObject(j) ?: continue
                        val fields = JSONObject()
                        for (k in listOf("name", "station", "arrive_time", "start_time", "train_code", "date", "units")) {
                            if (row.has(k)) fields.put(k, row.opt(k))
                        }
                        subset.put(fields)
                    }
                    compact.put(key, subset)
                    if (rows.length() > subset.length()) data.put("partial", true)
                }
            }
            selected.put(compact)
            if (data.toString().toByteArray().size > 12_000) {
                selected.remove(selected.length() - 1)
                data.put("partial", true)
                break
            }
        }
        return data
    }
}

data class RailRouteSuggestion(val name: String, val telecode: String?)

data class ExportFilterField(
    val key: String,
    val label: String,
    val hint: String,
)

data class ExportDatasetInfo(
    val id: String,
    val label: String,
    val description: String,
    val rowCount: Int,
    val defaultColumns: List<String>,
    val filterFields: List<ExportFilterField>,
)

data class ExportPreviewResult(
    val dataset: String,
    val datasetLabel: String,
    val format: String,
    val filename: String,
    val totalMatched: Int,
    val exportedRows: Int,
    val truncated: Boolean,
    val byteSize: Int,
    val columns: List<String>,
    val previewRows: List<Map<String, String>>,
)

data class ExportDownloadResult(
    val bytes: ByteArray,
    val filename: String,
    val mimeType: String,
    val exportedRows: Int,
    val totalMatched: Int,
)

/** Direct zero-LLM HTTP client for human-facing workbench tools and local DB export. */
class WorkbenchRepository(private val baseUrl: String) {

    fun routeSuggestions(text: String, line: Boolean): List<RailRouteSuggestion> {
        val query = URLEncoder.encode(text.trim(), "UTF-8")
        val kind = if (line) "line" else "station"
        val data = getJson("$baseUrl/api/rail-route/suggestions?q=$query&kind=$kind", "本地径路提示", timeoutMs = 2_000)
        val suggestions = data.optJSONArray("suggestions") ?: return emptyList()
        return (0 until minOf(suggestions.length(), 6)).mapNotNull { index ->
            val row = suggestions.optJSONObject(index) ?: return@mapNotNull null
            val name = (row.opt("name") as? String)?.takeIf { it.isNotBlank() && it.length <= 64 }
                ?: return@mapNotNull null
            RailRouteSuggestion(name, (row.opt("telecode") as? String)?.takeIf { it.length == 3 })
        }
    }

    fun stationScreen(station: String, date: String? = null): StationScreenResult {
        val qStation = URLEncoder.encode(station.trim(), "UTF-8")
        val qDate = date?.takeIf(String::isNotBlank)?.let { "&date=${URLEncoder.encode(it, "UTF-8")}" }.orEmpty()
        val json = getJson("$baseUrl/api/station-screen?station=$qStation$qDate", "车站大屏接口（/api/station-screen）")
        val cardObj = extractCard(json)
        return DisplayResultParser.stationScreen(cardObj)
    }

    fun railNews(channel: String, keyword: String, refresh: Boolean): RailNewsResult {
        val query = "channel=$channel&limit=20&refresh=$refresh" +
            if (keyword.isEmpty()) "" else "&keyword=${URLEncoder.encode(keyword, "UTF-8")}"
        return RailNewsResult.parse(extractCard(getJson("$baseUrl/api/rail-news?$query", "铁路新闻")))
    }

    fun railRoute(
        fromStation: String,
        toStation: String,
        mode: String = "shortest",
        lineName: String? = null,
        viaStations: List<String> = emptyList(),
    ): RailRouteResult {
        val query = buildList {
            fun param(name: String, value: String) = "$name=${URLEncoder.encode(value.trim(), "UTF-8")}"
            // Omit absent endpoints for a full named line. Empty strings are
            // explicitly rejected by the shared model/workbench schema.
            if (fromStation.isNotBlank()) add(param("from_station", fromStation))
            if (toStation.isNotBlank()) add(param("to_station", toStation))
            add(param("mode", mode))
            if (!lineName.isNullOrBlank()) add(param("line_name", lineName))
            viaStations.forEach { add(param("via_stations", it)) }
        }.joinToString("&")
        val json = getJson("$baseUrl/api/rail-route?$query", "径路里程接口（/api/rail-route）")
        val cardObj = extractCard(json)
        return DisplayResultParser.railRoute(cardObj)
    }

    fun routeSpots(value: RailRouteResult, limit: Int): JSONObject {
        val lines = value.segments.map { it.lineName }.filter { it.isNotBlank() && it != "未命名线路" }.distinct()
        val body = JSONObject().put("stations", JSONArray(value.stations)).put("lines", JSONArray(lines)).put("limit", limit)
        return postJson("$baseUrl/api/rail-route/spots", body, "沿线机位")
    }

    fun invokeCapability(name: String, arguments: JSONObject): CapabilityInvokeResult {
        val encoded = URLEncoder.encode(name.trim(), "UTF-8")
        val json = postJson("$baseUrl/api/capabilities/$encoded", arguments, "工具接口（/api/capabilities/$name）")
        val cards = DisplayResultParser.parseArray(json.optJSONArray("cards"))
        return CapabilityInvokeResult(
            status = json.optString("status", "ok"),
            summary = json.optString("summary", ""),
            cards = cards,
            observation = json.optJSONObject("observation"),
            rawJson = json,
            arguments = JSONObject(arguments.toString()),
        )
    }

    fun listExportDatasets(): List<ExportDatasetInfo> {
        val json = getJson("$baseUrl/api/data-export/datasets", "数据导出数据集接口（/api/data-export/datasets）")
        val arr = json.optJSONArray("datasets") ?: JSONArray()
        return buildList {
            for (i in 0 until arr.length()) {
                val item = arr.optJSONObject(i) ?: continue
                val colsArr = item.optJSONArray("columns") ?: item.optJSONArray("default_columns") ?: JSONArray()
                val cols = buildList {
                    for (c in 0 until colsArr.length()) {
                        colsArr.optString(c).takeIf(String::isNotBlank)?.let(::add)
                    }
                }
                val filtersArr = item.optJSONArray("filter_fields") ?: JSONArray()
                val filterFields = buildList {
                    for (f in 0 until filtersArr.length()) {
                        val fo = filtersArr.optJSONObject(f) ?: continue
                        val key = fo.optString("field").ifBlank { fo.optString("key") }.trim()
                        if (key.isEmpty()) continue
                        add(
                            ExportFilterField(
                                key = key,
                                label = fo.optString("label", key),
                                hint = fo.optString("hint", ""),
                            ),
                        )
                    }
                }
                val rowCount = if (item.has("total_rows")) item.optInt("total_rows", 0) else item.optInt("row_count", 0)
                add(
                    ExportDatasetInfo(
                        id = item.optString("id"),
                        label = item.optString("label", item.optString("id")),
                        description = item.optString("description", ""),
                        rowCount = rowCount,
                        defaultColumns = cols,
                        filterFields = filterFields,
                    ),
                )
            }
        }
    }

    fun previewExport(
        dataset: String,
        keyword: String = "",
        filters: Map<String, String> = emptyMap(),
        format: String = "csv",
        limit: Int = 500,
    ): ExportPreviewResult {
        val payload = buildExportRequestBody(dataset, keyword, filters, format, limit)
        val json = postJson("$baseUrl/api/data-export/preview", payload, "数据导出预览接口（/api/data-export/preview）")
        val colsArr = json.optJSONArray("columns") ?: JSONArray()
        val columns = buildList {
            for (i in 0 until colsArr.length()) {
                colsArr.optString(i).takeIf(String::isNotBlank)?.let(::add)
            }
        }
        val rowsArr = json.optJSONArray("preview_rows") ?: JSONArray()
        val previewRows = buildList {
            for (i in 0 until rowsArr.length()) {
                val rowObj = rowsArr.optJSONObject(i) ?: continue
                val rowMap = LinkedHashMap<String, String>()
                columns.forEach { col ->
                    val v = rowObj.opt(col)
                    rowMap[col] = if (v == null || v === JSONObject.NULL) "" else v.toString()
                }
                add(rowMap)
            }
        }
        val datasetLabel = json.optString("label").ifBlank { json.optString("dataset_label", dataset) }
        val byteSize = if (json.has("size_bytes")) json.optInt("size_bytes", 0) else json.optInt("byte_size", 0)
        return ExportPreviewResult(
            dataset = json.optString("dataset", dataset),
            datasetLabel = datasetLabel,
            format = json.optString("format", format),
            filename = json.optString("filename", "$dataset.$format"),
            totalMatched = json.optInt("total_matched", 0),
            exportedRows = json.optInt("exported_rows", 0),
            truncated = json.optBoolean("truncated", false),
            byteSize = byteSize,
            columns = columns,
            previewRows = previewRows,
        )
    }

    fun downloadExport(
        dataset: String,
        keyword: String = "",
        filters: Map<String, String> = emptyMap(),
        format: String = "csv",
        limit: Int = 500,
    ): ExportDownloadResult {
        return downloadExport(buildExportRequestBody(dataset, keyword, filters, format, limit))
    }

    /** Replay the exact tool query, including chosen columns and sort order. */
    fun downloadExport(payload: JSONObject): ExportDownloadResult {
        val dataset = payload.getString("dataset")
        val format = payload.optString("format", "csv")
        val connection = (URL("$baseUrl/api/data-export/download").openConnection() as HttpURLConnection).apply {
            requestMethod = "POST"
            connectTimeout = 8_000
            readTimeout = 30_000
            doOutput = true
            setRequestProperty("Content-Type", "application/json; charset=utf-8")
            setRequestProperty("Accept", "*/*")
        }
        try {
            connection.outputStream.use { out ->
                out.write(payload.toString().toByteArray(StandardCharsets.UTF_8))
            }
            val code = connection.responseCode
            if (code == 404) throw IllegalStateException("后端尚未启用数据导出下载接口")
            if (code !in 200..299) {
                val errBody = connection.errorStream?.bufferedReader(StandardCharsets.UTF_8)?.use { it.readText() }.orEmpty()
                val detail = runCatching { JSONObject(errBody).optString("detail") }.getOrNull().orEmpty()
                throw IllegalStateException(detail.ifBlank { "导出失败（HTTP $code）" })
            }
            val bytes = connection.inputStream.use { it.readBytes() }
            val filename = connection.getHeaderField("X-Export-Filename")?.takeIf(String::isNotBlank)
                ?: "$dataset.$format"
            val mimeType = connection.contentType?.substringBefore(';')?.trim()?.takeIf(String::isNotBlank)
                ?: if (format == "csv") "text/csv" else "application/json"
            val exportedRows = connection.getHeaderField("X-Export-Rows")?.toIntOrNull() ?: 0
            val totalMatched = connection.getHeaderField("X-Export-Total")?.toIntOrNull() ?: exportedRows
            return ExportDownloadResult(
                bytes = bytes,
                filename = filename,
                mimeType = mimeType,
                exportedRows = exportedRows,
                totalMatched = totalMatched,
            )
        } finally {
            connection.disconnect()
        }
    }

    private fun buildExportRequestBody(
        dataset: String,
        keyword: String,
        filters: Map<String, String>,
        format: String,
        limit: Int,
    ): JSONObject {
        val filtersObj = JSONObject()
        filters.forEach { (k, v) ->
            val trimmed = v.trim()
            if (trimmed.isNotEmpty()) filtersObj.put(k, trimmed)
        }
        return JSONObject()
            .put("dataset", dataset)
            .put("keyword", keyword.trim())
            .put("filters", filtersObj)
            .put("format", format)
            .put("limit", limit)
    }

    private fun extractCard(json: JSONObject): JSONObject =
        json.optJSONArray("cards")?.optJSONObject(0)
            ?: json.optJSONObject("card")
            ?: json

    private fun getJson(url: String, label: String, timeoutMs: Int = 15_000): JSONObject {
        val connection = (URL(url).openConnection() as HttpURLConnection).apply {
            requestMethod = "GET"
            connectTimeout = minOf(6_000, timeoutMs)
            readTimeout = timeoutMs
            setRequestProperty("Accept", "application/json")
        }
        try {
            val code = connection.responseCode
            if (code == 404) throw IllegalStateException("后端尚未启用$label")
            if (code !in 200..299) {
                val errBody = connection.errorStream?.bufferedReader(StandardCharsets.UTF_8)?.use { it.readText() }.orEmpty()
                val detail = runCatching { JSONObject(errBody).optString("detail") }.getOrNull().orEmpty()
                throw IllegalStateException(detail.ifBlank { "查询失败（HTTP $code）" })
            }
            val text = connection.inputStream.bufferedReader(StandardCharsets.UTF_8).use { it.readText() }
            return JSONObject(text)
        } finally {
            connection.disconnect()
        }
    }

    private fun postJson(url: String, body: JSONObject, label: String): JSONObject {
        val connection = (URL(url).openConnection() as HttpURLConnection).apply {
            requestMethod = "POST"
            connectTimeout = 8_000
            readTimeout = 25_000
            doOutput = true
            setRequestProperty("Content-Type", "application/json; charset=utf-8")
            setRequestProperty("Accept", "application/json")
        }
        try {
            connection.outputStream.use { out ->
                out.write(body.toString().toByteArray(StandardCharsets.UTF_8))
            }
            val code = connection.responseCode
            if (code == 404) throw IllegalStateException("后端尚未启用$label")
            if (code !in 200..299) {
                val errBody = connection.errorStream?.bufferedReader(StandardCharsets.UTF_8)?.use { it.readText() }.orEmpty()
                val detail = runCatching { JSONObject(errBody).optString("detail") }.getOrNull().orEmpty()
                throw IllegalStateException(detail.ifBlank { "请求失败（HTTP $code）" })
            }
            val text = connection.inputStream.bufferedReader(StandardCharsets.UTF_8).use { it.readText() }
            return JSONObject(text)
        } finally {
            connection.disconnect()
        }
    }
}
