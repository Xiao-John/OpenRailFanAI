package org.openrailfanai.app

import android.content.Context
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.io.FileOutputStream
import java.net.HttpURLConnection
import java.net.URL
import java.nio.charset.StandardCharsets
import java.util.UUID

/**
 * Offline-first personal railway logbook (RailLog) repository.
 *
 * Syncs with local backend `/api/raillog` when available so the Agent and UI share one source of truth,
 * and falls back seamlessly to local device storage (`raillog-local.json`) when offline or before backend rollout.
 */
class RailLogRepository(
    private val directory: File,
    private val baseUrl: String? = null,
) {
    constructor(context: Context, baseUrl: String? = null) : this(context.applicationContext.filesDir, baseUrl)

    private val localFile: File get() = File(directory, FILE_NAME)

    fun loadSummary(): RailLogSummaryResult {
        val remote = fetchRemoteSummary()
        if (remote != null) {
            persistLocal(remote.entries)
            return remote
        }
        val entries = readLocal()
        return buildSummary(entries)
    }

    fun addEntry(entry: RailLogEntry): RailLogEntry {
        val normalized = entry.copy(
            id = entry.id.ifBlank { UUID.randomUUID().toString() },
            trainCode = entry.trainCode.trim().uppercase(),
            fromStation = entry.fromStation.trim(),
            toStation = entry.toStation.trim(),
        )
        val saved = postRemoteEntry(normalized) ?: normalized
        val current = readLocal().filterNot { it.id == saved.id }
        persistLocal(listOf(saved) + current)
        return saved
    }

    fun deleteEntry(id: String): Boolean {
        deleteRemoteEntry(id)
        val current = readLocal()
        val next = current.filterNot { it.id == id }
        persistLocal(next)
        return next.size != current.size
    }

    private fun buildSummary(entries: List<RailLogEntry>): RailLogSummaryResult {
        val sorted = entries.sortedByDescending { it.date }
        val stations = sorted.flatMap { listOf(it.fromStation, it.toStation) }.filter(String::isNotBlank).distinct()
        val models = sorted.mapNotNull { it.emuModel?.takeIf(String::isNotBlank) ?: it.emuNo?.takeIf(String::isNotBlank) }.distinct()
        return RailLogSummaryResult(
            status = "success",
            totalMileageKm = sorted.sumOf { it.mileageKm ?: 0 },
            totalTrips = sorted.size,
            uniqueStations = stations.size,
            uniqueEmuModels = models.size,
            entries = sorted,
            sources = listOf("本地运转本"),
        )
    }

    private fun fetchRemoteSummary(): RailLogSummaryResult? {
        val url = baseUrl?.trimEnd('/')?.takeIf(String::isNotBlank) ?: return null
        val entriesJson = httpGet("$url/api/raillog/entries?limit=200") ?: return null
        val rawRows = entriesJson.optJSONArray("entries") ?: entriesJson.optJSONArray("items") ?: JSONArray()
        val entries = (0 until rawRows.length()).mapNotNull { idx ->
            rawRows.optJSONObject(idx)?.let(DisplayResultParser::railLogEntry)
        }
        val statsJson = httpGet("$url/api/raillog/stats?group_by=year")
        val base = buildSummary(entries)
        if (statsJson == null) return base
        val remoteMileage = statsJson.optString("mileage_km").toDoubleOrNull()?.toInt()
            ?: statsJson.optInt("total_mileage_km", base.totalMileageKm)
        return base.copy(
            totalMileageKm = remoteMileage,
            totalTrips = statsJson.optInt("trip_count", statsJson.optInt("total_trips", base.totalTrips)),
            uniqueStations = statsJson.optInt("station_count", statsJson.optInt("unique_stations", base.uniqueStations)),
            uniqueEmuModels = statsJson.optInt("emu_count", statsJson.optInt("unique_emu_models", base.uniqueEmuModels)),
            sources = listOf("本机运转本（SQLite）"),
        )
    }

    private fun postRemoteEntry(entry: RailLogEntry): RailLogEntry? {
        val url = baseUrl?.trimEnd('/')?.takeIf(String::isNotBlank) ?: return null
        val sessionId = "local-ui-raillog"
        val fields = JSONObject()
            .put("date", entry.date.ifBlank { java.time.LocalDate.now().toString() })
            .put("train_code", entry.trainCode)
            .put("from_station", entry.fromStation)
            .put("to_station", entry.toStation)
            .also { f ->
                entry.emuNo?.takeIf(String::isNotBlank)?.let { f.put("emu_no", it) }
                entry.emuModel?.takeIf(String::isNotBlank)?.let { f.put("emu_model", it) }
                entry.mileageKm?.let { f.put("mileage_km", it) }
                entry.notes?.takeIf(String::isNotBlank)?.let { f.put("notes", it) }
            }
        val draftRes = httpPost(
            "$url/api/raillog/drafts",
            JSONObject().put("session_id", sessionId).put("operation", "create").put("fields", fields),
        ) ?: return null
        val draftId = draftRes.optString("draft_id").takeIf(String::isNotBlank) ?: return null
        val confirmed = httpPost(
            "$url/api/raillog/drafts/$draftId/confirm",
            JSONObject().put("session_id", sessionId).put("confirmed", true).put("edits", JSONObject()),
        ) ?: return null
        val savedObj = confirmed.optJSONObject("record") ?: confirmed.optJSONObject("entry") ?: return null
        return DisplayResultParser.railLogEntry(savedObj)
    }

    private fun deleteRemoteEntry(id: String) {
        val url = baseUrl?.trimEnd('/')?.takeIf(String::isNotBlank) ?: return
        val sessionId = "local-ui-raillog"
        val draftRes = httpPost(
            "$url/api/raillog/drafts",
            JSONObject().put("session_id", sessionId).put("operation", "delete").put("entry_id", id).put("fields", JSONObject()),
        ) ?: return
        val draftId = draftRes.optString("draft_id").takeIf(String::isNotBlank) ?: return
        httpPost(
            "$url/api/raillog/drafts/$draftId/confirm",
            JSONObject().put("session_id", sessionId).put("confirmed", true).put("edits", JSONObject()),
        )
    }

    private fun httpGet(url: String): JSONObject? {
        val connection = runCatching {
            (URL(url).openConnection() as HttpURLConnection).apply {
                requestMethod = "GET"
                connectTimeout = 3_000
                readTimeout = 5_000
                setRequestProperty("Accept", "application/json")
            }
        }.getOrNull() ?: return null
        return try {
            if (connection.responseCode !in 200..299) null
            else JSONObject(connection.inputStream.bufferedReader(StandardCharsets.UTF_8).use { it.readText() })
        } catch (_: Exception) {
            null
        } finally {
            connection.disconnect()
        }
    }

    private fun httpPost(url: String, body: JSONObject): JSONObject? {
        val connection = runCatching {
            (URL(url).openConnection() as HttpURLConnection).apply {
                requestMethod = "POST"
                connectTimeout = 3_000
                readTimeout = 5_000
                doOutput = true
                setRequestProperty("Content-Type", "application/json; charset=utf-8")
                setRequestProperty("Accept", "application/json")
            }
        }.getOrNull() ?: return null
        return try {
            connection.outputStream.use { it.write(body.toString().toByteArray(StandardCharsets.UTF_8)) }
            if (connection.responseCode !in 200..299) null
            else JSONObject(connection.inputStream.bufferedReader(StandardCharsets.UTF_8).use { it.readText() })
        } catch (_: Exception) {
            null
        } finally {
            connection.disconnect()
        }
    }

    @Synchronized
    private fun readLocal(): List<RailLogEntry> = runCatching {
        if (!localFile.isFile) return emptyList()
        val array = JSONArray(localFile.readText(StandardCharsets.UTF_8))
        (0 until array.length()).mapNotNull { idx ->
            array.optJSONObject(idx)?.let(DisplayResultParser::railLogEntry)
        }
    }.getOrDefault(emptyList())

    @Synchronized
    private fun persistLocal(entries: List<RailLogEntry>) {
        runCatching {
            val arr = JSONArray().also { a -> entries.forEach { a.put(it.toJson()) } }
            val temp = File(directory, "$FILE_NAME.tmp")
            FileOutputStream(temp).use { out ->
                out.write(arr.toString().toByteArray(StandardCharsets.UTF_8))
                out.fd.sync()
            }
            if (!temp.renameTo(localFile)) {
                if (localFile.exists()) localFile.delete()
                temp.renameTo(localFile)
            }
        }
    }

    companion object {
        private const val FILE_NAME = "raillog-local.json"
    }
}
