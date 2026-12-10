package org.openrailfanai.app

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.background
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawing
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.windowInsetsPadding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicText
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject

private enum class WorkbenchTool {
    HOME,
    STATION_SCREEN,
    RAIL_ROUTE,
    TRAIN_SCHEDULE,
    TICKET_QUERY,
    EMU_ROUTING,
    PHOTO_SPOT,
    RAIL_LORE,
    DATA_EXPORT,
}

private val QUICK_STATIONS = listOf("北京南", "上海虹桥", "南京南", "广州南")
private val QUICK_ROUTE_PAIRS = listOf(
    "北京" to "上海",
    "广州" to "成都",
    "杭州" to "西安",
)

/**
 * "工具" tab of the 3-tab workspace: zero-LLM rail tools with one-tap handoff to AI Agent.
 */
@Composable
fun ToolsWorkbenchScreen(
    baseUrl: String?,
    onOpenRailCodeLookup: () -> Unit,
    onAskWithContext: (String, UiContextPayload) -> Unit,
    onTrainTap: (String) -> Unit,
    onOpenCameraOcr: () -> Unit,
    modifier: Modifier = Modifier,
    applySystemInsets: Boolean = true,
) {
    val cleanBaseUrl = remember(baseUrl) {
        baseUrl?.trim()?.trimEnd('/')?.takeIf(String::isNotBlank)
    }
    var activeTool by remember { mutableStateOf(WorkbenchTool.HOME) }

    BackHandler(enabled = activeTool != WorkbenchTool.HOME) {
        activeTool = WorkbenchTool.HOME
    }

    val safeMod = if (applySystemInsets) Modifier.windowInsetsPadding(WindowInsets.safeDrawing).imePadding() else Modifier
    Column(
        modifier = modifier
            .fillMaxSize()
            .background(RailTheme.canvas)
            .then(safeMod)
            .testTag("tools-workbench-screen"),
    ) {
        when (activeTool) {
            WorkbenchTool.HOME -> ToolsWorkbenchHome(
                onOpenRailCodeLookup = onOpenRailCodeLookup,
                onOpenStationScreen = { activeTool = WorkbenchTool.STATION_SCREEN },
                onOpenRailRoute = { activeTool = WorkbenchTool.RAIL_ROUTE },
                onOpenTrainSchedule = { activeTool = WorkbenchTool.TRAIN_SCHEDULE },
                onOpenTicketQuery = { activeTool = WorkbenchTool.TICKET_QUERY },
                onOpenEmuRouting = { activeTool = WorkbenchTool.EMU_ROUTING },
                onOpenPhotoSpot = { activeTool = WorkbenchTool.PHOTO_SPOT },
                onOpenRailLore = { activeTool = WorkbenchTool.RAIL_LORE },
                onOpenDataExport = { activeTool = WorkbenchTool.DATA_EXPORT },
                onOpenCameraOcr = onOpenCameraOcr,
            )

            WorkbenchTool.STATION_SCREEN -> StationScreenToolView(
                baseUrl = cleanBaseUrl,
                onBack = { activeTool = WorkbenchTool.HOME },
                onAskWithContext = onAskWithContext,
                onTrainTap = onTrainTap,
            )

            WorkbenchTool.RAIL_ROUTE -> RailRouteToolView(
                baseUrl = cleanBaseUrl,
                onBack = { activeTool = WorkbenchTool.HOME },
                onAskWithContext = onAskWithContext,
            )

            WorkbenchTool.TRAIN_SCHEDULE -> TrainScheduleToolView(
                baseUrl = cleanBaseUrl,
                onBack = { activeTool = WorkbenchTool.HOME },
                onAskWithContext = onAskWithContext,
                onTrainTap = onTrainTap,
            )

            WorkbenchTool.TICKET_QUERY -> TicketQueryToolView(
                baseUrl = cleanBaseUrl,
                onBack = { activeTool = WorkbenchTool.HOME },
                onAskWithContext = onAskWithContext,
                onTrainTap = onTrainTap,
            )

            WorkbenchTool.EMU_ROUTING -> EmuRoutingToolView(
                baseUrl = cleanBaseUrl,
                onBack = { activeTool = WorkbenchTool.HOME },
                onAskWithContext = onAskWithContext,
                onTrainTap = onTrainTap,
            )

            WorkbenchTool.PHOTO_SPOT -> PhotoSpotToolView(
                baseUrl = cleanBaseUrl,
                onBack = { activeTool = WorkbenchTool.HOME },
                onAskWithContext = onAskWithContext,
            )

            WorkbenchTool.RAIL_LORE -> RailLoreToolView(
                baseUrl = cleanBaseUrl,
                onBack = { activeTool = WorkbenchTool.HOME },
                onAskWithContext = onAskWithContext,
            )

            WorkbenchTool.DATA_EXPORT -> DataExportToolView(
                baseUrl = cleanBaseUrl,
                onBack = { activeTool = WorkbenchTool.HOME },
                onAskWithContext = onAskWithContext,
            )
        }
    }
}

