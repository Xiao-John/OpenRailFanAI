package org.openrailfanai.app

import android.content.ClipData
import android.content.Context
import android.content.Intent
import androidx.compose.foundation.background
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicText
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.core.content.FileProvider
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.util.Locale

private val QUICK_TRAINS = listOf("G1", "G21", "D701", "Z1")
private val QUICK_TICKET_PAIRS = listOf("北京" to "上海", "上海" to "南京", "广州" to "深圳")
private val QUICK_PHOTO_QUERIES = listOf("北京", "上海", "广州", "京沪高铁")
private val LORE_CATEGORIES = listOf(
    "" to "全部",
    "emu_nickname" to "动车外号",
    "loco_nickname" to "机车外号",
    "railfan_slang" to "运转黑话",
    "rail_meme" to "铁圈热梗",
    "bureau_depot" to "路局段所",
    "rail_basics" to "铁路科普",
)
private val LORE_CATEGORY_LABELS = LORE_CATEGORIES.toMap()
private val EXPORT_FORMATS = listOf("csv" to "CSV（默认）", "json" to "JSON", "jsonl" to "JSONL")
private val EXPORT_LIMITS = listOf(200, 500, 1000, 5000, 10000)

@Composable
internal fun TrainScheduleToolView(
    onSettings: () -> Unit,
    onAction: (JSONObject, String, Boolean) -> Unit,
    baseUrl: String?,
    onBack: () -> Unit,
    onAskWithContext: (String, UiContextPayload) -> Unit,
    onTrainTap: (String) -> Unit,
) {
    val scope = rememberCoroutineScope()
    var trainInput by remember { mutableStateOf("") }
    var dateInput by remember { mutableStateOf("") }
    var loading by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }
    var result by remember { mutableStateOf<CapabilityInvokeResult?>(null) }
    var activeJob by remember { mutableStateOf<Job?>(null) }

    fun query(rawTrain: String, rawDate: String = dateInput) {
        val code = rawTrain.trim().uppercase(Locale.ROOT)
        if (code.isEmpty()) {
            error = "请输入车次，例如 G1、D701、Z1"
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
                val args = JSONObject().put("train", code).apply {
                    rawDate.trim().takeIf(String::isNotBlank)?.let { put("date", it) }
                }
                result = withContext(Dispatchers.IO) {
                    WorkbenchRepository(baseUrl).invokeCapability("train_schedule", args)
                }
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                error = e.message?.takeIf(String::isNotBlank) ?: "时刻表查询失败"
            } finally {
                loading = false
            }
        }
    }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .testTag("tool-train-schedule-view"),
    ) {
        WorkbenchToolTopBar(
            title = "查时刻",
            onBack = onBack,
            askAiEnabled = result != null && !loading && error == null && result?.status != "error",
            onAskAi = {
                val res = result ?: return@WorkbenchToolTopBar
                val code = res.arguments.getString("train")
                val ctx = UiContextPayload(
                    sourcePage = "train_schedule",
                    summary = "$code 时刻查询",
                    payload = res.snapshot(),
                )
                onAskWithContext("结合 $code ${res.date} 的时刻表，帮我分析车型、经停和运转亮点", ctx)
            },
        )

        Column(
            modifier = Modifier
                .fillMaxWidth()
                .padding(horizontal = RailTheme.gutter, vertical = 4.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                RailTextField(
                    value = trainInput,
                    onValueChange = { trainInput = it },
                    placeholder = "车次，如 G1 / D701",
                    leadingIcon = "clock",
                    modifier = Modifier.weight(1.2f),
                    keyboardOptions = KeyboardOptions(imeAction = ImeAction.Search),
                    keyboardActions = KeyboardActions(onSearch = { query(trainInput) }),
                    tag = "train-schedule-input",
                )
                RailTextField(
                    value = dateInput,
                    onValueChange = { dateInput = it },
                    placeholder = "日期(可选)",
                    modifier = Modifier.weight(1f),
                    keyboardOptions = KeyboardOptions(imeAction = ImeAction.Search),
                    keyboardActions = KeyboardActions(onSearch = { query(trainInput) }),
                )
                RailButton(
                    label = if (loading) "查询中" else "查询",
                    onClick = { query(trainInput) },
                    style = RailButtonStyle.PRIMARY,
                    enabled = !loading && trainInput.isNotBlank(),
                    compact = true,
                    tag = "train-schedule-query-btn",
                )
            }
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .horizontalScroll(rememberScrollState()),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                QUICK_TRAINS.forEach { code ->
                    RailChip(
                        label = code,
                        selected = trainInput.trim().equals(code, ignoreCase = true),
                        onClick = {
                            trainInput = code
                            query(code)
                        },
                    )
                }
            }
        }

        WorkbenchCapabilityResultBody(
            loading = loading,
            loadingText = "正在查询 ${trainInput.trim().uppercase(Locale.ROOT)} 时刻表…",
            error = error,
            result = result,
            onRetry = { query(trainInput) },
            onSettings = onSettings,
            onAction = onAction,
            emptyIcon = "clock",
            emptyTitle = "车次时刻直查",
            emptyBody = "输入车次（可附带 YYYY-MM-DD 日期），秒查经停站、到发时刻与车型信息。",
            baseUrl = baseUrl,
            onTrainTap = onTrainTap,
        )
    }
}

