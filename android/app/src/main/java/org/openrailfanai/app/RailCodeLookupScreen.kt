package org.openrailfanai.app

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawing
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.windowInsetsPadding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicText
import androidx.compose.foundation.verticalScroll
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

private val SAMPLE_RAIL_CODES = listOf("K285", "V25", "T109", "1461", "Z61", "Y701")

@Composable
fun RailCodeLookupScreen(
    baseUrl: String?,
    onBack: () -> Unit,
    onAskSchedule: (String) -> Unit,
    onAskTicket: (String) -> Unit,
    modifier: Modifier = Modifier,
    initialQuery: String = "",
) {
    val cleanBaseUrl = remember(baseUrl) {
        baseUrl?.trim()?.trimEnd('/')?.takeIf(String::isNotBlank)
    }
    val repository = remember(cleanBaseUrl) {
        cleanBaseUrl?.let(::RailCodeRepository)
    }

    val scope = rememberCoroutineScope()
    var query by remember(initialQuery) { mutableStateOf(initialQuery) }
    var loading by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }
    var response by remember { mutableStateOf<RailCodeLookupResponse?>(null) }
    var status by remember { mutableStateOf<RailCodeStatusResponse?>(null) }
    var syncing by remember { mutableStateOf(false) }
    var syncNotice by remember { mutableStateOf<String?>(null) }
    var syncError by remember { mutableStateOf<String?>(null) }
    var refreshNonce by remember { mutableIntStateOf(0) }

    LaunchedEffect(repository, refreshNonce) {
        if (repository == null) {
            status = null
            return@LaunchedEffect
        }
        status = withContext(Dispatchers.IO) { repository.status() }
    }

    LaunchedEffect(query, repository, refreshNonce) {
        val trimmed = query.trim()
        if (trimmed.isEmpty()) {
            loading = false
            error = null
            response = null
            return@LaunchedEffect
        }
        if (repository == null) {
            loading = false
            response = null
            error = "未配置服务地址，请先在设置中完成连接配置"
            return@LaunchedEffect
        }
        delay(220L)
        loading = true
        error = null
        try {
            response = withContext(Dispatchers.IO) { repository.lookup(trimmed) }
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            response = null
            error = e.message?.takeIf(String::isNotBlank) ?: "新旧车次互查暂时不可用，请稍后重试"
        } finally {
            loading = false
        }
    }

    Column(
        modifier = modifier
            .fillMaxSize()
            .background(RailTheme.canvas)
            .windowInsetsPadding(WindowInsets.safeDrawing)
            .imePadding()
            .testTag("rail-code-lookup-screen"),
    ) {
        RailTopBar(
            title = "新旧车次互查",
            subtitle = "CR 2026 改号对照",
            onBack = onBack,
            modifier = Modifier.padding(horizontal = 8.dp),
            actions = {
                RailButton(
                    label = if (syncing) "同步中…" else "同步12306",
                    onClick = {
                        val repo = repository ?: return@RailButton
                        if (syncing) return@RailButton
                        scope.launch {
                            syncing = true
                            syncNotice = null
                            syncError = null
                            try {
                                val res = withContext(Dispatchers.IO) { repo.syncLive() }
                                syncNotice = "已同步 12306 官方表（${res.recordCount} 条，${res.aliasCount} 条改号）"
                                refreshNonce += 1
                            } catch (e: CancellationException) {
                                throw e
                            } catch (e: Exception) {
                                syncError = e.message?.takeIf(String::isNotBlank) ?: "同步 12306 失败，请检查网络"
                            } finally {
                                syncing = false
                            }
                        }
                    },
                    style = RailButtonStyle.TONAL,
                    icon = if (syncing) "loader" else "refresh",
                    compact = true,
                    enabled = repository != null && !syncing,
                    tag = "rail-code-sync-12306-button",
                )
            },
        )

        syncNotice?.let { msg ->
            RailCard(
                modifier = Modifier.padding(horizontal = RailTheme.gutter, vertical = 4.dp),
                contentPadding = PaddingValues(horizontal = 12.dp, vertical = 8.dp),
            ) {
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    RailIcon("check", Modifier.size(16.dp), RailTheme.positive)
                    BasicText(msg, style = RailTheme.captionStyle(RailTheme.positive), modifier = Modifier.weight(1f))
                }
            }
        }
        syncError?.let { msg ->
            RailCard(
                modifier = Modifier.padding(horizontal = RailTheme.gutter, vertical = 4.dp),
                contentPadding = PaddingValues(horizontal = 12.dp, vertical = 8.dp),
            ) {
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    RailIcon("alert", Modifier.size(16.dp), RailTheme.danger)
                    BasicText(msg, style = RailTheme.captionStyle(RailTheme.danger), modifier = Modifier.weight(1f))
                }
            }
        }

        // Prominent search field
        RailTextField(
            value = query,
            onValueChange = { query = it },
            placeholder = "输入旧号或新号，如 K285、V25、T109、Z61",
            leadingIcon = "search",
            tag = "rail-code-search-input",
            modifier = Modifier.padding(horizontal = RailTheme.gutter, vertical = 6.dp),
            trailing = if (query.isNotEmpty()) {
                {
                    RailIconButton(
                        icon = "close",
                        contentDescription = "清空输入",
                        onClick = { query = "" },
                        tint = RailTheme.inkSecondary,
                        size = 44.dp,
                        iconSize = 16.dp,
                    )
                }
            } else {
                null
            },
        )

        // Main scrollable content
        Column(
            modifier = Modifier
                .weight(1f)
                .fillMaxWidth()
                .verticalScroll(rememberScrollState())
                .padding(horizontal = RailTheme.gutter, vertical = 12.dp),
            verticalArrangement = Arrangement.spacedBy(RailTheme.space3),
        ) {
            if (query.isBlank()) {
                SampleCodeGrid(onSelect = { query = it })
            } else if (loading) {
                RailCard(contentPadding = PaddingValues(RailTheme.space4)) {
                    Row(
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(10.dp),
                    ) {
                        RailIcon("loader", Modifier.size(18.dp), RailTheme.accent)
                        BasicText(
                            text = "正在查询「${query.trim()}」…",
                            style = RailTheme.cardBodyStyle(RailTheme.inkSecondary),
                        )
                    }
                }
            } else if (error != null) {
                RailCard(contentPadding = PaddingValues(RailTheme.space2)) {
                    RailEmptyState(
                        icon = "warning",
                        title = "暂时无法查询",
                        body = error.orEmpty(),
                        tone = RailTone.DANGER,
                    )
                }
            } else if (response != null) {
                val res = response!!
                res.parsed?.let { parsed ->
                    ParsedCodeSummaryCard(parsed = parsed, serviceDate = res.serviceDate)
                }

                if (res.ambiguous) {
                    RailCard(
                        color = RailTheme.warningContainer,
                        elevation = 0,
                        shape = RoundedCornerShape(RailTheme.controlRadius),
                        contentPadding = PaddingValues(horizontal = 14.dp, vertical = 12.dp),
                    ) {
                        Row(
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.spacedBy(8.dp),
                        ) {
                            RailIcon(
                                name = "warning",
                                modifier = Modifier.size(16.dp),
                                tint = RailTheme.warning,
                            )
                            BasicText(
                                text = "该车次存在新旧重号，请按始发终到区间核对",
                                style = RailTheme.captionStyle(RailTheme.warning).copy(fontWeight = FontWeight.Medium),
                            )
                        }
                    }
                }

                if (res.exactMatches.isNotEmpty()) {
                    RailSectionHeader(title = "精确匹配（${res.exactMatches.size}）")
                    res.exactMatches.forEach { item ->
                        LookupMatchCard(
                            item = item,
                            onAskSchedule = onAskSchedule,
                            onAskTicket = onAskTicket,
                        )
                    }
                }

                if (res.relatedMatches.isNotEmpty()) {
                    RailSectionHeader(title = "相关车次（${res.relatedMatches.size}）")
                    res.relatedMatches.forEach { item ->
                        LookupMatchCard(
                            item = item,
                            onAskSchedule = onAskSchedule,
                            onAskTicket = onAskTicket,
                        )
                    }
                }

                if (res.exactMatches.isEmpty() && res.relatedMatches.isEmpty()) {
                    RailCard(contentPadding = PaddingValues(RailTheme.space2)) {
                        RailEmptyState(
                            icon = "compare",
                            title = "未找到改号记录",
                            body = res.note?.takeIf(String::isNotBlank)
                                ?: "未查到「${res.query.ifBlank { query.trim() }}」的新旧车次改号记录",
                            tone = RailTone.NEUTRAL,
                        )
                    }
                } else if (!res.note.isNullOrBlank()) {
                    BasicText(
                        text = res.note,
                        style = RailTheme.captionStyle(RailTheme.inkSecondary),
                    )
                }
            }
        }

        // Subtle footer with alias table revision/count
        status?.let { st ->
            val footerParts = buildList {
                if (st.aliasRevision.isNotBlank()) add("版本 ${st.aliasRevision}")
                if (st.aliasCount > 0) add("收录 ${st.aliasCount} 条对照")
                if (st.unchangedCount > 0) add("${st.unchangedCount} 条未改号")
            }
            if (footerParts.isNotEmpty()) {
                Box(
                    modifier = Modifier
                        .fillMaxWidth()
                        .padding(horizontal = RailTheme.gutter, vertical = 10.dp),
                    contentAlignment = Alignment.Center,
                ) {
                    BasicText(
                        text = footerParts.joinToString(" · "),
                        style = RailTheme.tabularStyle(RailTheme.inkTertiary, sizeSp = 12f, weight = FontWeight.Normal),
                    )
                }
            }
        }
    }
}

