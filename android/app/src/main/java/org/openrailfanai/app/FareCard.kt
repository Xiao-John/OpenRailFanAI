package org.openrailfanai.app

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.RowScope
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicText
import androidx.compose.foundation.verticalScroll
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties

internal data class FareSeat(val label: String, val amount: String)
internal data class FareReceiptRow(val description: String, val seats: List<FareSeat>)
internal sealed interface FareReceiptLine {
    data class Text(val value: String) : FareReceiptLine
    data class Prices(val row: FareReceiptRow) : FareReceiptLine
}

/** Recognise only the existing explicit fare receipt; retain every other line verbatim. */
internal object FareReceiptParser {
    private val scope = Regex("^.+→.+（\\d{4}-\\d{2}-\\d{2}）票价：$")
    private val row = Regex("^((?:[A-Z]?[0-9]{1,5}[A-Z]?) .+（历时 [^）]+）)：(.+)$")
    private val seat = Regex("^(.+?) ([0-9]+(?:\\.[0-9]+)?) 元$")

    fun parse(text: String): List<FareReceiptLine>? {
        val lines = text.lines()
        if (lines.none { scope.matches(it.trim()) }) return null
        var count = 0
        val result = lines.map { line ->
            val match = row.matchEntire(line.trim())
            if (match == null) FareReceiptLine.Text(line)
            else {
                val seats = match.groupValues[2].split("、").map { price ->
                    val value = seat.matchEntire(price.trim()) ?: return null
                    FareSeat(value.groupValues[1], value.groupValues[2])
                }
                count++
                FareReceiptLine.Prices(FareReceiptRow(match.groupValues[1], seats))
            }
        }
        return result.takeIf { count > 0 }
    }
}

private fun parseMinutesOfDay(time: String?): Int {
    val parts = time?.trim()?.split(":") ?: return Int.MAX_VALUE
    if (parts.size < 2) return Int.MAX_VALUE
    val h = parts[0].toIntOrNull() ?: return Int.MAX_VALUE
    val m = parts[1].take(2).toIntOrNull() ?: return Int.MAX_VALUE
    return h * 60 + m
}

private fun parseDurationMinutes(duration: String?): Int {
    val s = duration?.trim().orEmpty()
    if (s.isEmpty()) return Int.MAX_VALUE
    Regex("(\\d+)\\s*(?:小时|时|h|H)\\s*(\\d+)?").find(s)?.let { m ->
        val h = m.groupValues[1].toIntOrNull() ?: 0
        val min = m.groupValues[2].toIntOrNull() ?: 0
        return h * 60 + min
    }
    Regex("^(\\d{1,2}):(\\d{2})$").find(s)?.let { m ->
        return (m.groupValues[1].toIntOrNull() ?: 0) * 60 + (m.groupValues[2].toIntOrNull() ?: 0)
    }
    Regex("(\\d+)\\s*(?:分|m|M)").find(s)?.let { m ->
        return m.groupValues[1].toIntOrNull() ?: Int.MAX_VALUE
    }
    return Int.MAX_VALUE
}

private fun fareAmountValue(raw: String?): Double? {
    val s = raw?.trim().orEmpty()
    return Regex("([0-9]+(?:\\.[0-9]+)?)").find(s)?.groupValues?.get(1)?.toDoubleOrNull()
}

private fun formatYuan(amount: Double): String {
    val rounded = if (amount % 1.0 == 0.0) amount.toInt().toString() else String.format(java.util.Locale.US, "%.1f", amount)
    return "¥$rounded"
}

private fun primarySeatPrice(result: FareResult, seatFilter: String): Pair<String, Double>? {
    if (seatFilter != "lowest") {
        val exact = result.prices.firstOrNull { it.seat == seatFilter }
        val amt = fareAmountValue(exact?.amount)
        if (exact != null && amt != null) return exact.seat to amt
        return null
    }
    return result.prices.mapNotNull { p ->
        fareAmountValue(p.amount)?.let { p.seat to it }
    }.minByOrNull { it.second }
}

private fun seatAvailabilityState(result: FareResult, seatFilter: String): String? {
    val avail = result.availability ?: return null
    if (avail.status != "success") return null
    val seats = if (seatFilter == "lowest") avail.seats else avail.seats.filter { it.seat == seatFilter }
    if (seats.isEmpty()) return null
    if (seats.any { it.status == "available" || it.status == "has_ticket" || it.availability.orEmpty().contains("有") }) return "available"
    if (seats.any { it.status == "limited" || (it.availability?.toIntOrNull() ?: 0) > 0 }) return "limited"
    return "sold_out"
}

/**
 * Aggregated compact comparison board for multi-train fare queries (`>= 2` trains).
 * Replaces vertical stacking of full cards with a single scannable RailCard + top decision anchors
 * + sort/seat/tier/availability filters + accordion rows + fullscreen comparison sheet.
 */