@Composable
internal fun TicketQueryToolView(
    onSettings: () -> Unit,
    onAction: (JSONObject, String, Boolean) -> Unit,
    baseUrl: String?,
    onBack: () -> Unit,
    onAskWithContext: (String, UiContextPayload) -> Unit,
    onTrainTap: (String) -> Unit,
) {
    val scope = rememberCoroutineScope()
    var fromInput by remember { mutableStateOf("") }
    var toInput by remember { mutableStateOf("") }
    var dateInput by remember { mutableStateOf("") }
    var loading by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }
    var result by remember { mutableStateOf<CapabilityInvokeResult?>(null) }
    var activeJob by remember { mutableStateOf<Job?>(null) }

    fun query(rawFrom: String, rawTo: String, rawDate: String = dateInput) {
        val from = rawFrom.trim()
        val to = rawTo.trim()
        if (from.isEmpty() || to.isEmpty()) {
            error = "请输入出发站和到达站"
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
                val args = JSONObject()
                    .put("from_station", from)
                    .put("to_station", to)
                    .apply {
                        rawDate.trim().takeIf(String::isNotBlank)?.let { put("date", it) }
                    }
                result = withContext(Dispatchers.IO) {
                    WorkbenchRepository(baseUrl).invokeCapability("ticket_query", args)
                }
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                error = e.message?.takeIf(String::isNotBlank) ?: "余票票价查询失败"
            } finally {
                loading = false
            }
        }
    }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .testTag("tool-ticket-query-view"),
    ) {
        WorkbenchToolTopBar(
            title = "查余票票价",
            onBack = onBack,
            askAiEnabled = result != null && !loading && error == null && result?.status != "error",
            onAskAi = {
                val res = result ?: return@WorkbenchToolTopBar
                val from = res.arguments.getString("from_station")
                val to = res.arguments.getString("to_station")
                val ctx = UiContextPayload(
                    sourcePage = "ticket_query",
                    summary = "$from → $to 余票票价",
                    payload = res.snapshot(),
                )
                onAskWithContext("对比一下 ${res.date} $from 到 $to 这批车次的性价比和推荐车次", ctx)
            },
        )

        Column(
            modifier = Modifier
                .fillMaxWidth()
                .padding(horizontal = RailTheme.gutter, vertical = 4.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                RailTextField(
                    value = fromInput,
                    onValueChange = { fromInput = it },
                    placeholder = "出发站",
                    modifier = Modifier.weight(1f),
                    keyboardOptions = KeyboardOptions(imeAction = ImeAction.Next),
                    tag = "ticket-from-input",
                )
                RailTextField(
                    value = toInput,
                    onValueChange = { toInput = it },
                    placeholder = "到达站",
                    modifier = Modifier.weight(1f),
                    keyboardOptions = KeyboardOptions(imeAction = ImeAction.Search),
                    keyboardActions = KeyboardActions(onSearch = { query(fromInput, toInput) }),
                    tag = "ticket-to-input",
                )
            }
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                RailTextField(
                    value = dateInput,
                    onValueChange = { dateInput = it },
                    placeholder = "日期 YYYY-MM-DD（默认今天）",
                    leadingIcon = "calendar",
                    modifier = Modifier.weight(1f),
                    keyboardOptions = KeyboardOptions(imeAction = ImeAction.Search),
                    keyboardActions = KeyboardActions(onSearch = { query(fromInput, toInput) }),
                )
                RailButton(
                    label = if (loading) "查询中" else "查询",
                    onClick = { query(fromInput, toInput) },
                    style = RailButtonStyle.PRIMARY,
                    enabled = !loading && fromInput.isNotBlank() && toInput.isNotBlank(),
                    compact = true,
                    tag = "ticket-query-btn",
                )
            }
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .horizontalScroll(rememberScrollState()),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                QUICK_TICKET_PAIRS.forEach { (f, t) ->
                    RailChip(
                        label = "$f → $t",
                        selected = fromInput.trim() == f && toInput.trim() == t,
                        onClick = {
                            fromInput = f
                            toInput = t
                            query(f, t)
                        },
                    )
                }
            }
        }

        WorkbenchCapabilityResultBody(
            loading = loading,
            loadingText = "正在查询 ${fromInput.trim()} → ${toInput.trim()} 余票与票价…",
            error = error,
            result = result,
            onRetry = { query(fromInput, toInput) },
            onSettings = onSettings,
            onAction = onAction,
            emptyIcon = "ticket",
            emptyTitle = "余票与票价直查",
            emptyBody = "输入出发站与到达站，直接拉取 12306 实时余票、历时与各席别票价。",
            baseUrl = baseUrl,
            onTrainTap = onTrainTap,
        )
    }
}

