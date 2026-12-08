package org.openrailfanai.app

import android.os.Build
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.relocation.bringIntoViewRequester
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicText
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.*
import org.json.JSONObject
import java.io.File

@Composable
internal fun UpdateSettingsSection(settingsClient: SettingsClient, onOpenUrl: (String) -> Unit) {
    val context = LocalContext.current
    val currentVersion = remember { SoftwareInstaller.installedVersion(context) }
    val abi = remember { Build.SUPPORTED_ABIS.firstOrNull().orEmpty() }
    val tasks = remember { UpdateTasks.get(context) }
    val base = settingsClient.updateBaseUrl
    val softwareAnchor = remember { androidx.compose.foundation.relocation.BringIntoViewRequester() }
    val dictionaryAnchor = remember { androidx.compose.foundation.relocation.BringIntoViewRequester() }
    val density = androidx.compose.ui.platform.LocalDensity.current.density
    LaunchedEffect(tasks.focusRequest) {
        if (tasks.focusRequest > 0) {
            val anchor = if (tasks.focusKind == "dictionary") dictionaryAnchor else softwareAnchor
            anchor.bringIntoView(androidx.compose.ui.geometry.Rect(0f, 0f, 1f, 64f * density))
        }
    }
    var showNotes by remember { mutableStateOf(false) }
    var elapsed by remember { mutableStateOf(0L) }
    LaunchedEffect(tasks.softwareBusy, tasks.dictionaryBusy) {
        while (tasks.softwareBusy || tasks.dictionaryBusy) { elapsed = android.os.SystemClock.elapsedRealtime(); delay(1000) }
    }
    LaunchedEffect(base) { if (!tasks.dictionaryBusy) tasks.refreshLocal(base) }
    var notificationsEnabled by remember { mutableStateOf(androidx.core.app.NotificationManagerCompat.from(context).areNotificationsEnabled()) }
    val permission = androidx.activity.compose.rememberLauncherForActivityResult(
        androidx.activity.result.contract.ActivityResultContracts.RequestPermission()) {
        notificationsEnabled = androidx.core.app.NotificationManagerCompat.from(context).areNotificationsEnabled()
    }
    fun notifications() {
        val preferences = context.getSharedPreferences("update_tasks", android.content.Context.MODE_PRIVATE)
        if (Build.VERSION.SDK_INT >= 33 && !preferences.getBoolean("notifications_requested", false) &&
            androidx.core.content.ContextCompat.checkSelfPermission(context, android.Manifest.permission.POST_NOTIFICATIONS) != android.content.pm.PackageManager.PERMISSION_GRANTED) {
            preferences.edit().putBoolean("notifications_requested", true).apply()
            permission.launch(android.Manifest.permission.POST_NOTIFICATIONS)
        }
    }

    with(tasks) {
        Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
            RailSectionHeader("更新与数据")

            // ---- 软件更新 ----
            RailCard(Modifier.bringIntoViewRequester(softwareAnchor), contentPadding = PaddingValues(16.dp)) {
                Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
                    RailCardHeader(
                        title = "软件更新",
                        icon = "refresh",
                        tone = RailTone.POSITIVE,
                        subtitle = "当前安装版本 $currentVersion",
                    )
                    BasicText(
                        softwareMessage.ifBlank { "检查本项目正式版，下载后由系统完成安装。" },
                        style = RailTheme.cardBodyStyle(RailTheme.inkSecondary),
                    )
                    RailButton(
                        label = if (softwareBusy) "正在处理…" else "检查软件更新",
                        onClick = { tasks.checkSoftware(base, currentVersion, abi) },
                        modifier = Modifier.fillMaxWidth(),
                        style = RailButtonStyle.TONAL,
                        icon = if (softwareBusy) "loader" else "refresh",
                        enabled = !softwareBusy,
                    )
                    val response = software
                    if (response != null) {
                        val url = response.optString("release_url")
                        if (url.startsWith("https://github.com/Xiao-John/OpenRailFanAI/releases/")) {
                            RailButton(
                                label = "查看发布页面",
                                onClick = { onOpenUrl(url) },
                                modifier = Modifier.fillMaxWidth(),
                                style = RailButtonStyle.GHOST,
                                icon = "external-link",
                                compact = true,
                            )
                        }
                        val notes = response.optString("notes")
                        if (notes.isNotBlank()) {
                            RailButton(
                                label = if (showNotes) "收起更新说明" else "查看更新说明",
                                onClick = { showNotes = !showNotes },
                                modifier = Modifier.fillMaxWidth(),
                                style = RailButtonStyle.GHOST,
                                icon = if (showNotes) "chevron-up" else "chevron-down",
                                compact = true,
                            )
                            if (showNotes) {
                                Box(
                                    Modifier.fillMaxWidth()
                                        .clip(RoundedCornerShape(RailTheme.controlRadius))
                                        .background(RailTheme.surfaceVariant)
                                        .padding(12.dp),
                                ) {
                                    MarkdownAnswer(notes)
                                }
                            }
                        }
                        if (response.optBoolean("update_available") && response.optBoolean("download_supported")) {
                            val latest = response.optString("latest_version")
                            RailButton(
                                label = "下载 $latest",
                                onClick = {
                                    notifications()
                                    tasks.startDownload(base, currentVersion, abi, latest,
                                        response.optJSONObject("asset")?.optString("sha256").orEmpty().removePrefix("sha256:"))
                                },
                                modifier = Modifier.fillMaxWidth(),
                                style = RailButtonStyle.PRIMARY,
                                icon = "down",
                                enabled = !softwareBusy,
                            )
                        }
                    }
                    if (softwareBusy) {
                        UpdateProgressPanel(softwareProgress, ((elapsed - softwareStartedAt).coerceAtLeast(0) / 1000), software = true)
                        BasicText(
                            if (notificationsEnabled) "更新会在后台继续，可离开此页；通知栏可查看进度。"
                            else "更新会在后台继续；系统通知未开启，可返回此页查看进度。",
                            style = RailTheme.captionStyle(),
                        )
                        RailButton("取消", { tasks.cancel("software") }, Modifier.fillMaxWidth(), style = RailButtonStyle.GHOST, compact = true)
                    }
                    if (apkPath.isNotBlank() && File(apkPath).isFile()) {
                        RailButton(
                            label = "安装 $apkVersion",
                            onClick = {
                                tasks.reportSoftwareMessage(runCatching { SoftwareInstaller.launch(context, File(apkPath), apkVersion) }
                                    .getOrElse { "无法打开安装器：${it.message ?: "请稍后重试"}" })
                            },
                            modifier = Modifier.fillMaxWidth(),
                            style = RailButtonStyle.PRIMARY,
                            icon = "check",
                            enabled = !softwareBusy,
                        )
                    }
                }
            }

            // ---- 词典更新 ----
            RailCard(Modifier.bringIntoViewRequester(dictionaryAnchor), contentPadding = PaddingValues(16.dp)) {
                Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
                    RailCardHeader(
                        title = "词典更新",
                        icon = "book",
                        tone = RailTone.INFO,
                        subtitle = "独立在线更新时刻词典与全量离线数据包，无需重装软件。",
                    )
                    val value = local
                    Column(
                        Modifier.fillMaxWidth()
                            .clip(RoundedCornerShape(RailTheme.controlRadius))
                            .background(RailTheme.surfaceVariant)
                            .padding(12.dp),
                        verticalArrangement = Arrangement.spacedBy(4.dp),
                    ) {
                        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                            RailIcon("clock", Modifier.size(15.dp), RailTheme.info)
                            BasicText("时刻词典", style = RailTheme.labelStyle(RailTheme.inkPrimary).copy(fontWeight = FontWeight.SemiBold))
                        }
                        BasicText(
                            if (value?.optBoolean("available") == true)
                                "时刻数据版本：${value.optString("version").takeUnless { it.isBlank() || it == "null" } ?: "未提供"}"
                            else "暂未读取到本地时刻版本，请刷新确认。",
                            style = RailTheme.tabularStyle(RailTheme.inkSecondary, sizeSp = 13f, weight = FontWeight.Normal),
                        )
                        value?.optString("pulled_at")?.takeUnless { it.isBlank() || it == "null" }?.let {
                            BasicText("时刻数据更新时间：$it", style = RailTheme.tabularStyle(RailTheme.inkSecondary, sizeSp = 13f, weight = FontWeight.Normal))
                        }
                    }
                    PhotoDictionarySummary(value)
                    if (dictionaryMessage.isNotBlank()) {
                        BasicText(dictionaryMessage, style = RailTheme.cardBodyStyle(RailTheme.inkSecondary))
                    }
                    if (dictionaryBusy) {
                        UpdateProgressPanel(dictionaryProgress, ((elapsed - dictionaryStartedAt).coerceAtLeast(0) / 1000))
                        BasicText(
                            if (notificationsEnabled) "更新会在后台继续，可离开此页；通知栏可查看进度。"
                            else "更新会在后台继续；系统通知未开启，可返回此页查看进度。",
                            style = RailTheme.captionStyle(),
                        )
                    }
                    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                        RailButton(
                            label = "刷新本地版本",
                            onClick = { tasks.refreshLocal(base) },
                            modifier = Modifier.weight(1f),
                            style = RailButtonStyle.TONAL,
                            icon = "refresh",
                            compact = true,
                            enabled = !dictionaryBusy,
                        )
                        RailButton(
                            label = if (dictionaryBusy) "正在处理…" else "检查时刻词典更新",
                            onClick = { tasks.checkDictionary(base) },
                            modifier = Modifier.weight(1f),
                            style = RailButtonStyle.TONAL,
                            icon = if (dictionaryBusy) "loader" else "search",
                            compact = true,
                            enabled = !dictionaryBusy,
                        )
                    }
                    val latest = dictionary?.optString("latest_version").orEmpty()
                    if (dictionary?.optBoolean("update_available") == true && latest.isNotBlank()) {
                        RailButton(
                            label = "更新时刻词典",
                            onClick = {
                                notifications()
                                tasks.startDictionary(base, latest)
                            },
                            modifier = Modifier.fillMaxWidth(),
                            style = RailButtonStyle.PRIMARY,
                            icon = "down",
                            enabled = !dictionaryBusy,
                        )
                    }
                    if (dictionaryBusy) {
                        RailButton("取消", { tasks.cancel("dictionary") }, Modifier.fillMaxWidth(), style = RailButtonStyle.GHOST, compact = true)
                    }
                }
            }

            // ---- 全量离线数据包（独立于软件版本）----
            DataPackUpdateCard(baseUrl = base, onOpenUrl = onOpenUrl)
        }
    }
}

