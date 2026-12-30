package org.openrailfanai.app

import org.json.JSONArray
import org.json.JSONObject
import java.util.Locale

internal val comparisonSorts = linkedMapOf(
    "departure" to "出发", "arrival" to "到达", "duration" to "用时", "stops" to "停站",
)

internal fun comparisonTime(minutes: Int): String {
    val days = minutes / 1440
    val time = String.format(Locale.ROOT, "%02d:%02d", minutes / 60 % 24, minutes % 60)
    return if (days == 0) time else "$time +$days"
}

internal fun comparisonDuration(minutes: Int): String = when {
    minutes < 60 -> "${minutes}分"
    minutes % 60 == 0 -> "${minutes / 60}时"
    else -> "${minutes / 60}时${minutes % 60}分"
}

internal data class ComparisonTrain(
    val code: String, val departure: Int, val arrival: Int, val boardingDate: String,
    val via: List<String>, val basis: String,
) {
    val duration get() = arrival - departure
    fun metric(key: String) = when (key) {
        "arrival", "earliest" -> arrival
        "duration", "fastest" -> duration
        "stops", "fewest" -> via.size
        "latest" -> -departure
        else -> departure
    }
    fun description() = "$code  ${comparisonTime(departure)} → ${comparisonTime(arrival)} · ${comparisonDuration(duration)} · 经停 ${via.size} 站"
}

internal data class TrainComparison(
    val origin: String, val destination: String, val date: String, val layout: List<List<String>>,
    val trains: List<ComparisonTrain>, val omitted: List<String>, val sort: String,
    val after: Int?, val before: Int?, val sources: List<String>,
) {
    val heading get() = "$origin → $destination"
    val minTime get() = trains.minOf { it.departure }
    val maxTime get() = trains.maxOf { it.arrival }
    val afterRange get() = minOf(minTime, after ?: minTime)..maxOf(after ?: 0, trains.maxOf { it.departure } + 1)
    val beforeRange get() = minOf(before ?: maxTime, trains.minOf { it.arrival } - 1)..maxOf(maxTime, before ?: 0)
    fun visible(start: Int, end: Int, order: String) = trains
        .filter { it.departure >= start && it.arrival <= end }
        .sortedWith(compareBy({ it.metric(order) }, { it.departure }, { it.code }))

    fun ticket(train: ComparisonTrain) = JSONObject().put("kind", "ticket_query")
        .put("train", train.code).put("date", train.boardingDate).put("operation", "both")
        .put("from_station", origin).put("to_station", destination)

    fun question(train: ComparisonTrain, start: Int, end: Int, order: String): String = buildString {
        append("我选了 ${train.boardingDate} 的 ${train.code}，$heading。")
        if (layout.any { "after" in it }) append("最早 ${comparisonTime(start)} 出发，")
        if (layout.any { "before" in it }) append("最晚 ${comparisonTime(end)} 到达，")
        append("按${comparisonSorts[order]}排序。请结合图定时刻分析这趟车是否合适。")
    }

    fun clipboard() = listOf("$heading · $date 图定时刻", trains.joinToString("\n") { it.description() },
        omitted.joinToString("\n"), sources.joinToString("\n")).filter { it.isNotBlank() }.joinToString("\n")

    companion object {
        fun parse(card: JSONObject): TrainComparison? {
            val trains = card.optJSONArray("trains").objects().mapNotNull { row ->
                val code = row.optString("train_code")
                val start = row.optInt("departure", -1)
                val end = row.optInt("arrival", -1)
                if (code.isBlank() || start < 0 || end <= start || end > 14400) return@mapNotNull null
                val via = row.optJSONArray("via").objects().map {
                    val minute = it.optInt("arrival", it.optInt("departure", -1))
                    it.optString("station") + if (minute >= 0) " " + comparisonTime(minute) else ""
                }
                ComparisonTrain(code, start, end, row.optString("boarding_date", card.optString("date")),
                    via, row.optString("basis", "图定参考"))
            }
            if (trains.isEmpty()) return null
            val groups = card.optJSONArray("layout") ?: return null
            val layout = (0 until groups.length()).map { groups.optJSONArray(it).labels() }
            if (layout.none { row -> row.any { it in setOf("timeline", "table", "stops") } }) return null
            val omitted = card.optJSONArray("omitted").objects().map {
                it.optString("train_code") + " · " + it.optString("reason")
            }
            fun limit(key: String) = card.optInt(key, -1).takeIf { it in 0..5999 }
            return TrainComparison(card.optString("from_station"), card.optString("to_station"), card.optString("date"),
                layout, trains, omitted, card.optString("sort").takeIf { it in comparisonSorts } ?: "departure",
                limit("after"), limit("before"), card.optJSONArray("sources").labels())
        }

        private fun JSONArray?.objects(): List<JSONObject> = if (this == null) emptyList()
            else (0 until length()).mapNotNull { optJSONObject(it) }
        private fun JSONArray?.labels(): List<String> = if (this == null) emptyList()
            else (0 until length()).map { optString(it) }
    }
}
