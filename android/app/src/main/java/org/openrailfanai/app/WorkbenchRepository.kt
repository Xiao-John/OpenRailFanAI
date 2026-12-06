package org.openrailfanai.app

import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URL
import java.net.URLEncoder
import java.nio.charset.StandardCharsets

/** Direct zero-LLM HTTP client for Wave A visual workbench tools (station screen, rail route). */
class WorkbenchRepository(private val baseUrl: String) {

    fun stationScreen(station: String, date: String? = null): StationScreenResult {
        val qStation = URLEncoder.encode(station.trim(), "UTF-8")
        val qDate = date?.takeIf(String::isNotBlank)?.let { "&date=${URLEncoder.encode(it, "UTF-8")}" }.orEmpty()
        val json = getJson("$baseUrl/api/station-screen?station=$qStation$qDate", "车站大屏接口（/api/station-screen）")
        val cardObj = extractCard(json)
        return DisplayResultParser.stationScreen(cardObj)
    }

    fun railRoute(fromStation: String, toStation: String, mode: String = "shortest", lineName: String? = null): RailRouteResult {
        val qFrom = URLEncoder.encode(fromStation.trim(), "UTF-8")
        val qTo = URLEncoder.encode(toStation.trim(), "UTF-8")
        val qMode = URLEncoder.encode(mode, "UTF-8")
        val qLine = lineName?.takeIf(String::isNotBlank)?.let { "&line_name=${URLEncoder.encode(it, "UTF-8")}" }.orEmpty()
        val json = getJson("$baseUrl/api/rail-route?from_station=$qFrom&to_station=$qTo&mode=$qMode$qLine", "径路里程接口（/api/rail-route）")
        val cardObj = extractCard(json)
        return DisplayResultParser.railRoute(cardObj)
    }

    private fun extractCard(json: JSONObject): JSONObject =
        json.optJSONArray("cards")?.optJSONObject(0)
            ?: json.optJSONObject("card")
            ?: json

    private fun getJson(url: String, label: String): JSONObject {
        val connection = (URL(url).openConnection() as HttpURLConnection).apply {
            requestMethod = "GET"
            connectTimeout = 6_000
            readTimeout = 15_000
            setRequestProperty("Accept", "application/json")
        }
        try {
            val code = connection.responseCode
            if (code == 404) throw IllegalStateException("后端尚未启用$label")
            if (code !in 200..299) throw IllegalStateException("查询失败（HTTP $code）")
            val text = connection.inputStream.bufferedReader(StandardCharsets.UTF_8).use { it.readText() }
            return JSONObject(text)
        } finally {
            connection.disconnect()
        }
    }
}
