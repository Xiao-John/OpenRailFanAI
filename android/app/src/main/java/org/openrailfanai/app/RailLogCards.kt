package org.openrailfanai.app

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicText
import androidx.compose.foundation.text.KeyboardOptions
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
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

internal fun todayIsoDate(): String = SimpleDateFormat("yyyy-MM-dd", Locale.US).format(Date())

internal fun formatRailLogRoute(fromStation: String, toStation: String): String {
    val from = fromStation.trim()
    val to = toStation.trim()
    return when {
        from.isNotEmpty() && to.isNotEmpty() -> "$from → $to"
        from.isNotEmpty() -> from
        to.isNotEmpty() -> to
        else -> "未填区间"
    }
}

internal fun formatRailLogEmu(emuModel: String?, emuNo: String?): String? {
    val parts = listOfNotNull(
        emuModel?.trim()?.takeIf(String::isNotEmpty),
        emuNo?.trim()?.takeIf(String::isNotEmpty),
    ).distinct()
    return parts.takeIf { it.isNotEmpty() }?.joinToString(" · ")
}

/**
 * Structured card summarizing personal RailLog metrics and up to 5 recent trip entries.
 */
@Composable
fun RailLogSummaryCard(
    value: RailLogSummaryResult,
    onTrainTap: (String) -> Unit = {},
    modifier: Modifier = Modifier,
) {
    RailCard(
        modifier = modifier.fillMaxWidth(),
        tag = "raillog-summary-card",
    ) {
        Column(
            modifier = Modifier.fillMaxWidth(),
            verticalArrangement = Arrangement.spacedBy(14.dp),
        ) {
            RailCardHeader(
                title = "运转本汇总",
                icon = "book",
                tone = RailTone.ACCENT,
                subtitle = "个人铁道里程与车组统计",
                trailing = {
                    RailStatusPill(
                        text = "${value.totalTrips} 次",
                        tone = RailTone.ACCENT,
                    )
                },
            )

            // 3-column summary metric strip
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .clip(RoundedCornerShape(RailTheme.tileRadius))
                    .background(RailTheme.surfaceVariant)
                    .padding(horizontal = 14.dp, vertical = 14.dp),
                horizontalArrangement = Arrangement.spacedBy(12.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                RailStat(
                    value = "${value.totalMileageKm} km",
                    label = "累计里程",
                    modifier = Modifier.weight(1f),
                    valueColor = RailTheme.accent,
                )
                RailStat(
                    value = "${value.uniqueStations}",
                    label = "打卡车站",
                    modifier = Modifier.weight(1f),
                )
                RailStat(
                    value = "${value.uniqueEmuModels}",
                    label = "车组型号",
                    modifier = Modifier.weight(1f),
                )
            }

            // Recent entries (up to 5)
            val recent = value.entries.take(5)
            if (recent.isEmpty()) {
                BasicText(
                    text = value.note?.takeIf(String::isNotBlank) ?: "暂无运转记录",
                    style = RailTheme.cardBodyStyle(RailTheme.inkSecondary),
                )
            } else {
                Column(
                    modifier = Modifier.fillMaxWidth(),
                    verticalArrangement = Arrangement.spacedBy(4.dp),
                ) {
                    recent.forEachIndexed { index, entry ->
                        if (index > 0) {
                            RailDivider()
                        }
                        RailLogSummaryEntryRow(
                            entry = entry,
                            onTrainTap = onTrainTap,
                        )
                    }
                }
                if (value.entries.size > 5) {
                    BasicText(
                        text = "展示最近 5 条，共 ${value.totalTrips} 条运转记录",
                        style = RailTheme.captionStyle(RailTheme.inkTertiary),
                    )
                }
            }

            val showNote = recent.isNotEmpty() && !value.note.isNullOrBlank()
            val showSources = value.sources.isNotEmpty()
            if (showNote || showSources) {
                Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    if (showNote) {
                        BasicText(
                            text = value.note.orEmpty(),
                            style = RailTheme.captionStyle(RailTheme.inkSecondary),
                        )
                    }
                    if (showSources) {
                        BasicText(
                            text = "来源：${value.sources.joinToString(" · ")}",
                            style = RailTheme.captionStyle(RailTheme.inkTertiary),
                        )
                    }
                }
            }
        }
    }
}

