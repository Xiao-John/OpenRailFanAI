package org.openrailfanai.app

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.WindowInsetsSides
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.only
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawing
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.windowInsetsPadding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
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
import androidx.compose.ui.unit.dp

data class OcrExtractedEntities(
    val trainCodes: List<String>,
    val emuNumbers: List<String>,
    val dates: List<String>,
    val rawSnippet: String,
) {
    val hasEntities: Boolean get() = trainCodes.isNotEmpty() || emuNumbers.isNotEmpty()
}

/**
 * Pure CR 2026-aware entity extractor for camera/album OCR text (tickets, station boards, EMU markings).
 */
object OcrEntityExtractor {
    private val TRAIN_CODE_REGEX = Regex("\\b(?:[XGTKDCZNVSY]|DH|DJ)\\d{1,5}\\b", RegexOption.IGNORE_CASE)
    private val EMU_NUMBER_REGEX = Regex("\\bCR[0-9]{3}[A-Z0-9-]{1,12}\\b", RegexOption.IGNORE_CASE)
    private val DATE_REGEX = Regex("\\b20\\d{2}[-/年]\\d{1,2}[-/月]\\d{1,2}(?:日|\\b)")
    private val DATE_PARTS_REGEX = Regex("(20\\d{2})[-/年](\\d{1,2})[-/月](\\d{1,2})日?")

    fun extract(rawText: String): OcrExtractedEntities {
        val normalized = rawText.trim()
        if (normalized.isEmpty()) {
            return OcrExtractedEntities(emptyList(), emptyList(), emptyList(), "")
        }

        val emuMatches = EMU_NUMBER_REGEX.findAll(normalized).toList()
        val emuRanges = emuMatches.map { it.range }
        val emuNumbers = emuMatches
            .map { it.value.trim().uppercase() }
            .distinct()

        val trainCodes = TRAIN_CODE_REGEX.findAll(normalized)
            .filterNot { match -> emuRanges.any { range -> match.range.first >= range.first && match.range.last <= range.last } }
            .map { it.value.trim().uppercase() }
            .distinct()
            .toList()

        val dates = DATE_REGEX.findAll(normalized)
            .map { it.value.trim() }
            .distinct()
            .toList()

        val snippet = normalized
            .replace(Regex("\\s+"), " ")
            .take(160)

        return OcrExtractedEntities(
            trainCodes = trainCodes,
            emuNumbers = emuNumbers,
            dates = dates,
            rawSnippet = snippet,
        )
    }

    internal fun toIsoDate(rawDate: String?): String? {
        val match = rawDate?.let { DATE_PARTS_REGEX.find(it) } ?: return null
        val year = match.groupValues[1]
        val month = match.groupValues[2].padStart(2, '0')
        val day = match.groupValues[3].padStart(2, '0')
        return "$year-$month-$day"
    }
}

/**
 * Bottom modal quick-action sheet for entities extracted from OCR text (tickets, carriage numbers, boards).
 */