@Composable
internal fun EmuRoutingToolView(
    onSettings: () -> Unit,
    onAction: (JSONObject, String, Boolean) -> Unit,
    baseUrl: String?,
    onBack: () -> Unit,
    onAskWithContext: (String, UiContextPayload) -> Unit,
    onTrainTap: (String) -> Unit,
) {
    val scope = rememberCoroutineScope()
    var queryInput by remember { mutableStateOf("") }
    var dateInput by remember { mutableStateOf("") }
    var loading by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }
    var result by remember { mutableStateOf<CapabilityInvokeResult?>(null) }
    var activeJob by remember { mutableStateOf<Job?>(null) }

    fun query(raw: String, rawDate: String = dateInput) {
        val q = raw.trim().uppercase(Locale.ROOT)
        if (q.isEmpty()) {
            error = "请输入车次或车组号，例如 G1 或 CR400BF-5001"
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
                val args = JSONObject().apply {
                    if (q.startsWith("CR") || q.contains("-")) {
                        put("emu_no", q)
                    } else {
                        put("train", q)
                    }
                    rawDate.trim().takeIf(String::isNotBlank)?.let { put("date", it) }
                }
                result = withContext(Dispatchers.IO) {
                    WorkbenchRepository(baseUrl).invokeCapability("emu_routing", args)
                }
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                error = e.message?.takeIf(String::isNotBlank) ?: "交路查询失败"
            } finally {
                loading = false
            }
        }
    }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .testTag("tool-emu-routing-view"),
    ) {
        WorkbenchToolTopBar(
            title = "查交路",
            onBack = onBack,
            askAiEnabled = result != null && !loading && error == null && result?.status != "error",
            onAskAi = {
                val res = result ?: return@WorkbenchToolTopBar
                val q = res.arguments.optString("train").ifBlank { res.arguments.optString("emu_no") }
                val ctx = UiContextPayload(
                    sourcePage = "emu_routing",
                    summary = "$q 动车组交路",
                    payload = res.snapshot(),
                )
                onAskWithContext("解读一下 $q ${res.date} 的动车组担当和交路套跑安排", ctx)
            },
        )

        Column(
            modifier = Modifier
                .fillMaxWidth()
                .padding(horizontal = RailTheme.gutter, vertical = 4.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                RailTextField(
                    value = queryInput,
                    onValueChange = { queryInput = it },
                    placeholder = "车次或车组号，如 G1 / CR400BF-5001",
                    leadingIcon = "repeat",
                    modifier = Modifier.weight(1.3f),
                    keyboardOptions = KeyboardOptions(imeAction = ImeAction.Search),
                    keyboardActions = KeyboardActions(onSearch = { query(queryInput) }),
                    tag = "emu-routing-input",
                )
                RailTextField(
                    value = dateInput,
                    onValueChange = { dateInput = it },
                    placeholder = "日期(可选)",
                    modifier = Modifier.weight(0.9f),
                    keyboardOptions = KeyboardOptions(imeAction = ImeAction.Search),
                    keyboardActions = KeyboardActions(onSearch = { query(queryInput) }),
                )
                RailButton(
                    label = if (loading) "查询中" else "查询",
                    onClick = { query(queryInput) },
                    style = RailButtonStyle.PRIMARY,
                    enabled = !loading && queryInput.isNotBlank(),
                    compact = true,
                    tag = "emu-routing-query-btn",
                )
            }
        }

        WorkbenchCapabilityResultBody(
            loading = loading,
            loadingText = "正在查询 ${queryInput.trim().uppercase(Locale.ROOT)} 动车组交路…",
            error = error,
            result = result,
            onRetry = { query(queryInput) },
            onSettings = onSettings,
            onAction = onAction,
            emptyIcon = "repeat",
            emptyTitle = "动车组交路直查",
            emptyBody = "输入车次（如 G1）或动车组编号（如 CR400BF-5001），查询担当车组与套跑交路。",
            baseUrl = baseUrl,
            onTrainTap = onTrainTap,
        )
    }
}

@Composable
internal fun PhotoSpotToolView(
    onSettings: () -> Unit,
    onAction: (JSONObject, String, Boolean) -> Unit,
    onTrainTap: (String) -> Unit,
    baseUrl: String?,
    onBack: () -> Unit,
    onAskWithContext: (String, UiContextPayload) -> Unit,
) {
    val scope = rememberCoroutineScope()
    var queryInput by remember { mutableStateOf("") }
    var loading by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }
    var result by remember { mutableStateOf<CapabilityInvokeResult?>(null) }
    var activeJob by remember { mutableStateOf<Job?>(null) }

    fun query(raw: String) {
        val q = raw.trim()
        if (q.isEmpty()) {
            error = "请输入城市、车站或线路名，例如 北京、上海南、京沪高铁"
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
                val args = JSONObject().put("location", q).put("limit", 12)
                result = withContext(Dispatchers.IO) {
                    WorkbenchRepository(baseUrl).invokeCapability("photo_spot_search", args)
                }
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                error = e.message?.takeIf(String::isNotBlank) ?: "机位查询失败"
            } finally {
                loading = false
            }
        }
    }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .testTag("tool-photo-spot-view"),
    ) {
        WorkbenchToolTopBar(
            title = "查拍车机位",
            onBack = onBack,
            askAiEnabled = result != null && !loading && error == null && result?.status != "error",
            onAskAi = {
                val res = result ?: return@WorkbenchToolTopBar
                val q = res.arguments.getString("location")
                val ctx = UiContextPayload(
                    sourcePage = "photo_spot_search",
                    summary = "$q 机位检索",
                    payload = res.snapshot(),
                )
                onAskWithContext("从 $q 的机位里帮我挑 3 个适合顺光拍车的机位并给交通建议", ctx)
            },
        )

        Column(
            modifier = Modifier
                .fillMaxWidth()
                .padding(horizontal = RailTheme.gutter, vertical = 4.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                RailTextField(
                    value = queryInput,
                    onValueChange = { queryInput = it },
                    placeholder = "城市 / 车站 / 线路，如 北京、京沪高铁",
                    leadingIcon = "camera",
                    modifier = Modifier.weight(1f),
                    keyboardOptions = KeyboardOptions(imeAction = ImeAction.Search),
                    keyboardActions = KeyboardActions(onSearch = { query(queryInput) }),
                    tag = "photo-spot-input",
                )
                RailButton(
                    label = if (loading) "查询中" else "查询",
                    onClick = { query(queryInput) },
                    style = RailButtonStyle.PRIMARY,
                    enabled = !loading && queryInput.isNotBlank(),
                    compact = true,
                    tag = "photo-spot-query-btn",
                )
            }
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .horizontalScroll(rememberScrollState()),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                QUICK_PHOTO_QUERIES.forEach { city ->
                    RailChip(
                        label = city,
                        selected = queryInput.trim() == city,
                        onClick = {
                            queryInput = city
                            query(city)
                        },
                    )
                }
            }
        }

        WorkbenchCapabilityResultBody(
            loading = loading,
            loadingText = "正在离线检索「${queryInput.trim()}」拍车机位…",
            error = error,
            result = result,
            onRetry = { query(queryInput) },
            onSettings = onSettings,
            onAction = onAction,
            emptyIcon = "camera",
            emptyTitle = "离线拍车机位库",
            emptyBody = "输入城市、车站或线路名，直接从离线机位库检索可拍机型、线路与参考机位图。",
            baseUrl = baseUrl,
            onTrainTap = onTrainTap,
        )
    }
}