@Composable
private fun DataPackUpdateCard(baseUrl: String, onOpenUrl: (String) -> Unit) {
    val scope = rememberCoroutineScope()
    var localInfo by remember { mutableStateOf<JSONObject?>(null) }
    var checkInfo by remember { mutableStateOf<JSONObject?>(null) }
    var busy by remember { mutableStateOf(false) }
    var message by remember { mutableStateOf("") }

    fun fetchJson(path: String, method: String = "GET", body: String? = null, readTimeoutMs: Int = 20_000): JSONObject {
        val conn = (java.net.URL("$baseUrl$path").openConnection() as java.net.HttpURLConnection).apply {
            requestMethod = method
            connectTimeout = 8_000
            readTimeout = readTimeoutMs
            setRequestProperty("Accept", "application/json")
            if (body != null) {
                setRequestProperty("Content-Type", "application/json; charset=utf-8")
                doOutput = true
            }
        }
        try {
            if (body != null) {
                conn.outputStream.use { it.write(body.toByteArray(Charsets.UTF_8)) }
            }
            val code = conn.responseCode
            val stream = if (code in 200..299) conn.inputStream else conn.errorStream
            val text = stream?.bufferedReader(Charsets.UTF_8)?.use { it.readText() }.orEmpty()
            val json = runCatching { JSONObject(text) }.getOrElse { JSONObject() }
            if (code !in 200..299) {
                val detail = json.optJSONObject("detail")?.optString("message")
                    ?: json.optString("detail").takeIf(String::isNotBlank)
                    ?: "请求失败（HTTP $code）"
                throw IllegalStateException(detail)
            }
            return json
        } finally {
            conn.disconnect()
        }
    }

    LaunchedEffect(baseUrl) {
        if (baseUrl.isBlank()) return@LaunchedEffect
        runCatching { withContext(Dispatchers.IO) { fetchJson("/api/updates/dictionary/pack/local") } }
            .onSuccess { localInfo = it.optJSONObject("current") }
    }

    RailCard(contentPadding = PaddingValues(16.dp), tag = "data-pack-update-card") {
        Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
            val ver = localInfo?.optString("version")?.takeUnless { it.isBlank() || it == "null" } ?: "内置快照"
            RailCardHeader(
                title = "全量离线数据包",
                icon = "database",
                tone = RailTone.ACCENT,
                subtitle = "当前版本 $ver · 与软件版本独立发布",
            )
            val counts = localInfo?.optJSONObject("counts")
            if (counts != null) {
                Column(
                    Modifier.fillMaxWidth()
                        .clip(RoundedCornerShape(RailTheme.controlRadius))
                        .background(RailTheme.surfaceVariant)
                        .padding(12.dp),
                    verticalArrangement = Arrangement.spacedBy(4.dp),
                ) {
                    val graphNodes = counts.optInt("rail_graph_node", 0)
                    val emus = counts.optInt("emu_archive", 0)
                    val stations = counts.optInt("station_profile", 0)
                    val spots = counts.optInt("photo_spot_clean", 0)
                    val sizeMb = (localInfo?.optLong("size_bytes", 0L) ?: 0L) / 1_000_000.0
                    BasicText(
                        "轨网节点 $graphNodes · 动车组档案 $emus 组 · 车站档案 $stations 站 · 精选机位 $spots 个",
                        style = RailTheme.tabularStyle(RailTheme.inkSecondary, sizeSp = 12.5f, weight = FontWeight.Normal),
                    )
                    if (sizeMb > 0.1) {
                        BasicText(
                            "本地库体积：${String.format(java.util.Locale.US, "%.1f", sizeMb)} MB",
                            style = RailTheme.captionStyle(),
                        )
                    }
                }
            }
            if (message.isNotBlank()) {
                BasicText(message, style = RailTheme.cardBodyStyle(RailTheme.inkSecondary))
            }
            RailButton(
                label = if (busy) "正在处理…" else "检查全量数据包更新",
                onClick = {
                    if (busy || baseUrl.isBlank()) return@RailButton
                    scope.launch {
                        busy = true
                        message = "正在检查独立数据包发布…"
                        try {
                            val res = withContext(Dispatchers.IO) { fetchJson("/api/updates/dictionary/pack") }
                            checkInfo = res
                            localInfo = res.optJSONObject("current") ?: localInfo
                            val latest = res.optString("latest_version").takeUnless { it.isBlank() || it == "null" }
                            message = when {
                                res.optBoolean("update_available") && latest != null -> {
                                    val mb = (res.optJSONObject("asset")?.optLong("size", 0L) ?: 0L) / 1_000_000.0
                                    "发现新数据包 $latest（压缩包约 ${String.format(java.util.Locale.US, "%.1f", mb)} MB），更新无需重装 App。"
                                }
                                latest != null -> "本地数据包已是最新（$latest）。"
                                else -> res.optString("note").ifBlank { "暂未发现可用的独立数据包版本。" }
                            }
                        } catch (e: CancellationException) {
                            throw e
                        } catch (e: Exception) {
                            message = "检查数据包失败：${e.message ?: "请检查网络"}"
                        } finally {
                            busy = false
                        }
                    }
                },
                modifier = Modifier.fillMaxWidth(),
                style = RailButtonStyle.TONAL,
                icon = if (busy) "loader" else "search",
                enabled = !busy && baseUrl.isNotBlank(),
                tag = "data-pack-check-button",
            )
            val latest = checkInfo?.optString("latest_version")?.takeUnless { it.isBlank() || it == "null" }
            if (checkInfo?.optBoolean("update_available") == true && latest != null) {
                RailButton(
                    label = if (busy) "正在下载并校验…" else "下载并更新数据包 $latest",
                    onClick = {
                        if (busy || baseUrl.isBlank()) return@RailButton
                        scope.launch {
                            busy = true
                            message = "正在下载并校验 $latest（SHA-256 + SQLite 完整性校验）…"
                            try {
                                val body = JSONObject().put("latest_version", latest).toString()
                                val res = withContext(Dispatchers.IO) {
                                    fetchJson("/api/updates/dictionary/pack/apply", method = "POST", body = body, readTimeoutMs = 240_000)
                                }
                                localInfo = res.optJSONObject("current") ?: localInfo
                                checkInfo = null
                                message = "数据包 $latest 已更新生效，无需重启 App。"
                            } catch (e: CancellationException) {
                                throw e
                            } catch (e: Exception) {
                                message = "更新数据包失败：${e.message ?: "请稍后重试"}"
                            } finally {
                                busy = false
                            }
                        }
                    },
                    modifier = Modifier.fillMaxWidth(),
                    style = RailButtonStyle.PRIMARY,
                    icon = if (busy) "loader" else "down",
                    enabled = !busy,
                    tag = "data-pack-apply-button",
                )
            }
            val releaseUrl = checkInfo?.optString("release_url").orEmpty()
            if (releaseUrl.startsWith("https://github.com/Xiao-John/OpenRailFanAI/releases/")) {
                RailButton(
                    label = "查看数据包说明",
                    onClick = { onOpenUrl(releaseUrl) },
                    modifier = Modifier.fillMaxWidth(),
                    style = RailButtonStyle.GHOST,
                    icon = "external-link",
                    compact = true,
                )
            }
        }
    }
}