@Composable
private fun SampleCodeGrid(onSelect: (String) -> Unit) {
    Column(
        modifier = Modifier.fillMaxWidth(),
        verticalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        RailSectionHeader(title = "常见示例")
        SAMPLE_RAIL_CODES.chunked(3).forEach { rowItems ->
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                rowItems.forEach { sample ->
                    RailCard(
                        modifier = Modifier
                            .weight(1f)
                            .heightIn(min = 48.dp),
                        shape = RoundedCornerShape(RailTheme.controlRadius),
                        contentPadding = PaddingValues(horizontal = 12.dp, vertical = 12.dp),
                        onClick = { onSelect(sample) },
                    ) {
                        Box(
                            modifier = Modifier.fillMaxWidth(),
                            contentAlignment = Alignment.Center,
                        ) {
                            BasicText(
                                text = sample,
                                style = RailTheme.tabularStyle(RailTheme.inkPrimary, sizeSp = 15f, weight = FontWeight.SemiBold),
                            )
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun ParsedCodeSummaryCard(
    parsed: RailCodeParsed,
    serviceDate: String?,
) {
    val code = parsed.code?.takeIf(String::isNotBlank) ?: return
    RailCard(
        contentPadding = PaddingValues(horizontal = 16.dp, vertical = 12.dp),
    ) {
        Row(
            modifier = Modifier.fillMaxWidth(),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.SpaceBetween,
        ) {
            TrainTierBadge(
                trainCode = code,
                trainMeta = TrainMeta(
                    code = code,
                    prefix = parsed.prefix,
                    tier = parsed.tier,
                    tierLabel = parsed.tierLabel,
                    isEmu = parsed.isEmu,
                ),
            )
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                parsed.isEmu?.let { isEmu ->
                    RailStatusPill(
                        text = if (isEmu) "动车组" else "普速/非动车",
                        tone = if (isEmu) RailTone.INFO else RailTone.NEUTRAL,
                    )
                }
                serviceDate?.takeIf(String::isNotBlank)?.let { date ->
                    BasicText(
                        text = date,
                        style = RailTheme.tabularStyle(RailTheme.inkTertiary, sizeSp = 12f, weight = FontWeight.Normal),
                    )
                }
            }
        }
    }
}

@Composable
private fun LookupMatchCard(
    item: RailCodeAliasItem,
    onAskSchedule: (String) -> Unit,
    onAskTicket: (String) -> Unit,
) {
    val (tierBg, tierFg) = RailTheme.tierColors(item.newTier, item.newCode)

    RailCard(
        contentPadding = PaddingValues(RailTheme.space4),
    ) {
        Column(
            modifier = Modifier.fillMaxWidth(),
            verticalArrangement = Arrangement.spacedBy(RailTheme.space3),
        ) {
            // Hero code transition: old -> new with arrow-right icon + tier pill
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                Box(
                    modifier = Modifier
                        .clip(RoundedCornerShape(10.dp))
                        .background(RailTheme.surfaceVariant)
                        .padding(horizontal = 12.dp, vertical = 6.dp),
                ) {
                    BasicText(
                        text = item.oldCode,
                        style = RailTheme.tabularStyle(RailTheme.inkSecondary, sizeSp = 19f, weight = FontWeight.Bold),
                    )
                }

                RailIcon(
                    name = "arrow-right",
                    modifier = Modifier.size(18.dp),
                    tint = RailTheme.inkTertiary,
                )

                Row(
                    modifier = Modifier
                        .clip(RoundedCornerShape(10.dp))
                        .background(tierBg)
                        .padding(start = 10.dp, end = 12.dp, top = 6.dp, bottom = 6.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    Box(
                        Modifier
                            .size(width = 3.5.dp, height = 16.dp)
                            .clip(RoundedCornerShape(2.dp))
                            .background(tierFg),
                    )
                    BasicText(
                        text = item.newCode,
                        style = RailTheme.tabularStyle(tierFg, sizeSp = 20f, weight = FontWeight.Bold),
                    )
                }

                Spacer(Modifier.weight(1f))

                item.newTierLabel?.takeIf(String::isNotBlank)?.let { label ->
                    RailStatusPill(
                        text = label,
                        tone = RailTone.NEUTRAL,
                    )
                }
            }

            // Route line & effective date
            val route = formatAliasRoute(item.origin, item.destination)
            val effective = item.effectiveDate?.takeIf(String::isNotBlank)
            if (route != null || effective != null) {
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    if (route != null) {
                        RailIcon("route", Modifier.size(15.dp), RailTheme.inkTertiary)
                        BasicText(
                            text = route,
                            modifier = Modifier.weight(1f),
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                            style = RailTheme.cardBodyStyle(RailTheme.inkPrimary).copy(fontWeight = FontWeight.Medium),
                        )
                    } else {
                        Spacer(Modifier.weight(1f).height(1.dp))
                    }
                    if (effective != null) {
                        BasicText(
                            text = "生效 $effective",
                            style = RailTheme.tabularStyle(RailTheme.inkTertiary, sizeSp = 12f, weight = FontWeight.Normal),
                        )
                    }
                }
            }

            // Actions
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                RailButton(
                    label = "去问时刻",
                    onClick = { onAskSchedule("${item.newCode} 今天时刻表") },
                    modifier = Modifier.weight(1f),
                    style = RailButtonStyle.TONAL,
                    icon = "clock",
                    compact = true,
                )
                RailButton(
                    label = "去问余票",
                    onClick = {
                        val origin = item.origin?.trim().orEmpty()
                        val dest = item.destination?.trim().orEmpty()
                        val prompt = if (origin.isNotEmpty() && dest.isNotEmpty()) {
                            "${origin}到${dest} ${item.newCode} 明天余票"
                        } else {
                            "${item.newCode} 明天余票"
                        }
                        onAskTicket(prompt)
                    },
                    modifier = Modifier.weight(1f),
                    style = RailButtonStyle.OUTLINE,
                    icon = "ticket",
                    compact = true,
                )
            }
        }
    }
}