@Composable
fun FareResultList(
    results: List<TicketFareDisplay>,
    modifier: Modifier = Modifier,
    onTrainTap: (String) -> Unit = {},
) {
    if (results.size <= 1) {
        results.firstOrNull()?.let { StructuredFareCard(it.value, modifier, onTrainTap = onTrainTap) }
        return
    }
    var selectedBucket by remember(results) { mutableStateOf("all") }
    var sortBy by remember(results) { mutableStateOf("time") } // "time" | "price" | "duration"
    var seatFilter by remember(results) { mutableStateOf("lowest") }
    var onlyAvailable by remember(results) { mutableStateOf(false) }
    var showAll by remember(results) { mutableStateOf(false) }
    var expandedKey by remember(results) { mutableStateOf<String?>(null) }
    var showFullscreen by remember(results) { mutableStateOf(false) }

    val availableSeatClasses = remember(results) {
        val preferredOrder = listOf("二等座", "一等座", "商务座", "特等座", "硬卧", "软卧", "硬座", "无座")
        val found = results.flatMap { it.value.prices.map { p -> p.seat } }.distinct()
        found.sortedBy { s -> preferredOrder.indexOf(s).let { if (it < 0) 999 else it } }
    }
    val hasAvailabilityData = remember(results) {
        results.any { it.value.availability?.status == "success" && it.value.availability.seats.isNotEmpty() }
    }

    val lowestOverall = remember(results, seatFilter) {
        results.mapNotNull { primarySeatPrice(it.value, seatFilter)?.second }.minOrNull()
    }
    val fastestMinutes = remember(results) {
        results.map { parseDurationMinutes(it.value.duration) }.filter { it < Int.MAX_VALUE }.minOrNull()
    }
    val fastestLabel = remember(results, fastestMinutes) {
        results.firstOrNull { parseDurationMinutes(it.value.duration) == fastestMinutes }?.value?.duration
    }
    val availableTrainCount = remember(results, seatFilter) {
        results.count { seatAvailabilityState(it.value, seatFilter) in setOf("available", "limited") }
    }

    val buckets = listOf(
        "all" to "全部",
        "high_speed" to "高速",
        "emu" to "动集",
        "conventional" to "普速",
    )

    val filtered = remember(results, selectedBucket, seatFilter, onlyAvailable, sortBy) {
        results.asSequence()
            .filter { item ->
                selectedBucket == "all" ||
                    RailTheme.filterBucket(item.value.trainMeta?.tier, item.value.trainCode) == selectedBucket
            }
            .filter { item ->
                !onlyAvailable || seatAvailabilityState(item.value, seatFilter) in setOf("available", "limited")
            }
            .sortedWith(
                when (sortBy) {
                    "price" -> compareBy<TicketFareDisplay> { primarySeatPrice(it.value, seatFilter)?.second ?: Double.MAX_VALUE }
                        .thenBy { parseMinutesOfDay(it.value.startTime) }
                    "duration" -> compareBy<TicketFareDisplay> { parseDurationMinutes(it.value.duration) }
                        .thenBy { parseMinutesOfDay(it.value.startTime) }
                    else -> compareBy<TicketFareDisplay> { parseMinutesOfDay(it.value.startTime) }
                }
            )
            .toList()
    }

    val first = results.first().value
    val routeTitle = listOfNotNull(first.fromStation?.takeIf(String::isNotBlank), first.toStation?.takeIf(String::isNotBlank))
        .joinToString(" → ").ifBlank { "车票比价" }

    RailCard(
        modifier = modifier.fillMaxWidth().testTag("fare-result-list"),
        contentPadding = PaddingValues(16.dp),
    ) {
        Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
            RailCardHeader(
                title = routeTitle,
                icon = "ticket",
                tone = RailTone.ACCENT,
                subtitle = listOfNotNull(first.date?.takeIf(String::isNotBlank), "共 ${results.size} 趟").joinToString(" · "),
                trailing = {
                    if (results.size > 5) {
                        RailButton(
                            label = "全屏比价",
                            onClick = { showFullscreen = true },
                            style = RailButtonStyle.TONAL,
                            icon = "external-link",
                            compact = true,
                        )
                    }
                },
            )

            val comparisons = results.mapNotNull { row ->
                row.value.comparison?.let { "${row.value.trainCode} · $it" }
            }
            if (comparisons.isNotEmpty()) {
                BasicText("同日同区间、同席别比较 · 排除已知无票及候补", style = fareCaptionStyle())
                comparisons.take(6).forEach { BasicText(it, style = fareBodyStyle()) }
            }

            // Decision insight anchors
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                FareAnchorTile(
                    label = "最低价",
                    value = lowestOverall?.let(::formatYuan) ?: "—",
                    active = sortBy == "price",
                    tone = RailTone.POSITIVE,
                    onClick = { sortBy = "price" },
                    modifier = Modifier.weight(1f),
                )
                FareAnchorTile(
                    label = "最快历时",
                    value = fastestLabel ?: "—",
                    active = sortBy == "duration",
                    tone = RailTone.INFO,
                    onClick = { sortBy = "duration" },
                    modifier = Modifier.weight(1f),
                )
                FareAnchorTile(
                    label = if (hasAvailabilityData) "有票车次" else "全部车次",
                    value = if (hasAvailabilityData) "${availableTrainCount}趟" else "${results.size}趟",
                    active = onlyAvailable,
                    tone = RailTone.ACCENT,
                    onClick = { if (hasAvailabilityData) onlyAvailable = !onlyAvailable else sortBy = "time" },
                    modifier = Modifier.weight(1f),
                )
            }

            // Sort + speed-tier filters
            Row(
                Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()).testTag("fare-filter-row"),
                horizontalArrangement = Arrangement.spacedBy(6.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                RailChip("发车↑", selected = sortBy == "time", onClick = { sortBy = "time" })
                RailChip("最低价↑", selected = sortBy == "price", onClick = { sortBy = "price" })
                RailChip("历时↑", selected = sortBy == "duration", onClick = { sortBy = "duration" })
                buckets.forEach { (key, label) ->
                    RailChip(
                        label = label,
                        selected = selectedBucket == key,
                        onClick = { selectedBucket = key },
                        tag = "fare-filter-$key",
                    )
                }
                if (hasAvailabilityData) {
                    RailChip("只看有票", selected = onlyAvailable, onClick = { onlyAvailable = !onlyAvailable })
                }
            }

            // Seat-class switcher
            if (availableSeatClasses.size >= 2) {
                Row(
                    Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    RailChip("最低席别", selected = seatFilter == "lowest", onClick = { seatFilter = "lowest" })
                    availableSeatClasses.forEach { seat ->
                        RailChip(seat, selected = seatFilter == seat, onClick = { seatFilter = seat })
                    }
                }
            }

            if (filtered.isEmpty()) {
                RailEmptyState(
                    icon = "filter",
                    title = "暂无匹配车次",
                    body = "调整速度等级或余票筛选后查看",
                    tone = RailTone.NEUTRAL,
                    actionLabel = "重置筛选",
                    onAction = { selectedBucket = "all"; onlyAvailable = false; seatFilter = "lowest" },
                )
            } else {
                val visible = if (showAll || filtered.size <= 5) filtered else filtered.take(5)
                Column {
                    visible.forEachIndexed { idx, item ->
                        val v = item.value
                        val rowKey = "${v.trainCode.orEmpty()}_${v.startTime.orEmpty()}_$idx"
                        val pricePair = primarySeatPrice(v, seatFilter)
                        val isLowest = lowestOverall != null && pricePair?.second == lowestOverall
                        val isFastest = fastestMinutes != null && parseDurationMinutes(v.duration) == fastestMinutes
                        CompactFareRow(
                            value = v,
                            seatFilter = seatFilter,
                            pricePair = pricePair,
                            availState = seatAvailabilityState(v, seatFilter),
                            isLowest = isLowest,
                            isFastest = isFastest,
                            expanded = expandedKey == rowKey,
                            onToggle = { expandedKey = if (expandedKey == rowKey) null else rowKey },
                            onTrainTap = onTrainTap,
                        )
                        if (idx < visible.lastIndex) RailDivider()
                    }
                }

                if (filtered.size > 5) {
                    Row(
                        Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        RailButton(
                            label = if (showAll) "收起列表" else "展开全部（余 ${filtered.size - 5} 趟）",
                            onClick = { showAll = !showAll },
                            modifier = Modifier.weight(1f),
                            style = RailButtonStyle.GHOST,
                            icon = if (showAll) "chevron-up" else "chevron-down",
                            compact = true,
                        )
                        RailButton(
                            label = "全屏比价",
                            onClick = { showFullscreen = true },
                            style = RailButtonStyle.TONAL,
                            icon = "external-link",
                            compact = true,
                        )
                    }
                }
            }
        }
    }

    if (showFullscreen) {
        FareFullscreenCompareDialog(
            title = routeTitle,
            date = first.date,
            results = results,
            initialSort = sortBy,
            initialSeat = seatFilter,
            initialBucket = selectedBucket,
            initialOnlyAvailable = onlyAvailable,
            availableSeatClasses = availableSeatClasses,
            hasAvailabilityData = hasAvailabilityData,
            onTrainTap = { code -> showFullscreen = false; onTrainTap(code) },
            onDismiss = { showFullscreen = false },
        )
    }
}