@Composable
private fun PhotoDictionarySummary(local: JSONObject?) {
    val photo = local?.optJSONObject("photo_spots")
    Column(
        Modifier.fillMaxWidth()
            .clip(RoundedCornerShape(RailTheme.controlRadius))
            .background(RailTheme.surfaceVariant)
            .padding(12.dp),
        verticalArrangement = Arrangement.spacedBy(6.dp),
    ) {
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            RailIcon("aperture", Modifier.size(15.dp), RailTheme.accent)
            BasicText("机位攻略库", style = RailTheme.labelStyle(RailTheme.inkPrimary).copy(fontWeight = FontWeight.SemiBold))
        }
        when {
            local == null -> BasicText("尚未读取本地机位库，请刷新确认。", style = RailTheme.cardBodyStyle(RailTheme.inkSecondary))
            photo == null -> BasicText(
                if (local.optBoolean("available")) "当前服务未提供机位库信息。" else "暂未读取到本地机位库，请刷新确认。",
                style = RailTheme.cardBodyStyle(RailTheme.inkSecondary),
            )
            !photo.optBoolean("available") -> BasicText("本机尚未收录机位攻略，随软件更新接收。", style = RailTheme.cardBodyStyle(RailTheme.inkSecondary))
            else -> {
                val documents = photo.optLong("documents", -1)
                val scopes = photo.optLong("scopes", -1)
                if (documents >= 0 && scopes >= 0) {
                    BasicText(
                        "已收录 $documents 篇攻略 · $scopes 个收录范围",
                        style = RailTheme.tabularStyle(RailTheme.inkSecondary, sizeSp = 13.5f, weight = FontWeight.Normal),
                    )
                }
                val version = photo.optString("version").takeUnless { it.isBlank() || it == "null" }
                BasicText(
                    "机位数据版本：${version ?: "未提供"}",
                    style = RailTheme.tabularStyle(RailTheme.inkSecondary, sizeSp = 13f, weight = FontWeight.Normal),
                )
                BasicText("篇数不代表机位数量；数据版本不代表重新采集时间。", style = RailTheme.captionStyle(RailTheme.inkTertiary))
            }
        }
        BasicText("机位攻略随软件内置词典分发，在线时刻词典更新不会刷新机位库。", style = RailTheme.captionStyle(RailTheme.inkTertiary))
    }
}