private data class RailLoreItem(
    val term: String,
    val category: String,
    val meaning: String,
    val aliases: String,
    val example: String,
)

@Composable
internal fun RailLoreToolView(
    baseUrl: String?,
    onBack: () -> Unit,
    onAskWithContext: (String, UiContextPayload) -> Unit,
) {
    val scope = rememberCoroutineScope()
    var queryInput by remember { mutableStateOf("") }
    var selectedCategory by remember { mutableStateOf("") }
    var loading by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }
    var items by remember { mutableStateOf<List<RailLoreItem>>(emptyList()) }
    var summary by remember { mutableStateOf("") }
    var searched by remember { mutableStateOf("") }
    var activeJob by remember { mutableStateOf<Job?>(null) }

    fun query(raw: String, category: String = selectedCategory) {
        val q = raw.trim()
        if (q.isEmpty() && category.isEmpty()) {
            error = "请输入关键词或选择一个分类"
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
                val args = JSONObject()
                    .put("query", if (q.isNotEmpty()) q else "*")
                    .put("limit", 15)
                    .apply {
                        if (category.isNotEmpty()) put("category", category)
                    }
                val res = withContext(Dispatchers.IO) {
                    WorkbenchRepository(baseUrl).invokeCapability("rail_knowledge_lookup", args)
                }
                searched = q.ifBlank { category }
                summary = res.summary
                items = parseRailLoreItems(res.observation)
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                error = e.message?.takeIf(String::isNotBlank) ?: "热梗科普查询失败"
            } finally {
                loading = false
            }
        }
    }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .testTag("tool-rail-lore-view"),
    ) {
        WorkbenchToolTopBar(
            title = "查热梗与铁路科普",
            onBack = onBack,
            askAiEnabled = items.isNotEmpty() && !loading && error == null,
            onAskAi = {
                val q = searched
                val ctx = UiContextPayload(
                    sourcePage = "rail_knowledge_lookup",
                    summary = "铁路热梗科普：$q（${items.size} 条）",
                    payload = JSONObject().put("query", q).put("count", items.size).put("summary", summary),
                )
                onAskWithContext("展开讲讲「$q」相关的铁圈梗和背景故事", ctx)
            },
        )

        Column(
            modifier = Modifier
                .fillMaxWidth()
                .padding(horizontal = RailTheme.gutter, vertical = 4.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                RailTextField(
                    value = queryInput,
                    onValueChange = { queryInput = it },
                    placeholder = "外号/黑话/科普，如 猪、红神、运转",
                    leadingIcon = "book",
                    modifier = Modifier.weight(1f),
                    keyboardOptions = KeyboardOptions(imeAction = ImeAction.Search),
                    keyboardActions = KeyboardActions(onSearch = { query(queryInput) }),
                    tag = "rail-lore-input",
                )
                RailButton(
                    label = if (loading) "查询中" else "查询",
                    onClick = { query(queryInput) },
                    style = RailButtonStyle.PRIMARY,
                    enabled = !loading && (queryInput.isNotBlank() || selectedCategory.isNotEmpty()),
                    compact = true,
                    tag = "rail-lore-query-btn",
                )
            }
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .horizontalScroll(rememberScrollState()),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                LORE_CATEGORIES.forEach { (catKey, catLabel) ->
                    RailChip(
                        label = catLabel,
                        selected = selectedCategory == catKey,
                        onClick = {
                            selectedCategory = catKey
                            if (queryInput.isNotBlank() || catKey.isNotEmpty()) {
                                query(queryInput, catKey)
                            }
                        },
                    )
                }
            }
        }

        Column(
            modifier = Modifier
                .weight(1f)
                .fillMaxWidth()
                .verticalScroll(rememberScrollState())
                .padding(horizontal = RailTheme.gutter, vertical = 10.dp),
            verticalArrangement = Arrangement.spacedBy(RailTheme.space3),
        ) {
            when {
                loading -> WorkbenchLoadingCard("正在检索离线铁路热梗与科普库…")
                error != null -> RailCard(contentPadding = PaddingValues(RailTheme.space2)) {
                    RailEmptyState(icon = "warning", title = "查询失败", body = error.orEmpty(), tone = RailTone.DANGER)
                }
                items.isNotEmpty() -> {
                    items.forEach { item ->
                        RailCard(
                            modifier = Modifier.fillMaxWidth(),
                            contentPadding = PaddingValues(RailTheme.space4),
                        ) {
                            Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                                Row(
                                    modifier = Modifier.fillMaxWidth(),
                                    verticalAlignment = Alignment.CenterVertically,
                                    horizontalArrangement = Arrangement.SpaceBetween,
                                ) {
                                    BasicText(
                                        text = item.term,
                                        style = RailTheme.titleStyle(RailTheme.inkPrimary),
                                        modifier = Modifier.weight(1f),
                                    )
                                    if (item.category.isNotBlank()) {
                                        RailStatusPill(
                                            text = LORE_CATEGORY_LABELS[item.category] ?: item.category,
                                            tone = RailTone.POSITIVE,
                                        )
                                    }
                                }
                                if (item.aliases.isNotBlank()) {
                                    BasicText(
                                        text = "别名：${item.aliases}",
                                        style = RailTheme.captionStyle(RailTheme.inkSecondary),
                                    )
                                }
                                BasicText(
                                    text = item.meaning,
                                    style = RailTheme.cardBodyStyle(RailTheme.inkPrimary),
                                )
                                if (item.example.isNotBlank()) {
                                    BasicText(
                                        text = "例：${item.example}",
                                        style = RailTheme.captionStyle(RailTheme.inkSecondary),
                                    )
                                }
                            }
                        }
                    }
                }
                summary.isNotBlank() -> RailCard(contentPadding = PaddingValues(RailTheme.space4)) {
                    BasicText(text = summary, style = RailTheme.cardBodyStyle(RailTheme.inkSecondary))
                }
                else -> RailCard(contentPadding = PaddingValues(RailTheme.space2)) {
                    RailEmptyState(
                        icon = "book",
                        title = "铁圈热梗与铁路科普",
                        body = "输入车型外号、运转黑话或点击分类标签，零延迟检索离线知识库。",
                        tone = RailTone.POSITIVE,
                    )
                }
            }
        }
    }
}