@Composable
private fun FareAnchorTile(
    label: String,
    value: String,
    active: Boolean,
    tone: RailTone,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
) {
    val (bg, fg) = if (active) tone.colors() else RailTheme.surfaceVariant to RailTheme.inkPrimary
    val shape = RoundedCornerShape(12.dp)
    Column(
        modifier
            .heightIn(min = 54.dp)
            .clip(shape)
            .background(bg)
            .clickable(role = Role.Button, onClick = onClick)
            .padding(horizontal = 10.dp, vertical = 8.dp),
        verticalArrangement = Arrangement.spacedBy(2.dp),
    ) {
        BasicText(label, maxLines = 1, style = RailTheme.captionStyle(if (active) fg else RailTheme.inkTertiary))
        BasicText(
            value,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
            style = RailTheme.tabularStyle(if (active) fg else RailTheme.inkPrimary, sizeSp = 15f, weight = FontWeight.Bold),
        )
    }
}

@Composable
private fun CompactFareRow(
    value: FareResult,
    seatFilter: String,
    pricePair: Pair<String, Double>?,
    availState: String?,
    isLowest: Boolean,
    isFastest: Boolean,
    expanded: Boolean,
    onToggle: () -> Unit,
    onTrainTap: (String) -> Unit,
) {
    Column(Modifier.fillMaxWidth()) {
        Row(
            Modifier.fillMaxWidth()
                .heightIn(min = 64.dp)
                .clip(RoundedCornerShape(12.dp))
                .clickable(role = Role.Button, onClick = onToggle)
                .padding(vertical = 10.dp, horizontal = 2.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    BasicText(
                        "${value.startTime ?: "--:--"} → ${value.arriveTime ?: "--:--"}",
                        style = RailTheme.tabularStyle(RailTheme.inkPrimary, sizeSp = 15.5f, weight = FontWeight.Bold),
                    )
                    TrainTierBadge(
                        trainCode = value.trainCode ?: "车次",
                        trainMeta = value.trainMeta,
                    )
                }
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    BasicText(
                        listOfNotNull(
                            listOfNotNull(value.fromStation, value.toStation).takeIf { it.size == 2 }?.joinToString("→"),
                            value.duration,
                        ).joinToString(" · "),
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                        modifier = Modifier.weight(1f, fill = false),
                        style = RailTheme.captionStyle(RailTheme.inkSecondary),
                    )
                    if (isLowest) RailStatusPill("最低", tone = RailTone.POSITIVE)
                    if (isFastest) RailStatusPill("最快", tone = RailTone.INFO)
                }
            }

            Column(horizontalAlignment = Alignment.End, verticalArrangement = Arrangement.spacedBy(3.dp)) {
                BasicText(
                    pricePair?.let { formatYuan(it.second) } ?: "—",
                    style = RailTheme.tabularStyle(
                        if (isLowest) RailTheme.positive else RailTheme.inkPrimary,
                        sizeSp = 17f,
                        weight = FontWeight.Bold,
                    ),
                )
                val seatNote = buildString {
                    val label = if (seatFilter == "lowest") pricePair?.first.orEmpty() else seatFilter
                    if (label.isNotBlank()) append(label)
                    when (availState) {
                        "available" -> append(if (isNotEmpty()) " · 有票" else "有票")
                        "limited" -> append(if (isNotEmpty()) " · 少量" else "少量")
                        "sold_out" -> append(if (isNotEmpty()) " · 候补" else "候补")
                    }
                }
                if (seatNote.isNotBlank()) {
                    BasicText(
                        seatNote,
                        style = RailTheme.captionStyle(
                            when (availState) {
                                "available" -> RailTheme.positive
                                "limited" -> RailTheme.warning
                                "sold_out" -> RailTheme.inkTertiary
                                else -> RailTheme.inkSecondary
                            }
                        ),
                    )
                }
            }
            RailIcon(if (expanded) "chevron-up" else "chevron-down", Modifier.size(16.dp), RailTheme.inkTertiary)
        }

        RailReveal(expanded) {
            Column(
                Modifier.fillMaxWidth()
                    .padding(bottom = 10.dp)
                    .clip(RoundedCornerShape(12.dp))
                    .background(RailTheme.surfaceVariant)
                    .padding(12.dp),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Row(
                    Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    value.prices.forEach { p ->
                        val seatAvail = value.availability?.seats?.firstOrNull { it.seat == p.seat }
                        Column(
                            Modifier.clip(RoundedCornerShape(10.dp))
                                .background(RailTheme.surface)
                                .padding(horizontal = 10.dp, vertical = 7.dp),
                            verticalArrangement = Arrangement.spacedBy(2.dp),
                        ) {
                            BasicText(p.seat, style = RailTheme.captionStyle(RailTheme.inkSecondary))
                            BasicText(
                                fareAmountValue(p.amount)?.let(::formatYuan) ?: (p.amount ?: "—"),
                                style = RailTheme.tabularStyle(RailTheme.inkPrimary, sizeSp = 14f, weight = FontWeight.Bold),
                            )
                            seatAvail?.let { sa ->
                                BasicText(
                                    sa.availability?.takeIf(String::isNotBlank) ?: sa.status,
                                    style = RailTheme.captionStyle(
                                        when (sa.status) {
                                            "available", "has_ticket" -> RailTheme.positive
                                            "limited" -> RailTheme.warning
                                            else -> RailTheme.inkTertiary
                                        }
                                    ),
                                )
                            }
                        }
                    }
                }
                value.trainCode?.takeIf(String::isNotBlank)?.let { code ->
                    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.End) {
                        RailButton(
                            label = "查看 $code 详情",
                            onClick = { onTrainTap(code) },
                            style = RailButtonStyle.TONAL,
                            icon = "train",
                            compact = true,
                        )
                    }
                }
            }
        }
    }
}

