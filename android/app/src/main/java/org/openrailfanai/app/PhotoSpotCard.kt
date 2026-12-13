package org.openrailfanai.app

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicText
import androidx.compose.foundation.verticalScroll
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.LocalUriHandler
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.window.Dialog
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.json.JSONObject

internal data class PhotoIssueTarget(val url: String, val occurrenceId: String?)

@Composable
internal fun PhotoSpotResults(
    snapshot: JSONObject,
    backendUrl: String?,
    modifier: Modifier = Modifier,
    loadDetails: suspend (PhotoIssueTarget) -> List<JSONObject> = { target ->
        withContext(Dispatchers.IO) {
            require(!backendUrl.isNullOrBlank()) { "设备内服务尚未连接" }
            PhotoSpotRepository(backendUrl).details(target.url, target.occurrenceId)
        }
    },
) {
    var selected by remember { mutableStateOf<PhotoIssueTarget?>(null) }
    var showAllClean by remember { mutableStateOf(false) }
    val search = snapshot.optJSONObject("search")
    val cleanSpots = photoObjects(search?.optJSONArray("clean_spots"))
    val items = photoObjects(search?.optJSONArray("items"))
    val documents = photoObjects(snapshot.optJSONArray("documents"))
    Column(modifier, verticalArrangement = Arrangement.spacedBy(12.dp)) {
        if (cleanSpots.isNotEmpty()) {
            val visibleClean = if (showAllClean || cleanSpots.size <= 5) cleanSpots else cleanSpots.take(5)
            visibleClean.forEach { sp ->
                key(sp.optString("spot_id").ifBlank { sp.optString("name") }) {
                    CleanPhotoSpotCard(sp)
                }
            }
            if (cleanSpots.size > 5) {
                RailButton(
                    label = if (showAllClean) "收起机位" else "展开全部 ${cleanSpots.size} 个精选机位",
                    onClick = { showAllClean = !showAllClean },
                    modifier = Modifier.fillMaxWidth(),
                    style = RailButtonStyle.TONAL,
                    icon = if (showAllClean) "chevron-up" else "chevron-down",
                    compact = true,
                )
            }
        }
        items.forEach { item ->
            key(item.optString("occurrence_id")) {
                PhotoSpotCard(item) { selected = PhotoIssueTarget(item.optString("url"), item.optString("occurrence_id")) }
            }
        }
        if (items.isNotEmpty()) {
            BasicText(
                "共 ${search?.optInt("total")} 处 · 显示 ${search?.optInt("shown")} 处" +
                    if (search?.optBoolean("truncated") == true) "，其余结果未展示" else "",
                style = RailTheme.tabularStyle(RailTheme.inkSecondary, sizeSp = 12.5f, weight = FontWeight.Normal),
            )
        }
        documents.filter { doc ->
            // Reviewed document issues are already reachable from their displayed occurrence cards.
            doc.optString("status") != "reviewed" || items.none { it.optString("url") == doc.optString("url") }
        }.forEach { doc ->
            PhotoSourceCard(doc) { selected = PhotoIssueTarget(doc.optString("url"), null) }
        }
        if (search?.optBoolean("available", true) == false && cleanSpots.isEmpty()) {
            PhotoNotice("旧词典未提供标注，继续阅读原攻略。", tone = RailTone.WARNING)
        }
        snapshot.optString("search_error").takeIf(String::isNotBlank)?.let {
            PhotoNotice(it, tone = RailTone.DANGER)
        }
    }
    selected?.let { target -> PhotoIssueDialog(target, loadDetails) { selected = null } }
}