@Composable
private fun ToolsWorkbenchHome(
    onOpenRailCodeLookup: () -> Unit,
    onOpenStationScreen: () -> Unit,
    onOpenRailRoute: () -> Unit,
    onOpenTrainSchedule: () -> Unit,
    onOpenTicketQuery: () -> Unit,
    onOpenEmuRouting: () -> Unit,
    onOpenPhotoSpot: () -> Unit,
    onOpenRailLore: () -> Unit,
    onOpenDataExport: () -> Unit,
    onOpenCameraOcr: () -> Unit,
) {
    Column(
        modifier = Modifier
            .fillMaxSize()
            .verticalScroll(rememberScrollState())
            .padding(horizontal = RailTheme.gutter, vertical = 12.dp),
        verticalArrangement = Arrangement.spacedBy(RailTheme.space4),
    ) {
        RailLargeTitle(
            title = "工具",
            subtitle = "全工具对人开放 · 零延迟直查 · 支持 CSV 导出",
        )

        // Featured hero card 1: 本地数据筛选导出 (CSV)
        RailCard(
            modifier = Modifier.fillMaxWidth(),
            onClick = onOpenDataExport,
            contentPadding = PaddingValues(RailTheme.space4),
            tag = "tool-card-data-export",
        ) {
            Column(
                modifier = Modifier.fillMaxWidth(),
                verticalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(12.dp),
                ) {
                    RailIconTile(
                        icon = "file",
                        tone = RailTone.POSITIVE,
                        size = 48.dp,
                        iconSize = 24.dp,
                    )
                    Column(
                        modifier = Modifier.weight(1f),
                        verticalArrangement = Arrangement.spacedBy(3.dp),
                    ) {
                        BasicText(
                            text = "本地数据筛选导出",
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                            style = RailTheme.headlineStyle(RailTheme.inkPrimary),
                        )
                        BasicText(
                            text = "动车组、机位、车站、热梗等多维筛选导出（默认 CSV）",
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                            style = RailTheme.captionStyle(RailTheme.inkSecondary),
                        )
                    }
                    RailIcon("chevron", Modifier.size(18.dp), RailTheme.inkTertiary)
                }
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    RailStatusPill(
                        text = "CSV / JSON · 离线库直出",
                        tone = RailTone.POSITIVE,
                        dot = true,
                    )
                }
            }
        }

        // Featured hero card 2: 新旧车次互查
        RailCard(
            modifier = Modifier.fillMaxWidth(),
            onClick = onOpenRailCodeLookup,
            contentPadding = PaddingValues(RailTheme.space4),
            tag = "tool-card-rail-code",
        ) {
            Column(
                modifier = Modifier.fillMaxWidth(),
                verticalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(12.dp),
                ) {
                    RailIconTile(
                        icon = "compare",
                        tone = RailTone.ACCENT,
                        size = 48.dp,
                        iconSize = 24.dp,
                    )
                    Column(
                        modifier = Modifier.weight(1f),
                        verticalArrangement = Arrangement.spacedBy(3.dp),
                    ) {
                        BasicText(
                            text = "新旧车次互查",
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                            style = RailTheme.headlineStyle(RailTheme.inkPrimary),
                        )
                        BasicText(
                            text = "输入旧号或新号，秒查改号对照与区间",
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                            style = RailTheme.captionStyle(RailTheme.inkSecondary),
                        )
                    }
                    RailIcon("chevron", Modifier.size(18.dp), RailTheme.inkTertiary)
                }
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    RailStatusPill(
                        text = "CR 2026 · 离线",
                        tone = RailTone.POSITIVE,
                        dot = true,
                    )
                }
            }
        }

        // 2-column grid of all human-facing lookup & utility tools
        Column(verticalArrangement = Arrangement.spacedBy(RailTheme.space3)) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(RailTheme.space3),
            ) {
                WorkbenchToolGridCard(
                    title = "查时刻",
                    description = "经停时刻、车型与停站",
                    icon = "clock",
                    tone = RailTone.ACCENT,
                    tag = "tool-card-train-schedule",
                    onClick = onOpenTrainSchedule,
                    modifier = Modifier.weight(1f),
                )
                WorkbenchToolGridCard(
                    title = "查余票票价",
                    description = "两站直达余票与各席别",
                    icon = "ticket",
                    tone = RailTone.INFO,
                    tag = "tool-card-ticket-query",
                    onClick = onOpenTicketQuery,
                    modifier = Modifier.weight(1f),
                )
            }
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(RailTheme.space3),
            ) {
                WorkbenchToolGridCard(
                    title = "查交路",
                    description = "动车组担当与当日交路",
                    icon = "repeat",
                    tone = RailTone.VIOLET,
                    tag = "tool-card-emu-routing",
                    onClick = onOpenEmuRouting,
                    modifier = Modifier.weight(1f),
                )
                WorkbenchToolGridCard(
                    title = "车站大屏",
                    description = "实时到发、站台与车型",
                    icon = "monitor",
                    tone = RailTone.INFO,
                    tag = "tool-card-station-screen",
                    onClick = onOpenStationScreen,
                    modifier = Modifier.weight(1f),
                )
            }
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(RailTheme.space3),
            ) {
                WorkbenchToolGridCard(
                    title = "径路里程",
                    description = "高铁最短 / 既有线对比",
                    icon = "route",
                    tone = RailTone.POSITIVE,
                    tag = "tool-card-rail-route",
                    onClick = onOpenRailRoute,
                    modifier = Modifier.weight(1f),
                )
                WorkbenchToolGridCard(
                    title = "查机位",
                    description = "离线拍车机位与机位图",
                    icon = "camera",
                    tone = RailTone.WARNING,
                    tag = "tool-card-photo-spot",
                    onClick = onOpenPhotoSpot,
                    modifier = Modifier.weight(1f),
                )
            }
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(RailTheme.space3),
            ) {
                WorkbenchToolGridCard(
                    title = "查热梗科普",
                    description = "外号、黑话与铁路科普",
                    icon = "book",
                    tone = RailTone.POSITIVE,
                    tag = "tool-card-rail-lore",
                    onClick = onOpenRailLore,
                    modifier = Modifier.weight(1f),
                )
                WorkbenchToolGridCard(
                    title = "拍车识票",
                    description = "多模态识图 · 端侧 OCR 兜底",
                    icon = "scan",
                    tone = RailTone.WARNING,
                    tag = "tool-card-camera-ocr",
                    onClick = onOpenCameraOcr,
                    modifier = Modifier.weight(1f),
                )
            }
        }

        // Compact VIOLET sparkles row
        RailCard(
            modifier = Modifier.fillMaxWidth(),
            color = RailTheme.violetContainer,
            elevation = 0,
            shape = RoundedCornerShape(RailTheme.controlRadius),
            contentPadding = PaddingValues(horizontal = 14.dp, vertical = 12.dp),
        ) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                RailIcon(
                    name = "sparkles",
                    modifier = Modifier.size(16.dp),
                    tint = RailTheme.violet,
                )
                BasicText(
                    text = "所有工具同时对人类与 AI Agent 开放",
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    style = RailTheme.labelStyle(RailTheme.violet).copy(fontWeight = FontWeight.Medium),
                )
            }
        }
    }
}