@Composable
private fun RailLogSummaryEntryRow(
    entry: RailLogEntry,
    onTrainTap: (String) -> Unit,
) {
    val badgeShape = RoundedCornerShape(RailTheme.badgeRadius)
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .heightIn(min = 48.dp)
            .padding(vertical = 4.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        Box(
            modifier = Modifier
                .heightIn(min = 44.dp)
                .clip(badgeShape)
                .clickable(
                    enabled = entry.trainCode.isNotBlank(),
                    role = Role.Button,
                ) { onTrainTap(entry.trainCode) }
                .padding(vertical = 4.dp),
            contentAlignment = Alignment.CenterStart,
        ) {
            TrainTierBadge(
                trainCode = entry.trainCode.ifBlank { "—" },
                trainMeta = entry.trainMeta,
            )
        }

        Column(
            modifier = Modifier.weight(1f),
            verticalArrangement = Arrangement.spacedBy(2.dp),
        ) {
            BasicText(
                text = formatRailLogRoute(entry.fromStation, entry.toStation),
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
                style = RailTheme.cardBodyStyle(RailTheme.inkPrimary).copy(fontWeight = FontWeight.Medium),
            )
            val metaParts = buildList {
                entry.date.takeIf(String::isNotBlank)?.let { add(it) }
                formatRailLogEmu(entry.emuModel, entry.emuNo)?.let { add(it) }
            }
            if (metaParts.isNotEmpty()) {
                BasicText(
                    text = metaParts.joinToString(" · "),
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    style = RailTheme.tabularStyle(RailTheme.inkSecondary, sizeSp = 12f, weight = FontWeight.Normal),
                )
            }
        }

        entry.mileageKm?.let { km ->
            RailStatusPill(
                text = "$km km",
                tone = RailTone.NEUTRAL,
            )
        }
    }
}

/**
 * Confirmable action card for Agent/OCR-proposed or manually entered RailLog trip entries.
 */
