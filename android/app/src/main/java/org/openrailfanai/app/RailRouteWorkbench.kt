package org.openrailfanai.app

import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject

private val QUICK_ROUTE_PAIRS = listOf("北京" to "上海", "广州南" to "成都东", "杭州" to "西安")
private val viaSeparator = Regex("[,，、\\s→]+")
internal fun parseViaStations(input: String) = input.trim().split(viaSeparator).filter(String::isNotEmpty)

private enum class RouteField { FROM, TO, VIA, LINE }

private class RouteQuery(val from: String, val to: String, val line: String?, val via: List<String>) {
    val mode get() = if (line == null) "shortest" else "designated"
    val stations get() = listOf(from) + via + to

    fun validationError(): String? = when {
        line != null && line.isBlank() -> "请输入线路名，例如京沪线"
        from.isBlank() != to.isBlank() -> "请同时填写起点和终点。查整条线路时，两站均可留空。"
        line == null && from.isBlank() -> "请输入起点站和终点站"
        via.size > 3 -> "最多可设置 3 个经由站，请减少站点后重试。"
        stations.any { it.length > 64 } -> "站名过长，请核对站名"
        from.isNotBlank() && stations.zipWithNext().any { (a, b) -> a == b } -> "相邻站点不能相同"
        else -> null
    }
}

/** Only send the selected, bounded itinerary to the follow-up. Keep the map on the device. */
internal fun RailRouteResult.followUpContext(): UiContextPayload {
    val from = fromStation.orEmpty().take(64)
    val to = toStation.orEmpty().take(64)
    val via = viaStations.take(3).map { it.take(64) }
    val route = (listOf(from) + via + to).joinToString(" → ")
    val summary = "$route（${modeLabel.orEmpty().take(32)}）"
    val payload = JSONObject()
        .put("from_station", from)
        .put("to_station", to)
        .put("via_stations", JSONArray(via))
        .put("mode", mode.take(32))
        .put("line_name", lineName?.take(64))
        .put("mileage_basis", mileageBasis?.take(64))
        .put("total_distance_km", totalDistanceKm)
        .put("total_km_confident", confident)
        .put("is_partial", partial)
        .put("segment_count", segments.size)
    // Enforce the backend's 16 KiB UIContext budget even for cross-country
    // routes. Include both ends if the segment list needs to be abridged.
    val details = JSONArray()
    val indices = if (segments.size <= 36) segments.indices.toList()
                  else (0..17).toList() + (segments.size - 18..segments.lastIndex)
    var bytes = 0
    for (index in indices) {
        val seg = segments[index]
        val entry = JSONObject()
            .put("index", index).put("line_name", seg.lineName.take(64))
            .put("from_station", seg.fromStation?.take(64)).put("to_station", seg.toStation?.take(64))
            .put("distance_km", seg.distanceKm)
        bytes += entry.toString().toByteArray().size + 1
        if (bytes > 10_000) break
        details.put(entry)
    }
    payload.put("segments", details).put("truncated", details.length() < segments.size)
    return UiContextPayload("rail_route", summary, payload)
}