@Composable
private fun WorkbenchToolGridCard(
    title: String,
    description: String,
    icon: String,
    tone: RailTone,
    tag: String,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
) {
    RailCard(
        modifier = modifier.heightIn(min = 128.dp),
        onClick = onClick,
        contentPadding = PaddingValues(RailTheme.space4),
        tag = tag,
    ) {
        Column(
            modifier = Modifier.fillMaxWidth(),
            verticalArrangement = Arrangement.spacedBy(14.dp),
        ) {
            RailIconTile(
                icon = icon,
                tone = tone,
                size = 42.dp,
                iconSize = 20.dp,
            )
            Column(verticalArrangement = Arrangement.spacedBy(3.dp)) {
                BasicText(
                    text = title,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    style = RailTheme.titleStyle(RailTheme.inkPrimary),
                )
                BasicText(
                    text = description,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    style = RailTheme.captionStyle(RailTheme.inkSecondary),
                )
            }
        }
    }
}

@Composable
private fun StationScreenToolView(
    baseUrl: String?,
    onBack: () -> Unit,
    onAskWithContext: (String, UiContextPayload) -> Unit,
    onTrainTap: (String) -> Unit,
) {
    val scope = rememberCoroutineScope()
    var stationInput by remember { mutableStateOf("") }
    var loading by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }
    var result by remember { mutableStateOf<StationScreenResult?>(null) }
    var activeJob by remember { mutableStateOf<Job?>(null) }

    fun queryStation(rawStation: String) {
        val station = rawStation.trim()
        if (station.isEmpty()) {
            error = "请输入车站名称，例如 北京南、上海虹桥"
            return
        }
        if (baseUrl == null) {
            error = "设备内服务尚未就绪，请稍后重试"
            return
        }
        activeJob?.cancel()
        activeJob = scope.launch {
            loading = true
            error = null
            try {
                result = withContext(Dispatchers.IO) {
                    WorkbenchRepository(baseUrl).stationScreen(station)
                }
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                error = e.message?.takeIf(String::isNotBlank) ?: "车站大屏查询失败，请稍后重试"
            } finally {
                loading = false
            }
        }
    }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .testTag("tool-station-screen-view"),
    ) {
        WorkbenchToolTopBar(
            title = "车站实时大屏",
            onBack = onBack,
            askAiEnabled = result != null,
            onAskAi = {
                val res = result ?: return@WorkbenchToolTopBar
                val stationName = res.station?.takeIf(String::isNotBlank) ?: stationInput.trim()
                val payload = JSONObject()
                    .put("station", stationName)
                    .put("total", res.total)
                    .apply {
                        res.date?.let { put("date", it) }
                        res.fetchedAt?.let { put("fetched_at", it) }
                        if (res.rows.isNotEmpty()) {
                            put(
                                "rows_preview",
                                JSONArray().also { arr ->
                                    res.rows.take(15).forEach { row ->
                                        arr.put(
                                            JSONObject()
                                                .put("train_code", row.trainCode)
                                                .apply {
                                                    row.toStation?.let { put("to_station", it) }
                                                    row.departTime?.let { put("depart_time", it) }
                                                    row.platform?.let { put("platform", it) }
                                                    row.trainModel?.let { put("train_model", it) }
                                                },
                                        )
                                    }
                                },
                            )
                        }
                    }
                val ctx = UiContextPayload(
                    sourcePage = "station_screen",
                    summary = "$stationName 大屏（${res.total} 趟）",
                    payload = payload,
                )
                onAskWithContext("分析一下 $stationName 当前大屏里的重点车型和动车组", ctx)
            },
        )

        // Search input + query button
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .padding(horizontal = RailTheme.gutter, vertical = 4.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            RailTextField(
                value = stationInput,
                onValueChange = { stationInput = it },
                placeholder = "输入站名，如 北京南、上海虹桥、广州南",
                leadingIcon = "search",
                tag = "station-screen-input",
                keyboardOptions = KeyboardOptions(imeAction = ImeAction.Search),
                keyboardActions = KeyboardActions(onSearch = { queryStation(stationInput) }),
                modifier = Modifier.weight(1f),
                trailing = if (stationInput.isNotEmpty()) {
                    {
                        RailIconButton(
                            icon = "close",
                            contentDescription = "清空输入",
                            onClick = { stationInput = "" },
                            tint = RailTheme.inkSecondary,
                            size = 44.dp,
                            iconSize = 16.dp,
                        )
                    }
                } else {
                    null
                },
            )
            RailButton(
                label = if (loading) "查询中" else "查询",
                onClick = { queryStation(stationInput) },
                style = RailButtonStyle.PRIMARY,
                enabled = !loading && stationInput.isNotBlank(),
                compact = true,
                tag = "station-screen-query-btn",
            )
        }

        // Quick station chips
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .horizontalScroll(rememberScrollState())
                .padding(horizontal = RailTheme.gutter, vertical = 4.dp),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            QUICK_STATIONS.forEach { station ->
                RailChip(
                    label = station,
                    selected = stationInput.trim() == station,
                    onClick = {
                        stationInput = station
                        queryStation(station)
                    },
                )
            }
        }

        // Scrollable results
        Column(
            modifier = Modifier
                .weight(1f)
                .fillMaxWidth()
                .verticalScroll(rememberScrollState())
                .padding(horizontal = RailTheme.gutter, vertical = 10.dp),
            verticalArrangement = Arrangement.spacedBy(RailTheme.space3),
        ) {
            when {
                loading -> WorkbenchLoadingCard("正在获取「${stationInput.trim()}」实时大屏…")

                error != null -> RailCard(contentPadding = PaddingValues(RailTheme.space2)) {
                    RailEmptyState(
                        icon = "warning",
                        title = "查询失败",
                        body = error.orEmpty(),
                        tone = RailTone.DANGER,
                    )
                }

                result != null -> {
                    val res = result!!
                    StationScreenCard(
                        value = res,
                        onTrainTap = onTrainTap,
                        onRefresh = { queryStation(res.station ?: stationInput) },
                    )
                }

                else -> RailCard(contentPadding = PaddingValues(RailTheme.space2)) {
                    RailEmptyState(
                        icon = "monitor",
                        title = "车站实时大屏",
                        body = "输入任意全国铁路客运站名，或点击上方热门车站，实时查看候车室、站台、到发时刻与担当车型。",
                        tone = RailTone.INFO,
                    )
                }
            }
        }
    }
}