private fun parseRailLoreItems(observation: JSONObject?): List<RailLoreItem> {
    if (observation == null) return emptyList()
    val results = observation.optJSONArray("results") ?: return emptyList()
    val out = mutableListOf<RailLoreItem>()
    for (i in 0 until results.length()) {
        val data = results.optJSONObject(i)?.optJSONObject("data") ?: continue
        val items = data.optJSONArray("items") ?: continue
        for (j in 0 until items.length()) {
            val obj = items.optJSONObject(j) ?: continue
            val term = obj.optString("term").trim()
            if (term.isEmpty()) continue
            val aliasesRaw = obj.opt("aliases")
            val aliasesStr = when (aliasesRaw) {
                is JSONArray -> buildList {
                    for (k in 0 until aliasesRaw.length()) {
                        aliasesRaw.optString(k).takeIf(String::isNotBlank)?.let(::add)
                    }
                }.joinToString(" / ")
                is String -> aliasesRaw.trim()
                else -> ""
            }
            val meaning = obj.optString("summary").ifBlank { obj.optString("meaning", "") }
            val example = obj.optString("usage_hint").ifBlank { obj.optString("example", "") }
            out.add(
                RailLoreItem(
                    term = term,
                    category = obj.optString("category", ""),
                    meaning = meaning,
                    aliases = aliasesStr,
                    example = example,
                ),
            )
        }
    }
    return out
}