@Composable
private fun FareFullscreenCompareDialog(
    title: String,
    date: String?,
    results: List<TicketFareDisplay>,
    initialSort: String,
    initialSeat: String,
    initialBucket: String,
    initialOnlyAvailable: Boolean,
    availableSeatClasses: List<String>,
    hasAvailabilityData: Boolean,
    onTrainTap: (String) -> Unit,
    onDismiss: () -> Unit,
) {
    var sortBy by remember { mutableStateOf(initialSort) }
    var seatFilter by remember { mutableStateOf(initialSeat) }
    var bucket by remember { mutableStateOf(initialBucket) }
    var onlyAvailable by remember { mutableStateOf(initialOnlyAvailable) }
    var timeSlot by remember { mutableStateOf("all") } // all | morning | afternoon | evening
    var fromFilter by remember { mutableStateOf("all") }
    var expandedKey by remember { mutableStateOf<String?>(null) }

    val fromStations = remember(results) {
        results.mapNotNull { it.value.fromStation?.takeIf(String::isNotBlank) }.distinct()
    }
    val lowestOverall = remember(results, seatFilter) {
        results.mapNotNull { primarySeatPrice(it.value, seatFilter)?.second }.minOrNull()
    }
    val fastestMinutes = remember(results) {
        results.map { parseDurationMinutes(it.value.duration) }.filter { it < Int.MAX_VALUE }.minOrNull()
    }

    val filtered = remember(results, bucket, seatFilter, onlyAvailable, timeSlot, fromFilter, sortBy) {
        results.asSequence()
            .filter { bucket == "all" || RailTheme.filterBucket(it.value.trainMeta?.tier, it.value.trainCode) == bucket }
            .filter { !onlyAvailable || seatAvailabilityState(it.value, seatFilter) in setOf("available", "limited") }
            .filter { fromFilter == "all" || it.value.fromStation == fromFilter }
            .filter {
                val mins = parseMinutesOfDay(it.value.startTime)
                when (timeSlot) {
                    "morning" -> mins < 12 * 60
                    "afternoon" -> mins in (12 * 60) until (18 * 60)
                    "evening" -> mins >= 18 * 60
                    else -> true
                }
            }
            .sortedWith(
                when (sortBy) {
                    "price" -> compareBy<TicketFareDisplay> { primarySeatPrice(it.value, seatFilter)?.second ?: Double.MAX_VALUE }
                        .thenBy { parseMinutesOfDay(it.value.startTime) }
                    "duration" -> compareBy<TicketFareDisplay> { parseDurationMinutes(it.value.duration) }
                        .thenBy { parseMinutesOfDay(it.value.startTime) }
                    else -> compareBy<TicketFareDisplay> { parseMinutesOfDay(it.value.startTime) }
                }
            )
            .toList()
    }

    Dialog(
        onDismissRequest = onDismiss,
        properties = DialogProperties(usePlatformDefaultWidth = false),
    ) {
        Column(
            Modifier.fillMaxSize()
                .background(RailTheme.canvas)
                .padding(horizontal = 16.dp, vertical = 12.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            RailTopBar(
                title = title,
                subtitle = listOfNotNull(date, "筛选后 ${filtered.size} / ${results.size} 趟").joinToString(" · "),
                onBack = onDismiss,
            )
            Row(Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                RailChip("发车↑", selected = sortBy == "time", onClick = { sortBy = "time" })
                RailChip("最低价↑", selected = sortBy == "price", onClick = { sortBy = "price" })
                RailChip("历时↑", selected = sortBy == "duration", onClick = { sortBy = "duration" })
                if (hasAvailabilityData) RailChip("只看有票", selected = onlyAvailable, onClick = { onlyAvailable = !onlyAvailable })
            }
            Row(Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                listOf("all" to "全天", "morning" to "上午", "afternoon" to "下午", "evening" to "晚间").forEach { (k, l) ->
                    RailChip(l, selected = timeSlot == k, onClick = { timeSlot = k })
                }
                if (fromStations.size >= 2) {
                    RailChip("全部发站", selected = fromFilter == "all", onClick = { fromFilter = "all" })
                    fromStations.forEach { st ->
                        RailChip(st, selected = fromFilter == st, onClick = { fromFilter = st })
                    }
                }
            }
            if (availableSeatClasses.size >= 2) {
                Row(Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    RailChip("最低席别", selected = seatFilter == "lowest", onClick = { seatFilter = "lowest" })
                    availableSeatClasses.forEach { seat ->
                        RailChip(seat, selected = seatFilter == seat, onClick = { seatFilter = seat })
                    }
                }
            }
            RailCard(Modifier.weight(1f).fillMaxWidth(), contentPadding = PaddingValues(horizontal = 14.dp, vertical = 6.dp)) {
                if (filtered.isEmpty()) {
                    RailEmptyState(icon = "filter", title = "没有符合条件的车次", body = "放宽时段、车站或余票筛选后再试")
                } else {
                    Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState())) {
                        filtered.forEachIndexed { idx, item ->
                            val v = item.value
                            val key = "fs_${v.trainCode}_${v.startTime}_$idx"
                            val pricePair = primarySeatPrice(v, seatFilter)
                            CompactFareRow(
                                value = v,
                                seatFilter = seatFilter,
                                pricePair = pricePair,
                                availState = seatAvailabilityState(v, seatFilter),
                                isLowest = lowestOverall != null && pricePair?.second == lowestOverall,
                                isFastest = fastestMinutes != null && parseDurationMinutes(v.duration) == fastestMinutes,
                                expanded = expandedKey == key,
                                onToggle = { expandedKey = if (expandedKey == key) null else key },
                                onTrainTap = onTrainTap,
                            )
                            if (idx < filtered.lastIndex) RailDivider()
                        }
                    }
                }
            }
        }
    }
}