@Composable
private fun RailRouteToolView(
    baseUrl: String?,
    onBack: () -> Unit,
    onAskWithContext: (String, UiContextPayload) -> Unit,
) {
    val scope = rememberCoroutineScope()
    var fromStation by remember { mutableStateOf("") }
    var toStation by remember { mutableStateOf("") }
    var lineName by remember { mutableStateOf("") }
    var mode by remember { mutableStateOf("shortest") }
    var loading by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }
    var result by remember { mutableStateOf<RailRouteResult?>(null) }
    var activeJob by remember { mutableStateOf<Job?>(null) }

    fun queryRoute(rawFrom: String, rawTo: String, targetMode: String, rawLine: String = lineName) {
        val from = rawFrom.trim()
        val to = rawTo.trim()
        val line = rawLine.trim()
        if (targetMode == "designated" && line.isEmpty()) {
            error = "指定线路查询请输入线路名，例如 京沪线、京广线"
            return
        }
        if (targetMode != "designated" && (from.isEmpty() || to.isEmpty())) {
            error = "请输入起点站和终点站"
            return
        }
        if (baseUrl == null) {
            error = "设备内服务尚未就绪，请稍后重试"
            return
        }
        activeJob?.cancel()
        activeJob = scope.launch {
            loading = true
            error = null
            try {
                result = withContext(Dispatchers.IO) {
                    WorkbenchRepository(baseUrl).railRoute(
                        fromStation = from,
                        toStation = to,
                        mode = targetMode,
                        lineName = line.takeIf { targetMode == "designated" && it.isNotEmpty() },
                    )
                }
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                error = e.message?.takeIf(String::isNotBlank) ?: "径路与里程查询失败，请稍后重试"
            } finally {
                loading = false
            }
        }
    }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .testTag("tool-rail-route-view"),
    ) {
        WorkbenchToolTopBar(
            title = "径路与里程图",
            onBack = onBack,
            askAiEnabled = result != null,
            onAskAi = {
                val res = result ?: return@WorkbenchToolTopBar
                val from = res.fromStation?.takeIf(String::isNotBlank) ?: fromStation.trim()
                val to = res.toStation?.takeIf(String::isNotBlank) ?: toStation.trim()
                val modeLabel = res.modeLabel?.takeIf(String::isNotBlank)
                    ?: if (res.mode == "designated") "既有线指定径路" else "高铁最短径路"
                val payload = JSONObject()
                    .put("from_station", from)
                    .put("to_station", to)
                    .put("mode", res.mode)
                    .put("mode_label", modeLabel)
                    .apply {
                        res.totalDistanceKm?.let { put("total_distance_km", it) }
                        res.lineName?.let { put("line_name", it) }
                        if (res.segments.isNotEmpty()) {
                            put(
                                "segments",
                                JSONArray().also { arr ->
                                    res.segments.forEach { seg ->
                                        arr.put(
                                            JSONObject()
                                                .put("line_name", seg.lineName)
                                                .apply {
                                                    seg.fromStation?.let { put("from_station", it) }
                                                    seg.toStation?.let { put("to_station", it) }
                                                    seg.distanceKm?.let { put("distance_km", it) }
                                                },
                                        )
                                    }
                                },
                            )
                        }
                    }
                val ctx = UiContextPayload(
                    sourcePage = "rail_route",
                    summary = "${from}→${to}（$modeLabel）",
                    payload = payload,
                )
                onAskWithContext("对比分析一下 $from 到 $to 的${modeLabel}与沿途主要线路", ctx)
            },
        )

        // From / To station inputs + swap icon button
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .padding(horizontal = RailTheme.gutter, vertical = 4.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            RailTextField(
                value = fromStation,
                onValueChange = { fromStation = it },
                placeholder = "起点站",
                leadingIcon = null,
                tag = "rail-route-from-input",
                keyboardOptions = KeyboardOptions(imeAction = ImeAction.Next),
                modifier = Modifier.weight(1f),
                trailing = if (fromStation.isNotEmpty()) {
                    {
                        RailIconButton(
                            icon = "close",
                            contentDescription = "清空输入",
                            onClick = { fromStation = "" },
                            tint = RailTheme.inkSecondary,
                            size = 44.dp,
                            iconSize = 15.dp,
                        )
                    }
                } else {
                    null
                },
            )
            RailIconButton(
                icon = "swap",
                contentDescription = "互换起终点",
                onClick = {
                    val tmp = fromStation
                    fromStation = toStation
                    toStation = tmp
                },
                tint = RailTheme.inkPrimary,
                container = RailTheme.surfaceVariant,
                size = 44.dp,
                iconSize = 18.dp,
                tag = "rail-route-swap-btn",
            )
            RailTextField(
                value = toStation,
                onValueChange = { toStation = it },
                placeholder = "终点站",
                leadingIcon = null,
                tag = "rail-route-to-input",
                keyboardOptions = KeyboardOptions(imeAction = ImeAction.Search),
                keyboardActions = KeyboardActions(onSearch = { queryRoute(fromStation, toStation, mode) }),
                modifier = Modifier.weight(1f),
                trailing = if (toStation.isNotEmpty()) {
                    {
                        RailIconButton(
                            icon = "close",
                            contentDescription = "清空输入",
                            onClick = { toStation = "" },
                            tint = RailTheme.inkSecondary,
                            size = 44.dp,
                            iconSize = 15.dp,
                        )
                    }
                } else {
                    null
                },
            )
        }

        // Quick pair chips
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .horizontalScroll(rememberScrollState())
                .padding(horizontal = RailTheme.gutter, vertical = 4.dp),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            QUICK_ROUTE_PAIRS.forEach { (from, to) ->
                RailChip(
                    label = "${from}→${to}",
                    selected = fromStation.trim() == from && toStation.trim() == to,
                    onClick = {
                        fromStation = from
                        toStation = to
                        queryRoute(from, to, mode)
                    },
                )
            }
        }

        // Mode toggle chips + Query button
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .padding(horizontal = RailTheme.gutter, vertical = 4.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Row(
                modifier = Modifier
                    .weight(1f)
                    .horizontalScroll(rememberScrollState()),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                RailChip(
                    label = "高铁最短",
                    selected = mode == "shortest",
                    icon = "zap",
                    onClick = {
                        mode = "shortest"
                        if (fromStation.isNotBlank() && toStation.isNotBlank()) {
                            queryRoute(fromStation, toStation, "shortest")
                        }
                    },
                )
                RailChip(
                    label = "既有线指定",
                    selected = mode == "designated",
                    icon = "track",
                    onClick = {
                        mode = "designated"
                        if (lineName.isNotBlank()) {
                            queryRoute(fromStation, toStation, "designated", lineName)
                        }
                    },
                )
            }
            RailButton(
                label = if (loading) "查询中" else "查询",
                onClick = { queryRoute(fromStation, toStation, mode, lineName) },
                style = RailButtonStyle.PRIMARY,
                enabled = !loading && (if (mode == "designated") lineName.isNotBlank() else (fromStation.isNotBlank() && toStation.isNotBlank())),
                compact = true,
                tag = "rail-route-query-btn",
            )
        }

        if (mode == "designated") {
            RailTextField(
                value = lineName,
                onValueChange = { lineName = it },
                placeholder = "指定线路名，如 京沪线、京广线、沪昆线",
                leadingIcon = "track",
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(horizontal = RailTheme.gutter, vertical = 4.dp),
                keyboardOptions = KeyboardOptions(imeAction = ImeAction.Search),
                keyboardActions = KeyboardActions(onSearch = { queryRoute(fromStation, toStation, "designated", lineName) }),
                tag = "rail-route-line-input",
            )
        }

        // Scrollable results
        Column(
            modifier = Modifier
                .weight(1f)
                .fillMaxWidth()
                .verticalScroll(rememberScrollState())
                .padding(horizontal = RailTheme.gutter, vertical = 10.dp),
            verticalArrangement = Arrangement.spacedBy(RailTheme.space3),
        ) {
            when {
                loading -> WorkbenchLoadingCard("正在计算 ${fromStation.trim()} → ${toStation.trim()} 铁路径路与里程…")

                error != null -> RailCard(contentPadding = PaddingValues(RailTheme.space2)) {
                    RailEmptyState(
                        icon = "warning",
                        title = "查询失败",
                        body = error.orEmpty(),
                        tone = RailTone.DANGER,
                    )
                }

                result != null -> {
                    val res = result!!
                    RailRouteCard(
                        value = res,
                        onSwitchMode = { newMode ->
                            mode = newMode
                            queryRoute(
                                rawFrom = res.fromStation ?: fromStation,
                                rawTo = res.toStation ?: toStation,
                                targetMode = newMode,
                            )
                        },
                    )
                }

                else -> RailCard(contentPadding = PaddingValues(RailTheme.space2)) {
                    RailEmptyState(
                        icon = "route",
                        title = "径路与里程对比",
                        body = "输入起终点站，或选择上方常用区间，即可对比高铁最短径路与既有线指定径路的分段线路和里程。",
                        tone = RailTone.POSITIVE,
                    )
                }
            }
        }
    }
}

@Composable
internal fun WorkbenchToolTopBar(
    title: String,
    onBack: () -> Unit,
    askAiEnabled: Boolean,
    onAskAi: () -> Unit,
) {
    RailTopBar(
        title = title,
        onBack = onBack,
        backTag = "workbench-tool-back",
        modifier = Modifier.padding(horizontal = 8.dp),
        actions = {
            RailButton(
                label = "问 AI",
                onClick = onAskAi,
                style = RailButtonStyle.TONAL,
                icon = "sparkles",
                enabled = askAiEnabled,
                compact = true,
                tag = "workbench-ask-ai",
            )
        },
    )
}

@Composable
internal fun WorkbenchLoadingCard(text: String) {
    RailCard(contentPadding = PaddingValues(RailTheme.space4)) {
        Row(
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            RailIcon("loader", Modifier.size(18.dp), RailTheme.accent)
            BasicText(
                text = text,
                style = RailTheme.cardBodyStyle(RailTheme.inkSecondary),
            )
        }
    }
}
