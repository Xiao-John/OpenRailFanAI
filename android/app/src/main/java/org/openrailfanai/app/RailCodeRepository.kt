package org.openrailfanai.app

import org.json.JSONArray
import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URL
import java.net.URLEncoder
import java.nio.charset.StandardCharsets

data class RailCodeParsed(
    val code: String?,
    val prefix: String?,
    val tier: String?,
    val tierLabel: String?,
    val isEmu: Boolean?,
    val regime: String?,
)

data class RailCodeLookupResponse(
    val query: String,
    val normalized: String,
    val serviceDate: String?,
    val parsed: RailCodeParsed?,
    val exactMatches: List<RailCodeAliasItem>,
    val relatedMatches: List<RailCodeAliasItem>,
    val ambiguous: Boolean,
    val note: String?,
)

data class RailCodeStatusResponse(
    val activeRegime: String,
    val aliasRevision: String,
    val aliasCount: Int,
    val unchangedCount: Int,
    val phasesLoaded: List<String>,
    val externalLookupEnabled: Boolean,
    val sourceUrl: String?,
)

data class RailCodeSyncResponse(
    val status: String,
    val revision: String,
    val asset: String,
    val recordCount: Int,
    val aliasCount: Int,
    val unchangedCount: Int,
    val fetchedAt: String?,
)

/** HTTP client for zero-LLM CR 2026 old/new train code cross-lookup. */
class RailCodeRepository(private val baseUrl: String) {

    fun lookup(query: String, date: String? = null): RailCodeLookupResponse {
        val clean = query.trim()
        val encoded = URLEncoder.encode(clean, "UTF-8")
        val datePart = date?.takeIf(String::isNotBlank)?.let { "&date=${URLEncoder.encode(it, "UTF-8")}" }.orEmpty()
        val connection = (URL("$baseUrl/api/rail-code/lookup?q=$encoded$datePart").openConnection() as HttpURLConnection).apply {
            requestMethod = "GET"
            connectTimeout = 5_000
            readTimeout = 8_000
            setRequestProperty("Accept", "application/json")
        }
        try {
            val code = connection.responseCode
            if (code == 404) {
                throw IllegalStateException("后端尚未启用新旧车次互查接口（/api/rail-code/lookup）")
            }
            if (code !in 200..299) {
                throw IllegalStateException("互查请求失败（HTTP $code）")
            }
            val text = connection.inputStream.bufferedReader(StandardCharsets.UTF_8).use { it.readText() }
            return parseLookup(JSONObject(text))
        } finally {
            connection.disconnect()
        }
    }

    fun status(): RailCodeStatusResponse? {
        val connection = (URL("$baseUrl/api/rail-code/status").openConnection() as HttpURLConnection).apply {
            requestMethod = "GET"
            connectTimeout = 4_000
            readTimeout = 4_000
            setRequestProperty("Accept", "application/json")
        }
        return try {
            if (connection.responseCode !in 200..299) return null
            val json = JSONObject(connection.inputStream.bufferedReader(StandardCharsets.UTF_8).use { it.readText() })
            RailCodeStatusResponse(
                activeRegime = json.optString("active_regime", "reform_2026_phase1"),
                aliasRevision = json.optString("alias_revision", ""),
                aliasCount = json.optInt("alias_count", 0),
                unchangedCount = json.optInt("unchanged_count", 0),
                phasesLoaded = json.optJSONArray("phases_loaded").toStringList(),
                externalLookupEnabled = json.optBoolean("external_lookup_enabled", false),
                sourceUrl = json.optString("source_url").takeIf(String::isNotBlank),
            )
        } catch (_: Exception) {
            null
        } finally {
            connection.disconnect()
        }
    }

    fun syncLive(): RailCodeSyncResponse {
        val connection = (URL("$baseUrl/api/rail-code/sync").openConnection() as HttpURLConnection).apply {
            requestMethod = "POST"
            connectTimeout = 8_000
            readTimeout = 25_000
            setRequestProperty("Accept", "application/json")
            doOutput = true
        }
        try {
            connection.outputStream.use { /* empty body */ }
            val code = connection.responseCode
            val stream = if (code in 200..299) connection.inputStream else connection.errorStream
            val text = stream?.bufferedReader(StandardCharsets.UTF_8)?.use { it.readText() }.orEmpty()
            if (code !in 200..299) {
                val detail = runCatching { JSONObject(text).optString("detail") }.getOrNull().orEmpty()
                throw IllegalStateException(detail.ifBlank { "同步 12306 失败（HTTP $code）" })
            }
            val json = JSONObject(text)
            return RailCodeSyncResponse(
                status = json.optString("status", "updated"),
                revision = json.optString("revision", ""),
                asset = json.optString("asset", ""),
                recordCount = json.optInt("record_count", 0),
                aliasCount = json.optInt("alias_count", 0),
                unchangedCount = json.optInt("unchanged_count", 0),
                fetchedAt = json.str("fetched_at"),
            )
        } finally {
            connection.disconnect()
        }
    }

    private fun parseLookup(json: JSONObject): RailCodeLookupResponse {
        val parsedObj = json.optJSONObject("parsed")
        val parsed = parsedObj?.let {
            RailCodeParsed(
                code = it.str("code"),
                prefix = it.str("prefix"),
                tier = it.str("tier"),
                tierLabel = it.str("tier_label"),
                isEmu = if (it.has("is_emu") && !it.isNull("is_emu")) it.optBoolean("is_emu") else null,
                regime = it.str("regime"),
            )
        }
        return RailCodeLookupResponse(
            query = json.optString("query", ""),
            normalized = json.optString("normalized", ""),
            serviceDate = json.str("service_date"),
            parsed = parsed,
            exactMatches = parseAliasList(json.optJSONArray("exact_matches")),
            relatedMatches = parseAliasList(json.optJSONArray("related_matches")),
            ambiguous = json.optBoolean("ambiguous", false),
            note = json.str("note"),
        )
    }

    private fun parseAliasList(array: JSONArray?): List<RailCodeAliasItem> {
        if (array == null) return emptyList()
        return buildList {
            for (i in 0 until array.length()) {
                val row = array.optJSONObject(i) ?: continue
                val oldCode = row.str("old_code") ?: continue
                val newCode = row.str("new_code") ?: continue
                add(
                    RailCodeAliasItem(
                        oldCode = oldCode,
                        newCode = newCode,
                        origin = row.str("origin"),
                        destination = row.str("destination"),
                        effectiveDate = row.str("effective_date"),
                        phase = row.str("phase"),
                        direction = row.str("direction"),
                        reusedWarning = row.optBoolean("reused_warning", false),
                        newTier = row.str("new_tier"),
                        newTierLabel = row.str("new_tier_label"),
                        source = row.str("source"),
                    )
                )
            }
        }
    }

    private fun JSONObject.str(key: String): String? =
        opt(key)?.takeUnless { it == JSONObject.NULL }?.toString()?.takeIf(String::isNotBlank)

    private fun JSONArray?.toStringList(): List<String> {
        if (this == null) return emptyList()
        return (0 until length()).mapNotNull { optString(it).takeIf(String::isNotBlank) }
    }
}