@Composable
internal fun CleanPhotoSpotCard(spot: JSONObject, alongRoute: Boolean = false) {
    val uriHandler = LocalUriHandler.current
    val name = spot.optString("name").ifBlank { "机位" }
    val city = spot.optString("city")
    val status = spot.optString("status", "uncertain")
    val (statusLabel, statusTone, statusIcon) = when (status) {
        "active" -> if (alongRoute) Triple("原文称可拍", RailTone.INFO, "info")
            else Triple("近期可用", RailTone.POSITIVE, "check")
        "fenced_or_closed" -> Triple("疑似封网/停用", RailTone.DANGER, "alert")
        else -> Triple("待现场核实", RailTone.WARNING, "info")
    }
    val stations = (0 until (spot.optJSONArray("stations")?.length() ?: 0))
        .mapNotNull { spot.optJSONArray("stations")?.optString(it)?.takeIf(String::isNotBlank) }
    val lines = (0 until (spot.optJSONArray("lines")?.length() ?: 0))
        .mapNotNull { spot.optJSONArray("lines")?.optString(it)?.takeIf(String::isNotBlank) }
    val subjects = (0 until (spot.optJSONArray("subjects")?.length() ?: 0))
        .mapNotNull { spot.optJSONArray("subjects")?.optString(it)?.takeIf(String::isNotBlank) }
    val locationHint = spot.optString("location_hint")
    val lighting = spot.optString("lighting")
    val focalLength = spot.optString("focal_length")
    val safety = spot.optString("access_and_safety")
    val url = spot.optString("url")
    val articleTitle = spot.optString("article_title")
    val pubTime = spot.optString("pub_time")

    RailCard(
        modifier = Modifier.fillMaxWidth(),
        contentPadding = PaddingValues(14.dp),
        color = if (alongRoute) RailTheme.surfaceVariant else RailTheme.surface,
        elevation = if (alongRoute) 0 else 1,
        tag = "clean-photo-spot-card",
    ) {
        Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
            Row(
                Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                RailIconTile(
                    icon = "aperture",
                    tone = if (status == "fenced_or_closed") RailTone.DANGER else RailTone.INFO,
                    size = 36.dp,
                    iconSize = 18.dp,
                )
                BasicText(
                    text = name,
                    modifier = Modifier.weight(1f),
                    maxLines = 2,
                    overflow = TextOverflow.Ellipsis,
                    style = RailTheme.headlineStyle(RailTheme.inkPrimary),
                )
                RailStatusPill(text = statusLabel, tone = statusTone, icon = statusIcon)
            }

            if (alongRoute) {
                val date = pubTime.ifBlank { "日期未知" }
                val verified = spot.optString("confidence") == "L2_verified"
                val matchingLine = spot.opt("matched_line") as? String
                val evidence = if (matchingLine.isNullOrBlank()) "关联车站" else "关联车站及$matchingLine"
                val review = if (verified) "已交叉核对" else "待复核"
                BasicText("原文 $date · $review · $evidence",
                    style = RailTheme.captionStyle(if (verified) RailTheme.inkSecondary else RailTheme.warning))
            }

            if (city.isNotBlank() || stations.isNotEmpty() || lines.isNotEmpty()) {
                Row(
                    Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    if (city.isNotBlank()) {
                        RailStatusPill(text = city, tone = RailTone.ACCENT, icon = "map-pin")
                    }
                    stations.take(3).forEach { st ->
                        RailStatusPill(text = st, tone = RailTone.NEUTRAL, icon = "train")
                    }
                    lines.take(3).forEach { ln ->
                        RailStatusPill(text = ln, tone = RailTone.INFO, icon = "route")
                    }
                }
            }

            val detailRows = buildList {
                if (locationHint.isNotBlank()) add("位置" to locationHint)
                if (subjects.isNotEmpty()) add("可拍" to subjects.take(5).joinToString("、"))
                if (lighting.isNotBlank()) add("光线" to lighting)
                if (focalLength.isNotBlank()) add("焦段" to focalLength)
                if (safety.isNotBlank()) add("交通/安全" to safety)
            }
            if (detailRows.isNotEmpty()) {
                Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    detailRows.forEach { (k, v) ->
                        BasicText(
                            text = "$k：$v",
                            style = RailTheme.cardBodyStyle(
                                if (k == "交通/安全" && status == "fenced_or_closed") RailTheme.danger else RailTheme.inkPrimary
                            ),
                        )
                    }
                }
            }

            if (url.startsWith("https://") || url.startsWith("http://")) {
                Row(
                    Modifier.fillMaxWidth()
                        .clip(RoundedCornerShape(10.dp))
                        .clickable(role = Role.Button) { runCatching { uriHandler.openUri(url) } }
                        .heightIn(min = 44.dp)
                        .padding(horizontal = 4.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    RailIcon("external-link", Modifier.size(14.dp), RailTheme.inkSecondary)
                    BasicText(
                        text = buildString {
                            append("来源：")
                            append(articleTitle.ifBlank { url })
                            if (!alongRoute && pubTime.isNotBlank()) append("（$pubTime）")
                        },
                        modifier = Modifier.weight(1f),
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                        style = RailTheme.captionStyle(RailTheme.inkSecondary),
                    )
                }
            }
        }
    }
}