@Composable
fun OcrEntitySheet(
    entities: OcrExtractedEntities,
    onDismiss: () -> Unit,
    onAskRouting: (String) -> Unit,
    onAskSchedule: (String) -> Unit,
    onLookupAlias: (String) -> Unit,
    onLogTrip: (RailLogEntry) -> Unit,
    onSendToAi: (String) -> Unit,
) {
    BackHandler { onDismiss() }

    var selectedEmu by remember(entities) { mutableStateOf(entities.emuNumbers.firstOrNull()) }
    var selectedTrain by remember(entities) { mutableStateOf(entities.trainCodes.firstOrNull()) }
    var selectedDate by remember(entities) { mutableStateOf(entities.dates.firstOrNull()) }

    val sheetShape = RoundedCornerShape(topStart = RailTheme.sheetRadius, topEnd = RailTheme.sheetRadius)
    val scrimInteraction = remember { MutableInteractionSource() }
    val sheetInteraction = remember { MutableInteractionSource() }

    val routingTarget = selectedEmu ?: selectedTrain
    val canAskRouting = !routingTarget.isNullOrBlank()
    val canAskTrainActions = !selectedTrain.isNullOrBlank()
    val canLogTrip = !selectedTrain.isNullOrBlank() || !selectedEmu.isNullOrBlank()

    Box(
        modifier = Modifier
            .fillMaxSize()
            .background(RailTheme.scrim)
            .clickable(
                interactionSource = scrimInteraction,
                indication = null,
                onClick = onDismiss,
            )
            .testTag("ocr-entity-sheet-overlay"),
        contentAlignment = Alignment.BottomCenter,
    ) {
        Column(
            modifier = Modifier
                .fillMaxWidth()
                .railElevation(sheetShape, level = 3)
                .clip(sheetShape)
                .background(RailTheme.surface)
                .clickable(
                    interactionSource = sheetInteraction,
                    indication = null,
                    onClick = {},
                )
                .windowInsetsPadding(
                    WindowInsets.safeDrawing.only(WindowInsetsSides.Bottom + WindowInsetsSides.Horizontal),
                )
                .padding(horizontal = 20.dp, vertical = 12.dp)
                .testTag("ocr-entity-sheet"),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            // Drag handle
            Box(
                modifier = Modifier.fillMaxWidth(),
                contentAlignment = Alignment.Center,
            ) {
                Box(
                    modifier = Modifier
                        .width(36.dp)
                        .height(4.dp)
                        .clip(RoundedCornerShape(2.dp))
                        .background(RailTheme.outlineStrong),
                )
            }

            // Header
            RailCardHeader(
                title = "识图铁路实体",
                subtitle = "点选车次或车组号后一键查询或入库",
                icon = "scan-text",
                tone = RailTone.ACCENT,
                trailing = {
                    RailIconButton(
                        icon = "close",
                        contentDescription = "关闭识图快捷面板",
                        onClick = onDismiss,
                        tint = RailTheme.inkSecondary,
                        size = 44.dp,
                        iconSize = 18.dp,
                        tag = "ocr-entity-sheet-close",
                    )
                },
            )

            RailDivider()

            Column(
                modifier = Modifier
                    .fillMaxWidth()
                    .verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                // Detected train codes (train / ACCENT)
                if (entities.trainCodes.isNotEmpty()) {
                    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                        RailSectionHeader(title = "识别到的车次")
                        entities.trainCodes.forEach { code ->
                            OcrSelectableEntityRow(
                                title = code,
                                subtitle = if (selectedTrain == code) "已选车次 · 点击取消" else "车次号 · 点击选用",
                                icon = "train",
                                tone = RailTone.ACCENT,
                                selected = selectedTrain == code,
                                onClick = { selectedTrain = if (selectedTrain == code) null else code },
                                tag = "ocr-chip-train-$code",
                            )
                        }
                    }
                }

                // Detected EMU numbers (station / INFO)
                if (entities.emuNumbers.isNotEmpty()) {
                    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                        RailSectionHeader(title = "识别到的车组号")
                        entities.emuNumbers.forEach { emu ->
                            OcrSelectableEntityRow(
                                title = emu,
                                subtitle = if (selectedEmu == emu) "已选车组 · 点击取消" else "动车组编号 · 点击选用",
                                icon = "station",
                                tone = RailTone.INFO,
                                selected = selectedEmu == emu,
                                onClick = { selectedEmu = if (selectedEmu == emu) null else emu },
                                tag = "ocr-chip-emu-$emu",
                            )
                        }
                    }
                }

                // Detected dates (calendar / POSITIVE)
                if (entities.dates.isNotEmpty()) {
                    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                        RailSectionHeader(title = "识别到的日期")
                        entities.dates.forEach { dateText ->
                            OcrSelectableEntityRow(
                                title = dateText,
                                subtitle = if (selectedDate == dateText) "已选乘车日期 · 点击取消" else "日期 · 点击选用",
                                icon = "calendar",
                                tone = RailTone.POSITIVE,
                                selected = selectedDate == dateText,
                                onClick = { selectedDate = if (selectedDate == dateText) null else dateText },
                                tag = "ocr-chip-date-$dateText",
                            )
                        }
                    }
                }

                // Compact OCR snippet preview (ticket / WARNING)
                if (entities.rawSnippet.isNotBlank()) {
                    RailListRow(
                        title = "票面 / 铭牌原文",
                        subtitle = entities.rawSnippet,
                        icon = "ticket",
                        tone = RailTone.WARNING,
                        modifier = Modifier
                            .clip(RoundedCornerShape(RailTheme.tileRadius))
                            .background(RailTheme.surfaceVariant),
                    )
                }

                RailDivider()

                // 5 one-tap 44dp+ action buttons using RailButton
                Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.spacedBy(10.dp),
                    ) {
                        RailButton(
                            label = "查交路",
                            icon = "route",
                            style = RailButtonStyle.PRIMARY,
                            enabled = canAskRouting,
                            compact = true,
                            onClick = {
                                val target = selectedEmu ?: selectedTrain ?: return@RailButton
                                val prompt = if (selectedEmu != null) {
                                    "$target 今天担当什么交路"
                                } else {
                                    "$target 今天由哪组车担当"
                                }
                                onAskRouting(prompt)
                            },
                            modifier = Modifier.weight(1f),
                            tag = "ocr-action-routing",
                        )
                        RailButton(
                            label = "查时刻",
                            icon = "clock",
                            style = RailButtonStyle.TONAL,
                            enabled = canAskTrainActions,
                            compact = true,
                            onClick = {
                                val code = selectedTrain ?: return@RailButton
                                val isoDate = OcrEntityExtractor.toIsoDate(selectedDate)
                                val prompt = if (isoDate != null) "$code $isoDate 时刻表" else "$code 今天的时刻表"
                                onAskSchedule(prompt)
                            },
                            modifier = Modifier.weight(1f),
                            tag = "ocr-action-schedule",
                        )
                    }

                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.spacedBy(10.dp),
                    ) {
                        RailButton(
                            label = "新旧号对照",
                            icon = "compare",
                            style = RailButtonStyle.OUTLINE,
                            enabled = canAskTrainActions,
                            compact = true,
                            onClick = {
                                val code = selectedTrain ?: return@RailButton
                                onLookupAlias(code)
                            },
                            modifier = Modifier.weight(1f),
                            tag = "ocr-action-alias",
                        )
                        RailButton(
                            label = "记入运转本",
                            icon = "notebook",
                            style = RailButtonStyle.OUTLINE,
                            enabled = canLogTrip,
                            compact = true,
                            onClick = {
                                val entry = RailLogEntry(
                                    date = OcrEntityExtractor.toIsoDate(selectedDate) ?: todayIsoDate(),
                                    trainCode = selectedTrain.orEmpty(),
                                    emuNo = selectedEmu,
                                    notes = entities.rawSnippet.take(80).ifBlank { null },
                                )
                                onLogTrip(entry)
                            },
                            modifier = Modifier.weight(1f),
                            tag = "ocr-action-log",
                        )
                    }

                    RailButton(
                        label = "发给 AI 分析",
                        icon = "sparkles",
                        style = RailButtonStyle.TONAL,
                        enabled = true,
                        compact = true,
                        onClick = {
                            val parts = buildList {
                                selectedTrain?.let { add("车次 $it") }
                                selectedEmu?.let { add("车组 $it") }
                                selectedDate?.let { add("日期 $it") }
                            }
                            val prompt = buildString {
                                append("请帮我分析这张图片识别到的铁路信息")
                                if (parts.isNotEmpty()) {
                                    append("（")
                                    append(parts.joinToString("、"))
                                    append("）")
                                }
                                if (entities.rawSnippet.isNotBlank()) {
                                    append("：")
                                    append(entities.rawSnippet)
                                }
                            }
                            onSendToAi(prompt)
                        },
                        modifier = Modifier.fillMaxWidth(),
                        tag = "ocr-action-ai",
                    )
                }
            }
        }
    }
}

@Composable
private fun OcrSelectableEntityRow(
    title: String,
    subtitle: String,
    icon: String,
    tone: RailTone,
    selected: Boolean,
    onClick: () -> Unit,
    tag: String,
) {
    val (toneBg, _) = tone.colors()
    val rowBg = if (selected) toneBg.copy(alpha = if (RailTheme.dark) 0.45f else 0.5f) else RailTheme.surfaceVariant.copy(alpha = 0.55f)
    RailListRow(
        title = title,
        subtitle = subtitle,
        icon = icon,
        tone = tone,
        onClick = onClick,
        tag = tag,
        modifier = Modifier
            .clip(RoundedCornerShape(RailTheme.tileRadius))
            .background(rowBg),
        trailing = {
            if (selected) {
                RailStatusPill(
                    text = "已选",
                    tone = tone,
                    icon = "check",
                )
            } else {
                RailIcon(
                    name = "circle",
                    modifier = Modifier.size(18.dp),
                    tint = RailTheme.outlineStrong,
                )
            }
        },
    )
}