@Composable
internal fun FareCardFrame(
    modifier: Modifier = Modifier,
    title: String = "车票票价",
    badge: String = "票价口径未确认",
    headerContent: (@Composable RowScope.() -> Unit)? = null,
    content: @Composable ColumnScope.() -> Unit,
) {
    val badgeTone = when (badge) {
        "实际执行票价" -> RailTone.INFO
        "公布参考票价" -> RailTone.NEUTRAL
        else -> RailTone.NEUTRAL
    }
    RailCard(
        modifier = modifier.fillMaxWidth(),
        contentPadding = PaddingValues(16.dp),
        tag = "fare-card",
    ) {
        Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
            Row(
                Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(10.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                RailIconTile("ticket", tone = RailTone.ACCENT, size = 36.dp, iconSize = 18.dp)
                if (headerContent != null) {
                    Row(
                        Modifier.weight(1f),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(6.dp),
                        content = headerContent,
                    )
                } else {
                    BasicText(
                        title,
                        Modifier.weight(1f),
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                        style = RailTheme.titleStyle(RailTheme.inkPrimary),
                    )
                }
                RailStatusPill(text = badge, tone = badgeTone)
            }
            content()
        }
    }
}

@Composable
internal fun StructuredFareCard(
    value: FareResult,
    modifier: Modifier = Modifier,
    onRefresh: (() -> Unit)? = null,
    onTrainTap: ((String) -> Unit)? = null,
) {
    var details by remember(value) { mutableStateOf(false) }
    val badge = fareBasisLabel(value)
    val subtitle = if (value.availability == null) "票价" else "票价与余票"
    val fallbackTitle = listOfNotNull(value.trainCode, subtitle).joinToString(" · ")
    val headerSlot: (@Composable RowScope.() -> Unit)? = value.trainCode?.let { code ->
        {
            val badgeShape = RoundedCornerShape(RailTheme.badgeRadius)
            val badgeModifier = if (onTrainTap != null) {
                Modifier.heightIn(min = 44.dp)
                    .clip(badgeShape)
                    .clickable(role = Role.Button) { onTrainTap(code) }
                    .testTag("fare-train-badge")
            } else {
                Modifier.testTag("fare-train-badge")
            }
            TrainTierBadge(trainCode = code, trainMeta = value.trainMeta, modifier = badgeModifier)
            BasicText(
                subtitle,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
                style = RailTheme.captionStyle(RailTheme.inkSecondary),
            )
        }
    }
    FareCardFrame(modifier, fallbackTitle, badge, headerContent = headerSlot) {
        value.comparison?.let { FareNotice("同日同区间比价 · $it", RailTone.POSITIVE) }
        val usePriceTimes = value.priceStatus in setOf("success", "partial") &&
            (value.startTime != null || value.arriveTime != null)
        val useAvailabilityTimes = !usePriceTimes &&
            (value.availability?.startTime != null || value.availability?.arriveTime != null)
        val heroStart = when {
            usePriceTimes -> value.startTime
            useAvailabilityTimes -> value.availability?.startTime
            else -> null
        }
        val heroArrive = when {
            usePriceTimes -> value.arriveTime
            useAvailabilityTimes -> value.availability?.arriveTime
            else -> null
        }
        val heroDuration = value.duration ?: value.availability?.duration

        // Hero strip: big tabular times + duration track + stations + date
        Column(
            Modifier.fillMaxWidth()
                .clip(RoundedCornerShape(RailTheme.controlRadius))
                .background(RailTheme.surfaceVariant)
                .padding(14.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            if (heroStart != null || heroArrive != null) {
                Row(
                    Modifier.fillMaxWidth(),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    Column(Modifier.weight(1f), horizontalAlignment = Alignment.Start, verticalArrangement = Arrangement.spacedBy(2.dp)) {
                        BasicText(heroStart ?: "—", style = RailTheme.heroTimeStyle(RailTheme.inkPrimary))
                        BasicText(
                            value.fromStation ?: "起点未提供",
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                            style = RailTheme.cardBodyStyle(RailTheme.inkSecondary).copy(fontWeight = FontWeight.Medium),
                        )
                    }
                    Column(Modifier.weight(0.95f), horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.spacedBy(5.dp)) {
                        if (!heroDuration.isNullOrBlank()) {
                            BasicText(
                                heroDuration,
                                style = RailTheme.tabularStyle(RailTheme.inkSecondary, sizeSp = 12f, weight = FontWeight.Medium),
                            )
                        }
                        Row(
                            Modifier.fillMaxWidth(),
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.spacedBy(4.dp),
                        ) {
                            Box(Modifier.size(5.dp).clip(CircleShape).background(RailTheme.accent))
                            Spacer(Modifier.weight(1f).height(1.5.dp).background(RailTheme.outlineStrong))
                            RailIcon("train", Modifier.size(14.dp), RailTheme.accent)
                            Spacer(Modifier.weight(1f).height(1.5.dp).background(RailTheme.outlineStrong))
                            Box(Modifier.size(5.dp).clip(CircleShape).background(RailTheme.accent))
                        }
                    }
                    Column(Modifier.weight(1f), horizontalAlignment = Alignment.End, verticalArrangement = Arrangement.spacedBy(2.dp)) {
                        BasicText(heroArrive ?: "—", style = RailTheme.heroTimeStyle(RailTheme.inkPrimary))
                        BasicText(
                            value.toStation ?: "终点未提供",
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                            style = RailTheme.cardBodyStyle(RailTheme.inkSecondary).copy(fontWeight = FontWeight.Medium),
                        )
                    }
                }
            } else {
                BasicText(
                    "${value.fromStation ?: "起点未提供"} → ${value.toStation ?: "终点未提供"}",
                    style = RailTheme.titleStyle(RailTheme.inkPrimary),
                )
            }
            Row(
                Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(12.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(5.dp)) {
                    RailIcon("calendar", Modifier.size(14.dp), RailTheme.inkTertiary)
                    BasicText(
                        value.date ?: "日期未提供",
                        style = RailTheme.tabularStyle(RailTheme.inkSecondary, sizeSp = 12.5f, weight = FontWeight.Medium),
                    )
                }
                if (heroStart == null && heroArrive == null && !heroDuration.isNullOrBlank()) {
                    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(5.dp)) {
                        RailIcon("clock", Modifier.size(14.dp), RailTheme.inkTertiary)
                        BasicText(
                            "历时 $heroDuration",
                            style = RailTheme.tabularStyle(RailTheme.inkSecondary, sizeSp = 12.5f, weight = FontWeight.Medium),
                        )
                    }
                }
                if (useAvailabilityTimes) {
                    BasicText("余票接口区间时刻", style = RailTheme.captionStyle(RailTheme.inkTertiary))
                }
            }
        }

        if (value.priceStatus == "partial") FareNotice("金额不完整；未提供的席别金额不是0元。", tone = RailTone.WARNING)
        when (value.priceStatus) {
            "empty" -> FareNotice("未查到该车次、日期和区间的精确票价记录。", tone = RailTone.NEUTRAL)
            "not_requested" -> FareNotice("未查询票价。", tone = RailTone.NEUTRAL)
            "failed" -> FareNotice(value.priceError ?: "票价查询失败，请稍后重试。", tone = RailTone.DANGER)
        }
        value.availability?.let { available ->
            when (available.status) {
                "failed" -> {
                    val detail = available.error?.takeIf(String::isNotBlank) ?: "请稍后重试"
                    FareNotice(if (detail.contains("余票查询失败")) detail else "余票查询失败：$detail", tone = RailTone.DANGER)
                }
                "empty" -> FareNotice("未找到符合本次查询条件的余票记录，不能据此判断停运或所有席别无票。", tone = RailTone.NEUTRAL)
                "not_requested" -> FareNotice("未查询余票。", tone = RailTone.NEUTRAL)
                "partial" -> FareNotice("余票信息不完整；未提供不代表无票。", tone = RailTone.WARNING)
            }
        }

        // Seat classes with tabular prices and semantic availability pills
        val seats = fareSeatNames(value)
        if (seats.isNotEmpty()) {
            Column(Modifier.fillMaxWidth()) {
                if (value.availability == null) {
                    FareSeatRow("席别", "票价", header = true)
                } else {
                    FareCombinedRow("席别", "票价", "查询时余票", header = true)
                }
                seats.forEachIndexed { index, seat ->
                    val amount = fareAmount(value.prices.firstOrNull { it.seat == seat })
                    val available = value.availability?.seats?.firstOrNull { it.seat == seat }
                    if (value.availability == null) {
                        FareSeatRow(seat, amount)
                    } else {
                        FareCombinedRow(seat, amount, availabilityLabel(available), availabilityTone(available))
                    }
                    if (index < seats.lastIndex) RailDivider()
                }
            }
        }

        if (value.priceStatus in setOf("success", "partial") && value.prices.isEmpty()) {
            FareNotice("接口未提供席别金额。", tone = RailTone.NEUTRAL)
        }

        val notices = buildList {
            add(value.note.ifBlank { "票价可作为购票参考。" })
            value.availability?.takeIf { it.status != "not_requested" }?.let { available ->
                add(available.note?.takeIf(String::isNotBlank)
                    ?: "余票为查询时快照，不能保证购票时仍然有票；请以 12306 购票页面显示为准。")
                if (available.seats.any { it.status == "waitlist" }) add("候补不保证兑现。")
                if (available.timeDiscrepancy.isNotEmpty()) add("票价与余票查询时刻不一致，两份原始值保留在查询详情中。")
            }
        }.flatMap { it.split('；', '。').map(String::trim).filter(String::isNotEmpty) }.distinct()
        if (notices.isNotEmpty()) FareNotice(notices.joinToString("；") + "。", tone = RailTone.NEUTRAL)

        if (onRefresh != null) {
            Row(
                Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                val snapshotTime = value.availability?.fetchedAt?.takeIf(String::isNotBlank)
                    ?: value.fetchedAt?.takeIf(String::isNotBlank)
                BasicText(
                    text = snapshotTime?.let { "快照：$it" } ?: "实时余票快照",
                    style = RailTheme.tabularStyle(RailTheme.inkTertiary, sizeSp = 12.5f, weight = FontWeight.Normal),
                )
                RailIconButton(
                    icon = "refresh",
                    contentDescription = "刷新快照",
                    onClick = onRefresh,
                    tint = RailTheme.accent,
                    container = RailTheme.accentContainer,
                    iconSize = 18.dp,
                    tag = "fare-refresh-snapshot",
                )
            }
        }

        val detailsShape = RoundedCornerShape(12.dp)
        Column(
            Modifier.fillMaxWidth()
                .clip(detailsShape)
                .background(RailTheme.surfaceVariant),
        ) {
            Row(
                Modifier.fillMaxWidth()
                    .heightIn(min = 44.dp)
                    .clip(detailsShape)
                    .clickable(role = Role.Button) { details = !details }
                    .padding(horizontal = 12.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                RailIcon("link", Modifier.size(16.dp), RailTheme.inkTertiary)
                BasicText(
                    if (value.availability == null) "票价来源与查询详情" else "来源与查询详情",
                    Modifier.weight(1f),
                    style = RailTheme.captionStyle(RailTheme.inkSecondary),
                )
                RailIcon(if (details) "chevron-up" else "chevron-down", Modifier.size(15.dp), RailTheme.inkTertiary)
            }
            if (details) {
                RailDivider(inset = 12.dp)
                Column(Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 6.dp)) {
                    FareDetailRow("数据日期", value.date ?: "未提供")
                    FareDetailRow("票价状态", fareStatusLabel(value.priceStatus))
                    FareDetailRow("票价采样", value.fetchedAt ?: "未提供")
                    FareDetailRow("票价口径", badge)
                    BasicText("票价来源", Modifier.padding(top = 8.dp, bottom = 4.dp), style = fareCaptionStyle())
                    if (value.sources.isEmpty()) BasicText("来源未提供", style = fareBodyStyle())
                    value.sources.forEach { MarkdownAnswer("<$it>") }
                    value.availability?.let { available ->
                        Spacer(Modifier.height(8.dp))
                        RailDivider()
                        FareDetailRow("余票状态", fareStatusLabel(available.status))
                        FareDetailRow("余票采样", available.fetchedAt ?: "未提供")
                        if (available.startTime != null || available.arriveTime != null) {
                            FareDetailRow("余票区间时刻", "${available.startTime ?: "—"}–${available.arriveTime ?: "—"}")
                        }
                        available.duration?.let { FareDetailRow("余票历时", it) }
                        BasicText("余票来源", Modifier.padding(vertical = 4.dp), style = fareCaptionStyle())
                        if (available.sources.isEmpty()) BasicText("来源未提供", style = fareBodyStyle())
                        available.sources.forEach { MarkdownAnswer("<$it>") }
                    }
                    Spacer(Modifier.height(4.dp))
                }
            }
        }
    }
}