@Composable
internal fun PhotoSpotCard(item: JSONObject, onPending: () -> Unit) {
    val claims = photoObjects(item.optJSONArray("claims"))
    val markers = photoObjects(item.optJSONArray("issue_markers"))
    val spotName = item.optString("name_raw").ifBlank { "机位线索" }
    val unconditional = claims.filter { it.isNull("group_id") || it.optString("group_id").isBlank() }
    val core = unconditional.flatMap(::photoClaimRows).filter { it.first in setOf("城市", "机位类型") }.distinct()
    val cityValue = core.firstOrNull { it.first == "城市" }?.second
    val typeValues = core.filter { it.first == "机位类型" }.map { it.second }

    RailCard(
        modifier = Modifier.fillMaxWidth(),
        contentPadding = PaddingValues(16.dp),
        tag = "photo-spot-card",
    ) {
        Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
            // Visual-forward rounded-16dp header banner
            Box(
                Modifier.fillMaxWidth()
                    .clip(RoundedCornerShape(16.dp))
                    .background(RailTheme.infoContainer)
                    .padding(14.dp),
            ) {
                Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                    Row(
                        Modifier.fillMaxWidth(),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(10.dp),
                    ) {
                        RailIconTile(
                            icon = "aperture",
                            tone = RailTone.INFO,
                            size = 38.dp,
                            iconSize = 20.dp,
                        )
                        BasicText(
                            text = spotName,
                            modifier = Modifier.weight(1f),
                            maxLines = 2,
                            overflow = TextOverflow.Ellipsis,
                            style = RailTheme.headlineStyle(RailTheme.inkPrimary),
                        )
                        RailStatusPill("机位线索", tone = RailTone.INFO)
                    }
                    if (cityValue != null || typeValues.isNotEmpty()) {
                        Row(
                            Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                            horizontalArrangement = Arrangement.spacedBy(8.dp),
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            cityValue?.let { city ->
                                RailStatusPill(
                                    text = city,
                                    tone = RailTone.ACCENT,
                                    icon = "map-pin",
                                )
                            }
                            typeValues.forEach { tag ->
                                RailStatusPill(
                                    text = tag,
                                    tone = RailTone.NEUTRAL,
                                    icon = "binoculars",
                                )
                            }
                        }
                    }
                }
            }

            // Keep separate condition groups; never make a new combined claim.
            claims.groupBy { it.optString("group_id").takeUnless { id -> id.isBlank() || id == "null" } }.forEach { (group, values) ->
                val rows = values.flatMap(::photoClaimRows).filterNot {
                    (group == null && it in core) || (it.first == "参照位置" && it.second == item.optString("name_raw"))
                }
                if (rows.isNotEmpty()) {
                    Column(
                        Modifier.fillMaxWidth()
                            .clip(RoundedCornerShape(RailTheme.controlRadius))
                            .background(RailTheme.surfaceVariant)
                            .padding(12.dp),
                        verticalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        if (group != null) {
                            BasicText("原文条件组", style = RailTheme.overlineStyle(RailTheme.inkTertiary))
                        }
                        rows.distinct().forEachIndexed { idx, (label, value) ->
                            if (idx > 0) RailDivider()
                            Column(verticalArrangement = Arrangement.spacedBy(2.dp)) {
                                BasicText(label, style = RailTheme.captionStyle(RailTheme.inkSecondary))
                                BasicText(
                                    value,
                                    style = RailTheme.cardBodyStyle(RailTheme.inkPrimary).copy(fontWeight = FontWeight.Medium),
                                )
                            }
                        }
                        values.mapNotNull { (it.opt("valid_time_raw") as? String)?.takeIf(String::isNotBlank) }.distinct().forEach {
                            Row(
                                verticalAlignment = Alignment.CenterVertically,
                                horizontalArrangement = Arrangement.spacedBy(5.dp),
                            ) {
                                RailIcon("clock", Modifier.size(13.dp), RailTheme.inkTertiary)
                                BasicText("原文时效：$it", style = RailTheme.captionStyle(RailTheme.inkTertiary))
                            }
                        }
                    }
                }
            }

            if (markers.isNotEmpty()) {
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.End) {
                    PhotoPendingButton(onPending)
                }
            }

            PhotoSourceRow(item.optString("url"), "机位名称保留原文称呼；开放及交通信息保留原文时效。")
        }
    }
}

