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
    val search = snapshot.optJSONObject("search")
    val items = photoObjects(search?.optJSONArray("items"))
    val documents = photoObjects(snapshot.optJSONArray("documents"))
    Column(modifier, verticalArrangement = Arrangement.spacedBy(12.dp)) {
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
        if (search?.optBoolean("available", true) == false) {
            PhotoNotice("旧词典未提供标注，继续阅读原攻略。", tone = RailTone.WARNING)
        }
        snapshot.optString("search_error").takeIf(String::isNotBlank)?.let {
            PhotoNotice(it, tone = RailTone.DANGER)
        }
    }
    selected?.let { target -> PhotoIssueDialog(target, loadDetails) { selected = null } }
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