@Composable
internal fun RailRouteToolView(
    baseUrl: String?,
    onBack: () -> Unit,
    onAskWithContext: (String, UiContextPayload) -> Unit,
) {
    var from by rememberSaveable { mutableStateOf("") }
    var to by rememberSaveable { mutableStateOf("") }
    var line by rememberSaveable { mutableStateOf("") }
    var via by rememberSaveable { mutableStateOf("") }
    var viaVisible by rememberSaveable { mutableStateOf(false) }
    var designated by rememberSaveable { mutableStateOf(false) }
    var pending by remember(baseUrl) { mutableStateOf<RouteQuery?>(null) }
    var error by remember(baseUrl) { mutableStateOf<String?>(null) }
    var result by remember(baseUrl) { mutableStateOf<RailRouteResult?>(null) }
    var editing by remember { mutableStateOf<RouteField?>(null) }
    val focus = LocalFocusManager.current
    val scroll = rememberScrollState()

    fun invalidate(field: RouteField? = null) {
        pending = null
        result = null
        error = null
        editing = field
    }

    fun submit() {
        invalidate()
        val request = RouteQuery(from.trim(), to.trim(), line.trim().takeIf { designated },
            if (!designated && viaVisible) parseViaStations(via) else emptyList())
        error = request.validationError() ?: if (baseUrl == null) "设备内服务尚未就绪，请稍后重试" else null
        if (error == null) {
            focus.clearFocus()
            pending = request
        }
    }

    // An edit or a new query cancels the old effect. An older HTTP response
    // can never replace the next result or turn off its loading indicator.
    LaunchedEffect(pending, baseUrl) {
        val query = pending ?: return@LaunchedEffect
        val url = baseUrl ?: return@LaunchedEffect
        scroll.scrollTo(0)
        try {
            val response = withContext(Dispatchers.IO) {
                WorkbenchRepository(url).railRoute(query.from, query.to, query.mode, query.line, query.via)
            }
            if (pending === query) result = response
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (exception: Exception) {
            if (pending === query) error = exception.message?.takeIf(String::isNotBlank) ?: "径路查询失败，请稍后重试"
        } finally {
            if (pending === query) pending = null
        }
    }

    val answer = result?.takeIf { it.status in setOf("success", "partial") && it.error == null }
    Column(Modifier.fillMaxSize().testTag("tool-rail-route-view")) {
        WorkbenchToolTopBar(
            title = "径路与里程图",
            onBack = onBack,
            askAiEnabled = answer != null,
            onAskAi = {
                val context = answer?.followUpContext() ?: return@WorkbenchToolTopBar
                onAskWithContext("分析一下${context.summary}的沿途线路和区间里程", context)
            },
        )
        Column(
            Modifier.fillMaxWidth().weight(1f).verticalScroll(scroll)
                .padding(horizontal = RailTheme.gutter, vertical = 6.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            Row(
                Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                RouteInput(from, { invalidate(RouteField.FROM); from = it }, "起点站", "rail-route-from-input",
                    Modifier.weight(1f), next = true, submit = ::submit)
                RailIconButton(
                    icon = "swap", contentDescription = "互换起终点并反转经由顺序",
                    onClick = {
                        invalidate()
                        val previous = from
                        from = to
                        to = previous
                        via = parseViaStations(via).reversed().joinToString("、")
                    },
                    container = RailTheme.surfaceVariant, iconSize = 18.dp, tag = "rail-route-swap-btn",
                )
                RouteInput(to, { invalidate(RouteField.TO); to = it }, "终点站", "rail-route-to-input",
                    Modifier.weight(1f), next = designated || viaVisible, submit = ::submit)
            }
            if (designated) {
                RouteInput(line, { invalidate(RouteField.LINE); line = it }, "线路名，查全线可留空两站", "rail-route-line-input",
                    icon = "track", submit = ::submit)
            } else if (viaVisible) {
                RouteInput(via, { invalidate(RouteField.VIA); via = it }, "经由站，最多 3 站，用逗号分隔", "rail-route-via-input",
                    icon = "map-pin", submit = ::submit)
            }
            editing?.let { field ->
                val text = when (field) {
                    RouteField.FROM -> from
                    RouteField.TO -> to
                    RouteField.LINE -> line
                    RouteField.VIA -> via.split(viaSeparator).last()
                }.trim()
                if (baseUrl != null && text.length in 1..64) {
                    RouteSuggestions(baseUrl, field, text) { name ->
                        when (field) {
                            RouteField.FROM -> from = name
                            RouteField.TO -> to = name
                            RouteField.LINE -> line = name
                            RouteField.VIA -> via = (parseViaStations(via).dropLast(1) + name).joinToString("、")
                        }
                        editing = null
                    }
                }
            }
            Row(
                Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Row(
                    Modifier.weight(1f).horizontalScroll(rememberScrollState()).testTag("rail-route-mode-switcher"),
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    RailChip("铁路最短", !designated, tag = "rail-route-mode-shortest", onClick = {
                        if (designated) { invalidate(); designated = false }
                    })
                    RailChip("指定线路", designated, tag = "rail-route-mode-designated", onClick = {
                        if (!designated) { invalidate(); designated = true }
                    })
                    if (!designated) {
                        RailChip("经由", viaVisible, icon = if (viaVisible) "close" else "plus",
                            tag = "rail-route-via-toggle", onClick = {
                                invalidate()
                                viaVisible = !viaVisible
                                if (!viaVisible) via = ""
                            })
                    }
                }
                RailButton(
                    label = if (pending != null) "查询中" else "查询",
                    onClick = ::submit,
                    enabled = pending == null && if (designated) line.isNotBlank() else from.isNotBlank() && to.isNotBlank(),
                    compact = true, tag = "rail-route-query-btn",
                )
            }
            when {
                pending != null -> WorkbenchLoadingCard("正在查询径路与里程…")
                error != null -> RailCard {
                    RailEmptyState(icon = "warning", title = "暂时无法查询", body = error.orEmpty(), tone = RailTone.DANGER)
                }
                result != null -> RailRouteCard(result!!)
                else -> {
                    if (!designated && !viaVisible && editing == null) {
                        Row(Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                            horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            QUICK_ROUTE_PAIRS.forEach { (a, b) ->
                                RailChip("$a→$b", false, onClick = { from = a; to = b; submit() })
                            }
                        }
                    }
                    RailCard {
                        RailEmptyState(
                            icon = if (designated) "track" else "route",
                            title = if (designated) "按线路查站序" else "按轨网公里查最短径路",
                            body = when {
                                designated -> "输入京沪线等线路名。填写起点和终点可查询其中一段。"
                                viaVisible -> "按输入顺序经过指定车站，可填写相同起终点查折返径路。经由查询使用本地轨网。"
                                else -> "选择起终点，可加经由站。轨网径路展示线路走向，不表示列车运行方案。"
                            },
                            tone = RailTone.ACCENT,
                        )
                    }
                }
            }
        }
    }
}

@Composable
private fun RouteSuggestions(baseUrl: String, field: RouteField, text: String, onPick: (String) -> Unit) {
    var suggestions by remember(baseUrl, field, text) { mutableStateOf(emptyList<RailRouteSuggestion>()) }
    LaunchedEffect(baseUrl, field, text) {
        delay(180)
        suggestions = try {
            withContext(Dispatchers.IO) {
                WorkbenchRepository(baseUrl).routeSuggestions(text, field == RouteField.LINE)
            }.filter { it.name != text }
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (_: Exception) {
            // Suggestions are optional. An older backend still accepts typed queries.
            emptyList()
        }
    }
    if (suggestions.isNotEmpty()) {
        Row(Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()).testTag("rail-route-suggestions"),
            horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            suggestions.forEach { entry ->
                RailChip(
                    label = listOfNotNull(entry.name, entry.telecode).joinToString(" · "),
                    selected = false, tag = "rail-route-suggest-${entry.name}",
                    onClick = { onPick(entry.name) },
                )
            }
        }
    }
}

@Composable
private fun RouteInput(
    value: String, change: (String) -> Unit, hint: String, tag: String, modifier: Modifier = Modifier,
    icon: String? = null, next: Boolean = false, submit: () -> Unit,
) {
    RailTextField(
        value = value, onValueChange = change, placeholder = hint, tag = tag,
        leadingIcon = icon, modifier = modifier,
        keyboardOptions = KeyboardOptions(imeAction = if (next) ImeAction.Next else ImeAction.Search),
        keyboardActions = KeyboardActions(onSearch = { submit() }),
        trailing = if (value.isBlank()) null else {{
            RailIconButton(icon = "close", contentDescription = "清空${hint.substringBefore('，')}",
                onClick = { change("") }, tint = RailTheme.inkSecondary, iconSize = 15.dp)
        }},
    )
}