@Composable
private fun PhotoSourceCard(doc: JSONObject, onPending: () -> Unit) {
    val status = doc.optString("status")
    RailCard(
        modifier = Modifier.fillMaxWidth(),
        contentPadding = PaddingValues(16.dp),
        tag = "photo-source-card",
    ) {
        Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
            RailCardHeader(
                title = "攻略来源",
                icon = "book",
                tone = RailTone.NEUTRAL,
            )
            when (status) {
                "unreviewed" -> PhotoNotice("尚未复核，保留原攻略阅读。", tone = RailTone.WARNING)
                "stale" -> PhotoNotice("原文已变化，旧标注暂不作为已确认信息。", tone = RailTone.WARNING)
            }
            if (photoObjects(doc.optJSONArray("issue_markers")).isNotEmpty()) {
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.End) {
                    PhotoPendingButton(onPending)
                }
            }
            PhotoSourceRow(
                doc.optString("url"),
                if (status == "reviewed") "已复核，仍可能有待确认字段。" else "此来源不作为已确认的结构化事实。",
            )
        }
    }
}

@Composable
private fun PhotoPendingButton(onClick: () -> Unit) {
    val shape = RoundedCornerShape(12.dp)
    Row(
        Modifier.heightIn(min = 44.dp)
            .clip(shape)
            .background(RailTheme.warningContainer)
            .clickable(role = Role.Button, onClick = onClick)
            .padding(horizontal = 14.dp)
            .testTag("photo-pending"),
        horizontalArrangement = Arrangement.spacedBy(6.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        RailIcon("warning", Modifier.size(16.dp), RailTheme.warning)
        BasicText(
            "待确认",
            style = RailTheme.labelStyle(RailTheme.warning).copy(fontWeight = FontWeight.SemiBold),
        )
    }
}

@Composable
private fun PhotoSourceRow(url: String, note: String) {
    var expanded by remember(url) { mutableStateOf(false) }
    val uri = LocalUriHandler.current
    val shape = RoundedCornerShape(12.dp)
    Column(
        Modifier.fillMaxWidth()
            .clip(shape)
            .background(RailTheme.surfaceVariant),
    ) {
        Row(
            Modifier.fillMaxWidth()
                .heightIn(min = 44.dp)
                .clip(shape)
                .clickable(role = Role.Button) { expanded = !expanded }
                .padding(horizontal = 12.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            RailIcon("link", Modifier.size(16.dp), RailTheme.inkTertiary)
            BasicText("来源与查询详情", Modifier.weight(1f), style = RailTheme.captionStyle(RailTheme.inkSecondary))
            RailIcon(if (expanded) "chevron-up" else "chevron-down", Modifier.size(15.dp), RailTheme.inkTertiary)
        }
        if (expanded) {
            RailDivider(inset = 12.dp)
            Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                BasicText(note, style = RailTheme.captionStyle(RailTheme.inkSecondary))
                MarkdownDocument.safeLink(url)?.let { safe ->
                    Row(
                        Modifier.fillMaxWidth()
                            .heightIn(min = 44.dp)
                            .clip(RoundedCornerShape(8.dp))
                            .clickable(role = Role.Button) { uri.openUri(safe) }
                            .padding(vertical = 8.dp),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(6.dp),
                    ) {
                        RailIcon("external-link", Modifier.size(15.dp), RailTheme.accent)
                        BasicText(
                            url,
                            Modifier.weight(1f),
                            maxLines = 2,
                            overflow = TextOverflow.Ellipsis,
                            style = RailTheme.captionStyle(RailTheme.accent),
                        )
                    }
                }
            }
        }
    }
}

@Composable
private fun PhotoIssueDialog(
    target: PhotoIssueTarget,
    loader: suspend (PhotoIssueTarget) -> List<JSONObject>,
    onClose: () -> Unit,
) {
    var details by remember(target) { mutableStateOf<List<JSONObject>?>(null) }
    var error by remember(target) { mutableStateOf<String?>(null) }
    var revision by remember(target) { mutableStateOf(0) }
    LaunchedEffect(target, revision) {
        details = null; error = null
        try {
            details = loader(target)
        } catch (e: kotlinx.coroutines.CancellationException) {
            throw e
        } catch (e: Exception) {
            error = if (e is PhotoIssueUpdated) "说明已更新，请重新查看来源。" else "说明暂未加载，请重试。"
        }
    }
    Dialog(onDismissRequest = onClose) {
        RailCard(
            modifier = Modifier.fillMaxWidth(),
            elevation = 2,
            contentPadding = PaddingValues(18.dp),
            tag = "photo-issue-dialog",
        ) {
            Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
                RailCardHeader(
                    title = "待确认说明",
                    icon = "info",
                    tone = RailTone.WARNING,
                    trailing = {
                        RailIconButton(
                            icon = "close",
                            contentDescription = "关闭说明",
                            onClick = onClose,
                            tint = RailTheme.inkSecondary,
                            tag = "photo-issue-close",
                        )
                    },
                )
                Column(
                    Modifier.heightIn(max = 460.dp).verticalScroll(rememberScrollState()),
                    verticalArrangement = Arrangement.spacedBy(12.dp),
                ) {
                    if (details == null && error == null) {
                        PhotoNotice("正在加载说明…", tone = RailTone.NEUTRAL)
                    }
                    error?.let {
                        PhotoNotice(it, tone = RailTone.DANGER)
                        RailButton(
                            label = "重新加载",
                            onClick = { revision++ },
                            style = RailButtonStyle.TONAL,
                            icon = "refresh",
                            compact = true,
                        )
                    }
                    details?.forEachIndexed { idx, issue ->
                        if (idx > 0) RailDivider()
                        Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                            RailStatusPill(
                                text = if (issue.isNull("occurrence_id") || issue.optString("occurrence_id").isBlank()) "整篇攻略" else "本机位",
                                tone = RailTone.NEUTRAL,
                            )
                            BasicText(
                                issue.optString("title").ifBlank { "待确认" },
                                style = RailTheme.titleStyle(RailTheme.inkPrimary),
                            )
                            BasicText(
                                issue.optString("note"),
                                style = RailTheme.cardBodyStyle(RailTheme.inkSecondary),
                            )
                            if (issue.optString("source_status") == "stale") {
                                PhotoNotice("原文已变化，此说明不代表当前已确认信息。", tone = RailTone.WARNING)
                            }
                            PhotoEvidence(issue)
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun PhotoEvidence(issue: JSONObject) {
    var open by remember(issue.optString("issue_id")) { mutableStateOf(false) }
    RailButton(
        label = if (open) "收起原文依据" else "查看原文依据",
        onClick = { open = !open },
        style = RailButtonStyle.GHOST,
        icon = if (open) "chevron-up" else "chevron-down",
        compact = true,
    )
    if (open) {
        Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
            val quotes = photoObjects(issue.optJSONArray("evidence"))
                .mapNotNull { (it.opt("quote") as? String)?.takeIf(String::isNotBlank) }
            if (quotes.isEmpty()) {
                BasicText("暂无可展示的原文依据。", style = RailTheme.captionStyle())
            }
            quotes.forEach {
                BasicText(
                    it,
                    Modifier.fillMaxWidth()
                        .clip(RoundedCornerShape(10.dp))
                        .background(RailTheme.surfaceVariant)
                        .padding(12.dp),
                    style = RailTheme.captionStyle(RailTheme.inkSecondary),
                )
            }
            val uri = LocalUriHandler.current
            MarkdownDocument.safeLink(issue.optString("url"))?.let { safe ->
                RailButton(
                    label = "查看来源",
                    onClick = { uri.openUri(safe) },
                    style = RailButtonStyle.TONAL,
                    icon = "external-link",
                    compact = true,
                )
            }
        }
    }
}

@Composable
private fun PhotoNotice(text: String, tone: RailTone = RailTone.NEUTRAL) {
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
            style = RailTheme.captionStyle(if (tone == RailTone.NEUTRAL) RailTheme.inkSecondary else fg),
        )
    }
}