@Composable
fun RailLogDraftCard(
    value: RailLogDraftResult,
    onConfirmSave: (RailLogEntry) -> Unit = {},
    modifier: Modifier = Modifier,
    onCancel: (() -> Unit)? = null,
) {
    val initial = value.entry
    var date by remember(initial) { mutableStateOf(initial.date.ifBlank { todayIsoDate() }) }
    var trainCode by remember(initial) { mutableStateOf(initial.trainCode) }
    var fromStation by remember(initial) { mutableStateOf(initial.fromStation) }
    var toStation by remember(initial) { mutableStateOf(initial.toStation) }
    var emuNo by remember(initial) { mutableStateOf(initial.emuNo.orEmpty()) }
    var emuModel by remember(initial) { mutableStateOf(initial.emuModel.orEmpty()) }
    var mileageText by remember(initial) { mutableStateOf(initial.mileageKm?.toString().orEmpty()) }
    var notes by remember(initial) { mutableStateOf(initial.notes.orEmpty()) }
    var saved by remember(initial) { mutableStateOf(false) }
    var dismissed by remember(initial) { mutableStateOf(false) }

    val isManual = value.status == "manual"
    val canSave = !saved && !dismissed && trainCode.trim().isNotEmpty()

    RailCard(
        modifier = modifier.fillMaxWidth(),
        tag = "raillog-draft-card",
    ) {
        Column(
            modifier = Modifier.fillMaxWidth(),
            verticalArrangement = Arrangement.spacedBy(14.dp),
        ) {
            RailCardHeader(
                title = if (isManual) "手动录入行程" else "识别到一段行程",
                icon = if (isManual) "notebook" else "sparkles",
                tone = if (isManual) RailTone.ACCENT else RailTone.VIOLET,
                subtitle = value.reason?.takeIf(String::isNotBlank),
                trailing = if (saved) {
                    {
                        RailStatusPill(
                            text = "已记入运转本",
                            tone = RailTone.POSITIVE,
                            icon = "check",
                            modifier = Modifier.testTag("raillog-draft-saved-banner"),
                        )
                    }
                } else {
                    null
                },
            )

            if (saved) {
                // Clean read-only summary after saving
                DraftSavedSummary(
                    date = date.trim().ifBlank { todayIsoDate() },
                    trainCode = trainCode.trim().uppercase(),
                    trainMeta = initial.trainMeta,
                    fromStation = fromStation.trim(),
                    toStation = toStation.trim(),
                    emuText = formatRailLogEmu(emuModel, emuNo),
                    mileageKm = mileageText.trim().toIntOrNull(),
                    notes = notes.trim().ifBlank { null },
                )
            } else if (dismissed) {
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .clip(RoundedCornerShape(RailTheme.tileRadius))
                        .background(RailTheme.surfaceVariant)
                        .padding(horizontal = 14.dp, vertical = 10.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.SpaceBetween,
                ) {
                    RailStatusPill(
                        text = "已取消本次入库",
                        tone = RailTone.NEUTRAL,
                        icon = "circle-minus",
                    )
                    RailButton(
                        label = "重新编辑",
                        onClick = { dismissed = false },
                        style = RailButtonStyle.GHOST,
                        compact = true,
                    )
                }
            } else {
                // Editable form grouped in 2-column rows using RailTextField
                Column(
                    modifier = Modifier.fillMaxWidth(),
                    verticalArrangement = Arrangement.spacedBy(12.dp),
                ) {
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.spacedBy(10.dp),
                    ) {
                        LabeledDraftField(
                            label = "日期",
                            value = date,
                            placeholder = "YYYY-MM-DD",
                            onValueChange = { date = it },
                            modifier = Modifier.weight(1f),
                            tag = "raillog-draft-date",
                        )
                        LabeledDraftField(
                            label = "车次",
                            value = trainCode,
                            placeholder = "如 G1 / X101",
                            onValueChange = { trainCode = it },
                            modifier = Modifier.weight(1f),
                            tag = "raillog-draft-train",
                        )
                    }

                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.spacedBy(10.dp),
                    ) {
                        LabeledDraftField(
                            label = "出发站",
                            value = fromStation,
                            placeholder = "如 北京南",
                            onValueChange = { fromStation = it },
                            modifier = Modifier.weight(1f),
                            tag = "raillog-draft-from",
                        )
                        LabeledDraftField(
                            label = "到达站",
                            value = toStation,
                            placeholder = "如 上海虹桥",
                            onValueChange = { toStation = it },
                            modifier = Modifier.weight(1f),
                            tag = "raillog-draft-to",
                        )
                    }

                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.spacedBy(10.dp),
                    ) {
                        LabeledDraftField(
                            label = "车组号",
                            value = emuNo,
                            placeholder = "CR400BF-5033",
                            onValueChange = { emuNo = it },
                            modifier = Modifier.weight(1f),
                            tag = "raillog-draft-emu-no",
                        )
                        LabeledDraftField(
                            label = "车型",
                            value = emuModel,
                            placeholder = "CR400BF-Z",
                            onValueChange = { emuModel = it },
                            modifier = Modifier.weight(1f),
                            tag = "raillog-draft-emu-model",
                        )
                    }

                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.spacedBy(10.dp),
                    ) {
                        LabeledDraftField(
                            label = "里程 (km)",
                            value = mileageText,
                            placeholder = "如 1318",
                            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                            onValueChange = { next -> mileageText = next.filter(Char::isDigit) },
                            modifier = Modifier.weight(0.85f),
                            tag = "raillog-draft-mileage",
                        )
                        LabeledDraftField(
                            label = "备注",
                            value = notes,
                            placeholder = "席别、风景或拍车",
                            onValueChange = { notes = it },
                            modifier = Modifier.weight(1.35f),
                            tag = "raillog-draft-notes",
                        )
                    }
                }

                // Actions: GHOST 取消 + PRIMARY 确认记录
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(10.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    RailButton(
                        label = "取消",
                        onClick = {
                            if (onCancel != null) onCancel() else dismissed = true
                        },
                        style = RailButtonStyle.GHOST,
                        compact = true,
                    )
                    RailButton(
                        label = "确认记录",
                        onClick = {
                            val editedEntry = initial.copy(
                                date = date.trim().ifBlank { todayIsoDate() },
                                trainCode = trainCode.trim().uppercase(),
                                fromStation = fromStation.trim(),
                                toStation = toStation.trim(),
                                emuNo = emuNo.trim().ifBlank { null },
                                emuModel = emuModel.trim().ifBlank { null },
                                mileageKm = mileageText.trim().toIntOrNull(),
                                notes = notes.trim().ifBlank { null },
                            )
                            saved = true
                            onConfirmSave(editedEntry)
                        },
                        style = RailButtonStyle.PRIMARY,
                        icon = "check",
                        enabled = canSave,
                        compact = true,
                        tag = "raillog-draft-confirm",
                        modifier = Modifier.weight(1f),
                    )
                }
            }

            value.note?.takeIf(String::isNotBlank)?.let { note ->
                BasicText(
                    text = note,
                    style = RailTheme.captionStyle(RailTheme.inkTertiary),
                )
            }
        }
    }
}