private fun fareBodyStyle() = RailTheme.cardBodyStyle(RailTheme.inkPrimary)

private fun fareCaptionStyle() = RailTheme.captionStyle(RailTheme.inkSecondary)

@Composable
private fun FareNotice(text: String, tone: RailTone = RailTone.NEUTRAL) {
    val (bg, fg) = tone.colors()
    val icon = when (tone) {
        RailTone.DANGER -> "cloud-error"
        RailTone.WARNING -> "warning"
        else -> "info"
    }
    Row(
        Modifier.fillMaxWidth()
            .clip(RoundedCornerShape(10.dp))
            .background(bg)
            .padding(horizontal = 12.dp, vertical = 10.dp),
        horizontalArrangement = Arrangement.spacedBy(8.dp),
        verticalAlignment = Alignment.Top,
    ) {
        RailIcon(icon, Modifier.padding(top = 1.dp).size(16.dp), fg)
        BasicText(
            text,
            Modifier.weight(1f),
            style = RailTheme.captionStyle(if (tone == RailTone.NEUTRAL) RailTheme.inkSecondary else fg).copy(lineHeight = 18.sp),
        )
    }
}

@Composable
private fun FareDetailRow(label: String, value: String) {
    Row(
        Modifier.fillMaxWidth().padding(vertical = 6.dp),
        horizontalArrangement = Arrangement.spacedBy(12.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        BasicText(label, Modifier.weight(0.38f), style = fareCaptionStyle())
        BasicText(
            value,
            Modifier.weight(0.62f),
            style = RailTheme.tabularStyle(RailTheme.inkPrimary, sizeSp = 12.5f, weight = FontWeight.Medium),
        )
    }
}

private fun fareSeatNames(value: FareResult): List<String> =
    (value.prices.map { it.seat } + value.availability?.seats.orEmpty().map { it.seat }).distinct()

private fun fareAmount(price: FarePrice?): String =
    price?.amount?.let { "$it ${if (price.currency == "CNY") "元" else price.currency}" } ?: "未提供"

internal fun availabilityLabel(seat: AvailabilitySeat?): String = when (seat?.status) {
    "available" -> seat.availability?.takeIf { it.all(Char::isDigit) && it.toLongOrNull()?.let { n -> n > 0 } == true }?.let { "$it 张" } ?: "查询时有票"
    "unavailable" -> "查询时无票"
    "waitlist" -> "候补"
    else -> "未提供"
}

private fun availabilityTone(seat: AvailabilitySeat?): RailTone = when (seat?.status) {
    "available" -> {
        val count = seat.availability?.takeIf { it.all(Char::isDigit) }?.toLongOrNull()
        if (count != null && count in 1L..10L) RailTone.WARNING else RailTone.POSITIVE
    }
    "waitlist" -> RailTone.WARNING
    "unavailable" -> RailTone.DANGER
    else -> RailTone.NEUTRAL
}

private fun fareStatusLabel(status: String) = when (status) {
    "success" -> "已查到"; "partial" -> "信息不完整"; "empty" -> "无匹配记录"; "failed" -> "查询失败"; else -> "未查询"
}

@Composable
private fun FareCombinedRow(
    seat: String,
    amount: String,
    available: String,
    tone: RailTone = RailTone.NEUTRAL,
    header: Boolean = false,
) {
    Row(
        Modifier.fillMaxWidth()
            .then(
                if (header) {
                    Modifier.clip(RoundedCornerShape(RailTheme.badgeRadius))
                        .background(RailTheme.surfaceVariant)
                        .heightIn(min = 32.dp)
                        .padding(horizontal = 10.dp, vertical = 6.dp)
                } else {
                    Modifier.heightIn(min = 48.dp)
                        .padding(horizontal = 10.dp, vertical = 8.dp)
                },
            ),
        horizontalArrangement = Arrangement.spacedBy(8.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        BasicText(
            seat,
            Modifier.weight(1.05f),
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
            style = if (header) RailTheme.overlineStyle(RailTheme.inkSecondary)
            else RailTheme.cardBodyStyle(RailTheme.inkPrimary).copy(fontWeight = FontWeight.Medium),
        )
        BasicText(
            amount,
            Modifier.weight(0.95f),
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
            style = if (header) RailTheme.overlineStyle(RailTheme.inkSecondary)
            else RailTheme.tabularStyle(RailTheme.inkPrimary, sizeSp = 14.5f, weight = FontWeight.SemiBold),
        )
        Box(Modifier.weight(0.95f), contentAlignment = Alignment.CenterEnd) {
            if (header) {
                BasicText(available, style = RailTheme.overlineStyle(RailTheme.inkSecondary))
            } else {
                RailStatusPill(text = available, tone = tone)
            }
        }
    }
}

internal fun fareBasisLabel(value: FareResult): String = when (value.fareBasis) {
    "executed" -> "实际执行票价"
    "published" -> "公布参考票价"
    // Explicit unknown values remain unknown; do not reinterpret them using current defaults.
    null -> when {
        value.sources.any { "queryAllPublicPrice" in it } -> "公布参考票价"
        "公布参考票价" in value.note || "公布票价" in value.note -> "公布参考票价"
        "实际执行票价" in value.note -> "实际执行票价"
        else -> "票价口径未确认"
    }
    else -> "票价口径未确认"
}

internal fun fareClipboardText(value: FareResult): String = buildString {
    append(listOfNotNull(value.trainCode, value.date, value.fromStation, value.toStation).joinToString(" · "))
    append(" · ").append(fareBasisLabel(value)).append("\n")
    append("票价状态：").append(fareStatusLabel(value.priceStatus)).append("\n")
    if (value.priceStatus == "failed") append(value.priceError ?: "票价查询失败").append("\n")
    else if (value.priceStatus == "empty") append("未查到精确票价记录\n")
    if (value.startTime != null || value.arriveTime != null) append("票价接口区间时刻：${value.startTime ?: "—"}–${value.arriveTime ?: "—"}\n")
    value.duration?.let { append("票价历时：$it\n") }
    fareSeatNames(value).forEach { seat ->
        append("$seat：票价 ${fareAmount(value.prices.firstOrNull { it.seat == seat })}")
        if (value.availability != null) append("；余票 ${availabilityLabel(value.availability.seats.firstOrNull { it.seat == seat })}")
        append("\n")
    }
    append(value.note.ifBlank { "票价可作为购票参考。" })
    value.fetchedAt?.let { append("\n票价采样时刻：$it") }
    value.sources.forEach { append("\n票价来源：$it") }
    value.availability?.let { available ->
        append("\n余票状态：${fareStatusLabel(available.status)}")
        available.error?.let { append("\n余票错误：$it") }
        append("\n余票采样时刻：${available.fetchedAt ?: "未提供"}")
        if (available.startTime != null || available.arriveTime != null) append("\n余票接口区间时刻：${available.startTime ?: "—"}–${available.arriveTime ?: "—"}")
        available.duration?.let { append("\n余票历时：$it") }
        available.note?.let { append("\n$it") }
        if (available.timeDiscrepancy.isNotEmpty()) append("\n接口时刻冲突字段：${available.timeDiscrepancy.joinToString("、")}")
        available.seats.filter { it.status == "unknown" && it.rawValue != null }.forEach { append("\n${it.seat}余票原值：${it.rawValue}") }
        available.sources.forEach { append("\n余票来源：$it") }
    }
}

/** Remove only receipt rows whose identity, interval, times and every amount match a parsed card. */
internal fun farePresentationBody(source: String, results: List<DisplayResult>): String {
    val fares = results.filterIsInstance<TicketFareDisplay>().map { it.value }
    if (fares.isEmpty()) return source
    val scope = Regex("^(.+)→(.+)（(\\d{4}-\\d{2}-\\d{2})）票价：$")
    val row = Regex("^([A-Z]?[0-9]{1,5}[A-Z]?) (.+?)→(.+?) (.+?)–(.+?)（历时 (.+?)）：(.+)$")
    val price = Regex("^(.+?) ([0-9]+(?:\\.[0-9]+)?) 元$")
    return source.split(Regex("\\n[ \\t]*\\n")).joinToString("\n\n") { block ->
        val lines = block.lines()
        val heading = lines.mapNotNull { scope.matchEntire(it.trim()) }.singleOrNull()
        if (heading == null) block else {
            val candidates = fares.filter { it.date == heading.groupValues[3] }
            val covered = lines.filter { line ->
                val match = row.matchEntire(line.trim()) ?: return@filter false
                val seats = match.groupValues[7].split("、").map { price.matchEntire(it.trim()) }
                candidates.any { fare ->
                    fare.availability == null && fare.priceStatus == "success" && fare.trainCode == match.groupValues[1] &&
                        fare.fromStation == match.groupValues[2] && fare.toStation == match.groupValues[3] &&
                        fare.startTime == match.groupValues[4] && fare.arriveTime == match.groupValues[5] &&
                        fare.duration == match.groupValues[6] && seats.all { it != null } &&
                        fare.prices.all { it.currency == "CNY" && it.amount != null } &&
                        seats.map { "${it!!.groupValues[1]}:${it.groupValues[2].toBigDecimal().stripTrailingZeros().toPlainString()}" }.sorted() ==
                        fare.prices.map { "${it.seat}:${it.amount!!.toBigDecimal().stripTrailingZeros().toPlainString()}" }.sorted()
                }
            }.toSet()
            lines.filterNot { it in covered }.joinToString("\n")
        }
    }
}

@Composable
internal fun FareReceiptCard(lines: List<FareReceiptLine>) {
    FareCardFrame {
        lines.forEach { line ->
            when (line) {
                is FareReceiptLine.Text -> if (line.value.isNotBlank()) {
                    Column(
                        Modifier.fillMaxWidth()
                            .clip(RoundedCornerShape(12.dp))
                            .background(RailTheme.surfaceVariant)
                            .padding(12.dp),
                    ) {
                        MarkdownAnswer(line.value)
                    }
                }
                is FareReceiptLine.Prices -> {
                    BasicText(
                        line.row.description,
                        Modifier.fillMaxWidth()
                            .clip(RoundedCornerShape(12.dp))
                            .background(RailTheme.accentContainer)
                            .padding(12.dp),
                        style = RailTheme.labelStyle(RailTheme.accentOnContainer).copy(fontWeight = FontWeight.SemiBold),
                    )
                    Column(Modifier.fillMaxWidth()) {
                        FareSeatRow("席别", "票价", header = true)
                        line.row.seats.forEachIndexed { idx, seat ->
                            FareSeatRow(seat.label, "${seat.amount} 元")
                            if (idx < line.row.seats.lastIndex) RailDivider()
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun FareSeatRow(label: String, amount: String, header: Boolean = false) {
    Row(
        Modifier.fillMaxWidth()
            .then(
                if (header) {
                    Modifier.clip(RoundedCornerShape(RailTheme.badgeRadius))
                        .background(RailTheme.surfaceVariant)
                        .heightIn(min = 32.dp)
                        .padding(horizontal = 10.dp, vertical = 6.dp)
                } else {
                    Modifier.heightIn(min = 48.dp)
                        .padding(horizontal = 10.dp, vertical = 10.dp)
                },
            ),
        horizontalArrangement = Arrangement.spacedBy(12.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        BasicText(
            label,
            Modifier.weight(1f),
            style = if (header) RailTheme.overlineStyle(RailTheme.inkSecondary)
            else RailTheme.cardBodyStyle(RailTheme.inkPrimary).copy(fontWeight = FontWeight.Medium),
        )
        BasicText(
            amount,
            style = if (header) RailTheme.overlineStyle(RailTheme.inkSecondary)
            else RailTheme.tabularStyle(RailTheme.accent, sizeSp = 15f, weight = FontWeight.SemiBold),
        )
    }
}