@Composable
private fun UpdateProgressPanel(event: JSONObject?, elapsed: Long, software: Boolean = false) {
    val stage = event?.optString("stage").orEmpty()
    val done = event?.optLong("completed", -1) ?: -1
    val total = event?.optLong("total", -1) ?: -1
    val bytes = stage == "download" && event?.optString("unit") == "bytes"
    val measured = bytes && done >= 0 && total > 0 && done <= total
    val title = when (stage) {
        "check" -> if (software) "正在核对软件版本" else "正在核对时刻词典版本"
        "signature" -> "正在校验安装包签名"
        "download" -> "正在下载更新包"
        "verify" -> "正在校验更新包"
        "import" -> "正在导入时刻词典数据"
        "validate" -> "正在检查数据完整性"
        "commit" -> "正在保存时刻词典数据"
        "refresh" -> "正在确认本地词典版本"
        else -> "正在等待更新服务"
    }
    Column(
        Modifier.fillMaxWidth()
            .clip(RoundedCornerShape(RailTheme.controlRadius))
            .background(RailTheme.surfaceVariant)
            .padding(12.dp),
        verticalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Row(
            Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.SpaceBetween,
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Row(Modifier.weight(1f), verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                RailIcon("loader", Modifier.size(15.dp), RailTheme.accent)
                BasicText(title, style = RailTheme.labelStyle(RailTheme.inkPrimary).copy(fontWeight = FontWeight.SemiBold))
            }
            BasicText("${elapsed}秒", style = RailTheme.tabularStyle(RailTheme.inkSecondary, sizeSp = 12.5f, weight = FontWeight.Medium))
        }
        Box(
            Modifier.fillMaxWidth().height(6.dp)
                .clip(RoundedCornerShape(3.dp))
                .background(RailTheme.surfaceSunken),
        ) {
            if (measured) {
                Box(
                    Modifier.fillMaxWidth((done.toFloat() / total).coerceIn(0f, 1f))
                        .fillMaxHeight()
                        .clip(RoundedCornerShape(3.dp))
                        .background(RailTheme.accentFill),
                )
            } else {
                // Calm static tonal bar (no looping animations per Signal guidelines).
                Box(
                    Modifier.fillMaxWidth(0.35f)
                        .fillMaxHeight()
                        .clip(RoundedCornerShape(3.dp))
                        .background(RailTheme.accentFill.copy(alpha = 0.65f)),
                )
            }
        }
        val detail = when {
            measured -> "${formatUpdateBytes(done)} / ${formatUpdateBytes(total)} · 下载 ${(done * 100 / total).coerceIn(0, 100)}%"
            bytes && done >= 0 -> "已下载 ${formatUpdateBytes(done)}，总大小未知"
            stage == "import" -> {
                val table = when (event?.optString("table")) { "g_stop" -> "车站"; "g_trip" -> "车次"; "g_stop_time" -> "站序与时刻"; else -> "数据" }
                "$table · 已处理 ${done.coerceAtLeast(0)} 条记录"
            }
            stage == "commit" -> "正在保存数据；即使请求取消，保存仍可能完成。"
            else -> "本阶段耗时取决于网络和设备性能。"
        }
        BasicText(detail, style = RailTheme.tabularStyle(RailTheme.inkSecondary, sizeSp = 13f, weight = FontWeight.Normal))
        BasicText("百分比仅表示下载进度；下载后还需校验并保存数据。", style = RailTheme.captionStyle(RailTheme.inkTertiary))
    }
}

internal fun formatUpdateBytes(bytes: Long): String = when {
    bytes >= 1024 * 1024 -> String.format(java.util.Locale.ROOT, "%.1f MB", bytes / (1024.0 * 1024))
    bytes >= 1024 -> String.format(java.util.Locale.ROOT, "%.1f KB", bytes / 1024.0)
    else -> "$bytes B"
}