@Composable
internal fun DataExportToolView(
    baseUrl: String?,
    onBack: () -> Unit,
    onAskWithContext: (String, UiContextPayload) -> Unit,
) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()

    var datasets by remember { mutableStateOf<List<ExportDatasetInfo>>(emptyList()) }
    var loadingDatasets by remember { mutableStateOf(false) }
    var selectedDatasetId by remember { mutableStateOf("emu_archive") }
    var keyword by remember { mutableStateOf("") }
    val filterValues = remember { mutableStateMapOf<String, String>() }
    var selectedFormat by remember { mutableStateOf("csv") }
    var selectedLimit by remember { mutableIntStateOf(500) }

    var previewLoading by remember { mutableStateOf(false) }
    var exportLoading by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }
    var preview by remember { mutableStateOf<ExportPreviewResult?>(null) }
    var exportSuccessMsg by remember { mutableStateOf<String?>(null) }
    var activeJob by remember { mutableStateOf<Job?>(null) }

    LaunchedEffect(baseUrl) {
        if (baseUrl == null) return@LaunchedEffect
        loadingDatasets = true
        error = null
        try {
            val loaded = withContext(Dispatchers.IO) {
                WorkbenchRepository(baseUrl).listExportDatasets()
            }
            datasets = loaded
            if (loaded.isNotEmpty() && loaded.none { it.id == selectedDatasetId }) {
                selectedDatasetId = loaded.first().id
            }
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            error = e.message?.takeIf(String::isNotBlank) ?: "无法加载离线数据集列表"
        } finally {
            loadingDatasets = false
        }
    }

    val currentDataset = datasets.firstOrNull { it.id == selectedDatasetId }

    fun activeFiltersSnapshot(): Map<String, String> =
        currentDataset?.filterFields
            ?.mapNotNull { field ->
                val v = filterValues[field.key]?.trim().orEmpty()
                if (v.isNotEmpty()) field.key to v else null
            }
            ?.toMap()
            ?: emptyMap()

    var previewQuery by remember { mutableStateOf<String?>(null) }
    fun exportQuery() = JSONObject()
        .put("dataset", selectedDatasetId).put("keyword", keyword.trim())
        .put("filters", JSONObject(activeFiltersSnapshot()))
        .put("format", selectedFormat).put("limit", selectedLimit)

    fun runPreview() {
        if (baseUrl == null) {
            error = "设备内服务尚未就绪，请稍后重试"
            return
        }
        activeJob?.cancel()
        activeJob = scope.launch {
            previewLoading = true
            error = null
            exportSuccessMsg = null
            try {
                val request = exportQuery()
                val filters = activeFiltersSnapshot()
                val response = withContext(Dispatchers.IO) {
                    WorkbenchRepository(baseUrl).previewExport(
                        request.getString("dataset"), request.getString("keyword"), filters,
                        request.getString("format"), request.getInt("limit"),
                    )
                }
                if (request.toString() == exportQuery().toString()) {
                    preview = response
                    previewQuery = request.toString()
                }
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                error = e.message?.takeIf(String::isNotBlank) ?: "筛选预览失败"
            } finally {
                previewLoading = false
            }
        }
    }

    fun runExportAndShare() {
        if (baseUrl == null) {
            error = "设备内服务尚未就绪，请稍后重试"
            return
        }
        activeJob?.cancel()
        activeJob = scope.launch {
            exportLoading = true
            error = null
            exportSuccessMsg = null
            try {
                val downloaded = withContext(Dispatchers.IO) {
                    WorkbenchRepository(baseUrl).downloadExport(
                        dataset = selectedDatasetId,
                        keyword = keyword,
                        filters = activeFiltersSnapshot(),
                        format = selectedFormat,
                        limit = selectedLimit,
                    )
                }
                val savedFile = withContext(Dispatchers.IO) {
                    val exportDir = File(context.cacheDir, "exports").apply { mkdirs() }
                    val safeName = downloaded.filename.replace(Regex("[^A-Za-z0-9._-]"), "_")
                    File(exportDir, safeName).apply { writeBytes(downloaded.bytes) }
                }
                shareExportedFile(context, savedFile, downloaded.mimeType)
                exportSuccessMsg = "已导出 ${downloaded.filename}（${downloaded.exportedRows} / 共命中 ${downloaded.totalMatched} 条）"
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                error = e.message?.takeIf(String::isNotBlank) ?: "导出文件失败"
            } finally {
                exportLoading = false
            }
        }
    }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .testTag("tool-data-export-view"),
    ) {
        WorkbenchToolTopBar(
            title = "本地数据筛选导出",
            onBack = onBack,
            askAiEnabled = currentDataset != null,
            onAskAi = {
                val ds = currentDataset ?: return@WorkbenchToolTopBar
                val filtersJson = JSONObject()
                activeFiltersSnapshot().forEach { (k, v) -> filtersJson.put(k, v) }
                val payload = JSONObject()
                    .put("dataset", ds.id)
                    .put("dataset_label", ds.label)
                    .put("keyword", keyword.trim())
                    .put("filters", filtersJson)
                    .put("format", selectedFormat)
                    .apply {
                        preview?.takeIf { previewQuery == exportQuery().toString() }?.let {
                            put("sample", JSONArray(it.previewRows.take(3).map { row ->
                                JSONObject(row.entries.take(6).associate { (key, value) -> key to value.take(80) })
                            }))
                            put("total_matched", it.totalMatched)
                            put("exported_rows", it.exportedRows)
                        }
                    }
                val ctx = UiContextPayload(
                    sourcePage = "data_export",
                    summary = "数据导出：${ds.label}",
                    payload = payload,
                )
                onAskWithContext("帮我分析一下当前筛选条件下的「${ds.label}」数据分布和亮点", ctx)
            },
        )

        Column(
            modifier = Modifier
                .weight(1f)
                .fillMaxWidth()
                .verticalScroll(rememberScrollState())
                .padding(horizontal = RailTheme.gutter, vertical = 8.dp),
            verticalArrangement = Arrangement.spacedBy(RailTheme.space3),
        ) {
            // 1. Dataset selector
            BasicText(
                text = "1. 选择离线数据表（dict.db）",
                style = RailTheme.labelStyle(RailTheme.inkSecondary).copy(fontWeight = FontWeight.Medium),
            )
            if (loadingDatasets && datasets.isEmpty()) {
                WorkbenchLoadingCard("正在读取本地数据库表结构…")
            } else {
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .horizontalScroll(rememberScrollState()),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    datasets.forEach { ds ->
                        RailChip(
                            label = "${ds.label} (${ds.rowCount})",
                            selected = ds.id == selectedDatasetId,
                            onClick = {
                                if (selectedDatasetId != ds.id) {
                                    selectedDatasetId = ds.id
                                    filterValues.clear()
                                    preview = null
                                    exportSuccessMsg = null
                                    error = null
                                }
                            },
                        )
                    }
                }
                currentDataset?.let { ds ->
                    BasicText(
                        text = ds.description,
                        style = RailTheme.captionStyle(RailTheme.inkSecondary),
                    )
                }
            }

            // 2. Filter conditions
            RailCard(
                modifier = Modifier.fillMaxWidth(),
                contentPadding = PaddingValues(RailTheme.space4),
            ) {
                Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                    BasicText(
                        text = "2. 多维筛选条件（多值用逗号分隔表示 OR）",
                        style = RailTheme.labelStyle(RailTheme.inkPrimary).copy(fontWeight = FontWeight.Medium),
                    )
                    RailTextField(
                        value = keyword,
                        onValueChange = { keyword = it },
                        placeholder = "全局关键词（跨主要字段模糊匹配）",
                        leadingIcon = "search",
                        modifier = Modifier.fillMaxWidth(),
                        keyboardOptions = KeyboardOptions(imeAction = ImeAction.Search),
                        keyboardActions = KeyboardActions(onSearch = { runPreview() }),
                        tag = "data-export-keyword-input",
                    )
                    currentDataset?.filterFields?.chunked(2)?.forEach { pair ->
                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            horizontalArrangement = Arrangement.spacedBy(8.dp),
                        ) {
                            pair.forEach { field ->
                                Column(
                                    modifier = Modifier.weight(1f),
                                    verticalArrangement = Arrangement.spacedBy(4.dp),
                                ) {
                                    BasicText(
                                        text = field.label,
                                        style = RailTheme.captionStyle(RailTheme.inkSecondary),
                                        maxLines = 1,
                                        overflow = TextOverflow.Ellipsis,
                                    )
                                    RailTextField(
                                        value = filterValues[field.key].orEmpty(),
                                        onValueChange = { filterValues[field.key] = it },
                                        placeholder = field.hint.ifBlank { field.label },
                                        modifier = Modifier.fillMaxWidth(),
                                        keyboardOptions = KeyboardOptions(imeAction = ImeAction.Search),
                                        keyboardActions = KeyboardActions(onSearch = { runPreview() }),
                                    )
                                }
                            }
                            if (pair.size == 1) {
                                androidx.compose.foundation.layout.Spacer(Modifier.weight(1f))
                            }
                        }
                    }
                }
            }

            // 3. Format & Limit
            RailCard(
                modifier = Modifier.fillMaxWidth(),
                contentPadding = PaddingValues(RailTheme.space4),
            ) {
                Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                    BasicText(
                        text = "3. 导出格式与行数上限",
                        style = RailTheme.labelStyle(RailTheme.inkPrimary).copy(fontWeight = FontWeight.Medium),
                    )
                    Row(
                        modifier = Modifier
                            .fillMaxWidth()
                            .horizontalScroll(rememberScrollState()),
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        EXPORT_FORMATS.forEach { (fmt, label) ->
                            RailChip(
                                label = label,
                                selected = selectedFormat == fmt,
                                onClick = { selectedFormat = fmt },
                            )
                        }
                    }
                    Row(
                        modifier = Modifier
                            .fillMaxWidth()
                            .horizontalScroll(rememberScrollState()),
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        EXPORT_LIMITS.forEach { lim ->
                            RailChip(
                                label = "最多 $lim 行",
                                selected = selectedLimit == lim,
                                onClick = { selectedLimit = lim },
                            )
                        }
                    }
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.spacedBy(10.dp),
                    ) {
                        RailButton(
                            label = if (previewLoading) "筛选中…" else "筛选预览",
                            onClick = { runPreview() },
                            style = RailButtonStyle.TONAL,
                            icon = "filter",
                            enabled = !previewLoading && !exportLoading && currentDataset != null,
                            modifier = Modifier.weight(1f),
                            tag = "data-export-preview-btn",
                        )
                        RailButton(
                            label = if (exportLoading) "导出中…" else "导出并分享",
                            onClick = { runExportAndShare() },
                            style = RailButtonStyle.PRIMARY,
                            icon = "share",
                            enabled = !previewLoading && !exportLoading && currentDataset != null,
                            modifier = Modifier.weight(1f),
                            tag = "data-export-download-btn",
                        )
                    }
                }
            }

            // Status / error banners
            if (exportSuccessMsg != null) {
                RailCard(
                    modifier = Modifier.fillMaxWidth(),
                    color = RailTheme.positiveContainer,
                    elevation = 0,
                    contentPadding = PaddingValues(RailTheme.space3),
                ) {
                    BasicText(
                        text = exportSuccessMsg.orEmpty(),
                        style = RailTheme.cardBodyStyle(RailTheme.positive),
                    )
                }
            }

            if (error != null) {
                RailCard(contentPadding = PaddingValues(RailTheme.space2)) {
                    RailEmptyState(
                        icon = "warning",
                        title = "操作失败",
                        body = error.orEmpty(),
                        tone = RailTone.DANGER,
                    )
                }
            }

            // Preview Table
            if (previewLoading) {
                WorkbenchLoadingCard("正在从本地 dict.db 筛选数据…")
            } else if (preview != null) {
                val p = preview!!
                val sizeKb = String.format(Locale.ROOT, "%.1f KB", p.byteSize / 1024.0)
                RailCard(
                    modifier = Modifier.fillMaxWidth(),
                    contentPadding = PaddingValues(RailTheme.space4),
                ) {
                    Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.SpaceBetween,
                        ) {
                            BasicText(
                                text = "命中 ${p.totalMatched} 条 · 将导出 ${p.exportedRows} 条",
                                style = RailTheme.titleStyle(RailTheme.inkPrimary),
                                modifier = Modifier.weight(1f),
                            )
                            RailStatusPill(
                                text = "${p.format.uppercase(Locale.ROOT)} · $sizeKb",
                                tone = RailTone.INFO,
                            )
                        }
                        if (p.truncated) {
                            BasicText(
                                text = "提示：结果超出当前上限（$selectedLimit 行），可调高上限或细化筛选条件。",
                                style = RailTheme.captionStyle(RailTheme.warning),
                            )
                        }
                        if (p.previewRows.isEmpty()) {
                            BasicText(
                                text = "当前筛选条件下没有匹配记录，请放宽条件重试。",
                                style = RailTheme.cardBodyStyle(RailTheme.inkSecondary),
                            )
                        } else {
                            BasicText(
                                text = "前 ${p.previewRows.size} 行预览（可横向滑动）：",
                                style = RailTheme.captionStyle(RailTheme.inkSecondary),
                            )
                            Column(
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .horizontalScroll(rememberScrollState()),
                                verticalArrangement = Arrangement.spacedBy(4.dp),
                            ) {
                                // Header row
                                Row(
                                    modifier = Modifier
                                        .background(RailTheme.canvas, RoundedCornerShape(6.dp))
                                        .padding(horizontal = 8.dp, vertical = 6.dp),
                                    horizontalArrangement = Arrangement.spacedBy(12.dp),
                                ) {
                                    p.columns.forEach { col ->
                                        BasicText(
                                            text = col,
                                            maxLines = 1,
                                            overflow = TextOverflow.Ellipsis,
                                            style = RailTheme.captionStyle(RailTheme.inkPrimary).copy(fontWeight = FontWeight.SemiBold),
                                            modifier = Modifier.widthIn(min = 76.dp, max = 140.dp),
                                        )
                                    }
                                }
                                // Data rows
                                p.previewRows.forEach { row ->
                                    Row(
                                        modifier = Modifier.padding(horizontal = 8.dp, vertical = 4.dp),
                                        horizontalArrangement = Arrangement.spacedBy(12.dp),
                                    ) {
                                        p.columns.forEach { col ->
                                            BasicText(
                                                text = row[col].orEmpty().ifBlank { "—" },
                                                maxLines = 2,
                                                overflow = TextOverflow.Ellipsis,
                                                style = RailTheme.captionStyle(RailTheme.inkSecondary),
                                                modifier = Modifier.widthIn(min = 76.dp, max = 140.dp),
                                            )
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}

private fun shareExportedFile(context: Context, file: File, mimeType: String) {
    val uri = FileProvider.getUriForFile(context, "${context.packageName}.updates", file)
    val sendIntent = Intent(Intent.ACTION_SEND).apply {
        type = mimeType
        putExtra(Intent.EXTRA_STREAM, uri)
        putExtra(Intent.EXTRA_SUBJECT, file.name)
        clipData = ClipData.newRawUri(file.name, uri)
        addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
    }
    val chooser = Intent.createChooser(sendIntent, "导出并分享 ${file.name}").apply {
        addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
    }
    context.startActivity(chooser)
}

@Composable
private fun ColumnScope.WorkbenchCapabilityResultBody(
    loading: Boolean,
    loadingText: String,
    error: String?,
    result: CapabilityInvokeResult?,
    onRetry: () -> Unit,
    onSettings: () -> Unit,
    onAction: (JSONObject, String, Boolean) -> Unit,
    emptyIcon: String,
    emptyTitle: String,
    emptyBody: String,
    baseUrl: String?,
    onTrainTap: (String) -> Unit,
) {
    val dummyState = remember { ChatUiState() }
    Column(
        modifier = Modifier
            .weight(1f)
            .fillMaxWidth()
            .verticalScroll(rememberScrollState())
            .padding(horizontal = RailTheme.gutter, vertical = 10.dp),
        verticalArrangement = Arrangement.spacedBy(RailTheme.space3),
    ) {
        when {
            loading -> WorkbenchLoadingCard(loadingText)
            error != null -> RailCard(contentPadding = PaddingValues(RailTheme.space2)) {
                RailEmptyState(icon = "warning", title = "查询失败", body = error, tone = RailTone.DANGER)
                RailButton(label = "重试", onClick = onRetry)
            }
            result != null -> {
                val fares = result.cards.filterIsInstance<TicketFareDisplay>()
                if (fares.isNotEmpty() && fares.size == result.cards.size) {
                    FareResultList(fares, onTrainTap = onTrainTap)
                } else if (result.cards.isNotEmpty()) {
                    result.cards.forEach { card ->
                        DisplayResultCard(
                            result = card,
                            request = dummyState,
                            onAction = onAction,
                            onRetry = onRetry,
                            onSettings = onSettings,
                            onFollowup = { prompt ->
                                val train = prompt.substringAfter("查 ").substringBefore(" ")
                                onAction(JSONObject().put("kind", "train_schedule").put("train", train), prompt, false)
                            },
                            onTrainTap = onTrainTap,
                            memoryBaseUrl = baseUrl,
                        )
                    }
                } else {
                    RailCard(contentPadding = PaddingValues(RailTheme.space4)) {
                        BasicText(
                            text = result.summary.ifBlank { "未查询到匹配结果" },
                            style = RailTheme.cardBodyStyle(RailTheme.inkPrimary),
                        )
                    }
                }
            }
            else -> RailCard(contentPadding = PaddingValues(RailTheme.space2)) {
                RailEmptyState(icon = emptyIcon, title = emptyTitle, body = emptyBody, tone = RailTone.ACCENT)
            }
        }
    }
}

@Composable
internal fun DelayHistoryToolView(
    baseUrl: String?,
    onBack: () -> Unit,
    onAskWithContext: (String, UiContextPayload) -> Unit,
) {
    val scope = rememberCoroutineScope()
    var mode by remember { mutableStateOf("train") }
    var input by remember { mutableStateOf("") }
    var loading by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }
    var result by remember { mutableStateOf<CapabilityInvokeResult?>(null) }

    Column(Modifier.fillMaxSize().testTag("tool-delay-history-view")) {
        WorkbenchToolTopBar(
            title = "历史正晚点",
            onBack = onBack,
            askAiEnabled = result?.status == "ok" && !loading,
            onAskAi = {
                val res = result ?: return@WorkbenchToolTopBar
                onAskWithContext(
                    "结合这份历史正晚点记录，分析样本覆盖范围和晚点情况",
                    UiContextPayload("delay_history", "历史正晚点", res.snapshot()),
                )
            },
        )
        Column(
            Modifier.fillMaxWidth().verticalScroll(rememberScrollState()).padding(RailTheme.gutter),
            verticalArrangement = Arrangement.spacedBy(RailTheme.space3),
        ) {
            Row(Modifier.horizontalScroll(rememberScrollState()), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                for ((key, label) in listOf("train" to "车次", "station" to "车站", "top" to "晚点榜")) {
                    RailChip(label = label, selected = mode == key, onClick = {
                        if (!loading && key != mode) {
                            mode = key
                            input = ""
                            result = null
                            error = null
                        }
                    })
                }
            }
            if (mode != "top") {
                RailTextField(
                    value = input, onValueChange = { input = it },
                    placeholder = if (mode == "train") "车次，如 G1" else "站名或电报码，如 北京南",
                    modifier = Modifier.fillMaxWidth(), tag = "delay-history-input",
                )
            }
            RailButton(
                label = if (loading) "查询中" else "查询",
                enabled = !loading && (mode == "top" || input.isNotBlank()),
                tag = "delay-history-query",
                onClick = {
                    val args = JSONObject().put(mode, if (mode == "top") 10 else input.trim())
                    scope.launch {
                        loading = true
                        result = null
                        error = null
                        try {
                            if (baseUrl == null) error = "设备内服务尚未就绪，请稍后重试"
                            else result = withContext(Dispatchers.IO) {
                                WorkbenchRepository(baseUrl).invokeCapability("train_delay_history", args)
                            }
                        } catch (e: CancellationException) {
                            throw e
                        } catch (_: Exception) {
                            error = "历史正晚点查询失败，请稍后重试"
                        } finally {
                            loading = false
                        }
                    }
                },
            )
            (error ?: result?.summary)?.let { text ->
                RailCard(Modifier.fillMaxWidth()) {
                    BasicText(text.ifBlank { "暂无归档样本" }, style = RailTheme.cardBodyStyle(RailTheme.inkPrimary))
                }
            }
        }
    }
}