@Composable
private fun DraftSavedSummary(
    date: String,
    trainCode: String,
    trainMeta: TrainMeta?,
    fromStation: String,
    toStation: String,
    emuText: String?,
    mileageKm: Int?,
    notes: String?,
) {
    Column(
        modifier = Modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(RailTheme.tileRadius))
            .background(RailTheme.surfaceVariant)
            .padding(14.dp),
        verticalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Row(
            modifier = Modifier.fillMaxWidth(),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.SpaceBetween,
        ) {
            TrainTierBadge(
                trainCode = trainCode.ifBlank { "—" },
                trainMeta = trainMeta,
            )
            BasicText(
                text = date,
                style = RailTheme.tabularStyle(RailTheme.inkSecondary, sizeSp = 12.5f, weight = FontWeight.Medium),
            )
        }

        Row(
            modifier = Modifier.fillMaxWidth(),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.SpaceBetween,
        ) {
            BasicText(
                text = formatRailLogRoute(fromStation, toStation),
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
                modifier = Modifier.weight(1f).padding(end = 8.dp),
                style = RailTheme.bodyStyle(RailTheme.inkPrimary).copy(fontWeight = FontWeight.SemiBold),
            )
            mileageKm?.let { km ->
                RailStatusPill(text = "$km km", tone = RailTone.POSITIVE)
            }
        }

        if (emuText != null) {
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                RailIcon("train", Modifier.size(14.dp), RailTheme.inkSecondary)
                BasicText(
                    text = emuText,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    style = RailTheme.tabularStyle(RailTheme.inkSecondary, sizeSp = 12.5f, weight = FontWeight.Medium),
                )
            }
        }

        if (notes != null) {
            BasicText(
                text = notes,
                maxLines = 2,
                overflow = TextOverflow.Ellipsis,
                style = RailTheme.captionStyle(RailTheme.inkTertiary),
            )
        }
    }
}

@Composable
private fun LabeledDraftField(
    label: String,
    value: String,
    placeholder: String,
    onValueChange: (String) -> Unit,
    modifier: Modifier = Modifier,
    keyboardOptions: KeyboardOptions = KeyboardOptions.Default,
    tag: String? = null,
) {
    Column(
        modifier = modifier,
        verticalArrangement = Arrangement.spacedBy(6.dp),
    ) {
        BasicText(
            text = label,
            style = RailTheme.captionStyle(RailTheme.inkSecondary).copy(fontWeight = FontWeight.Medium),
        )
        RailTextField(
            value = value,
            onValueChange = onValueChange,
            placeholder = placeholder,
            leadingIcon = null,
            keyboardOptions = keyboardOptions,
            contentDescription = label,
            tag = tag,
        )
    }
}
