package org.openrailfanai.app

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawing
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.windowInsetsPadding
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicText
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Rect
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.boundsInRoot
import androidx.compose.ui.layout.onGloballyPositioned
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.selected
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.role
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.animation.core.LinearEasing
import androidx.compose.animation.core.RepeatMode
import androidx.compose.animation.core.animateFloat
import androidx.compose.animation.core.infiniteRepeatable
import androidx.compose.animation.core.rememberInfiniteTransition
import androidx.compose.animation.core.tween
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.window.Dialog
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.withContext
import java.time.Instant
import java.time.LocalDate
import java.time.ZoneId

@Composable
fun HistoryScreen(
    store: ConversationStore,
    currentId: String,
    revision: Int,
    onBack: () -> Unit,
    onCreate: () -> Unit,
    onSelect: (String) -> Unit,
    onRename: (String, String) -> Unit,
    onDelete: (String) -> Unit,
    onSettings: () -> Unit,
    onHelp: () -> Unit,
    onMemory: () -> Unit = {},
    onAssistantProfile: () -> Unit = {},
    onRailCodeLookup: () -> Unit = {},
    assistantProfile: AssistantProfile = AssistantProfile(),
    baseUrl: String? = null,
    busyConversationIds: Set<String> = emptySet(),
    unreadConversationIds: Set<String> = emptySet(),
    modifier: Modifier = Modifier,
    applySystemInsets: Boolean = true,
    systemInsets: WindowInsets = WindowInsets.safeDrawing,
) {
    var query by rememberSaveable { mutableStateOf("") }
    var actionFor by remember { mutableStateOf<HistoryConversation?>(null) }
    var actionAnchor by remember { mutableStateOf(Rect.Zero) }
    var safeOrigin by remember { mutableStateOf(Offset.Zero) }
    val density = LocalDensity.current
    BackHandler(enabled = query.isNotEmpty() && actionFor == null) { query = "" }
    BackHandler(enabled = actionFor != null) { actionFor = null }
    var renameFor by remember { mutableStateOf<HistoryConversation?>(null) }
    var deleteFor by remember { mutableStateOf<HistoryConversation?>(null) }
    var renameValue by remember(renameFor) { mutableStateOf(renameFor?.title.orEmpty()) }
    val focus = LocalFocusManager.current
    val historyScrollState = rememberLazyListState()
    val fileRevision by store.fileRevision.collectAsState()
    val keyword = query.trim()
    var snapshot by remember(store) { mutableStateOf<List<HistoryConversation>?>(null) }
    var search by remember(store) { mutableStateOf<HistoryResults?>(null) }
    LaunchedEffect(store, revision, fileRevision) {
        snapshot = withContext(Dispatchers.IO) { store.history() }
    }
    LaunchedEffect(snapshot, keyword) {
        val rows = snapshot ?: return@LaunchedEffect
        search = withContext(Dispatchers.Default) { filterHistory(rows, keyword) }
    }
    LaunchedEffect(keyword) { historyScrollState.scrollToItem(0) }
    val results = search?.takeIf { it.keyword == keyword }

    val safeModifier = if (applySystemInsets) Modifier.windowInsetsPadding(systemInsets).imePadding() else Modifier
    val drawerShape = RoundedCornerShape(topEnd = 24.dp, bottomEnd = 24.dp)

    Box(modifier.fillMaxSize().testTag("history-drawer")) {
        BoxWithConstraints(
            Modifier.fillMaxSize()
                .then(safeModifier)
                .testTag("history-safe-content")
                .onGloballyPositioned { safeOrigin = it.boundsInRoot().topLeft },
        ) {
            val drawerWidth = (maxWidth * .86f).coerceAtMost(380.dp)
            Box(
                Modifier.fillMaxSize()
                    .background(RailTheme.scrim)
                    .clickable(
                        interactionSource = remember { MutableInteractionSource() },
                        indication = null,
                        onClick = onBack,
                    )
                    .semantics { contentDescription = "关闭对话侧栏" }
                    .testTag("history-drawer-scrim"),
            )

            Column(
                Modifier.width(drawerWidth)
                    .fillMaxHeight()
                    .railEntrance(fromLeft = true)
                    .clip(drawerShape)
                    .background(RailTheme.surface)
                    .sidebarSwipe(opening = false, onSwipe = onBack)
                    .pointerInput(Unit) { detectTapGestures {} }
                    .testTag("history-content")
                    .padding(horizontal = RailTheme.gutter),
            ) {
                // Header
                Row(
                    Modifier.fillMaxWidth()
                        .heightIn(min = 56.dp)
                        .testTag("history-header"),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(10.dp),
                ) {
                    Box(
                        Modifier.size(30.dp)
                            .clip(RoundedCornerShape(9.dp))
                            .background(RailTheme.accentContainer),
                        contentAlignment = Alignment.Center,
                    ) {
                        RailIcon("train-logo", Modifier.size(18.dp), RailTheme.accent)
                    }
                    BasicText(
                        "OpenRailFanAI",
                        Modifier.weight(1f).testTag("history-title"),
                        style = RailTheme.headlineStyle(RailTheme.inkPrimary).copy(fontWeight = FontWeight.Bold),
                    )
                    Box(
                        Modifier.size(44.dp)
                            .clip(CircleShape)
                            .clickable(role = Role.Button, onClick = onBack)
                            .semantics {
                                contentDescription = "关闭侧栏"
                                role = Role.Button
                            }
                            .testTag("history-back-control"),
                        contentAlignment = Alignment.Center,
                    ) {
                        RailIcon("close", Modifier.size(20.dp).testTag("history-close-control"), RailTheme.inkSecondary, "history-close-icon")
                    }
                }

                // Primary action: start a fresh conversation
                RailButton(
                    label = "新对话",
                    onClick = onCreate,
                    modifier = Modifier.fillMaxWidth().padding(bottom = 10.dp),
                    style = RailButtonStyle.PRIMARY,
                    icon = "plus",
                    tag = "history-create",
                )

                // Search bar
                val searchShape = RoundedCornerShape(RailTheme.controlRadius)
                Row(
                    Modifier.fillMaxWidth()
                        .heightIn(min = 48.dp)
                        .clip(searchShape)
                        .background(RailTheme.surfaceVariant)
                        .testTag("history-search-box")
                        .padding(start = 14.dp, end = 4.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(10.dp),
                ) {
                    RailIcon("search", Modifier.size(18.dp), RailTheme.inkTertiary, "history-search-icon")
                    BasicTextField(
                        value = query,
                        onValueChange = { query = it },
                        modifier = Modifier.weight(1f)
                            .heightIn(min = 44.dp)
                            .semantics { contentDescription = "搜索对话标题和内容" }
                            .testTag("history-search"),
                        singleLine = true,
                        keyboardOptions = KeyboardOptions(imeAction = ImeAction.Search),
                        keyboardActions = KeyboardActions(onSearch = { focus.clearFocus() }),
                        cursorBrush = SolidColor(RailTheme.accent),
                        textStyle = RailTheme.bodyStyle(RailTheme.inkPrimary).copy(lineHeight = RailTheme.bodyStyle().fontSize * 1.3f),
                        decorationBox = { inner ->
                            Box(contentAlignment = Alignment.CenterStart) {
                                if (query.isEmpty()) {
                                    BasicText(
                                        "搜索标题或内容",
                                        Modifier.testTag("history-search-placeholder"),
                                        style = RailTheme.bodyStyle(RailTheme.inkTertiary),
                                    )
                                }
                                inner()
                            }
                        },
                    )
                    if (query.isNotEmpty()) {
                        Box(
                            Modifier.size(44.dp)
                                .clip(CircleShape)
                                .clickable(role = Role.Button) { query = ""; focus.clearFocus() }
                                .semantics { contentDescription = "清空搜索" }
                                .testTag("history-search-clear"),
                            contentAlignment = Alignment.Center,
                        ) {
                            RailIcon("close", Modifier.size(17.dp), RailTheme.inkSecondary)
                        }
                    }
                }

                LazyColumn(
                    Modifier.weight(1f).fillMaxWidth().testTag("history-scroll-container"),
                    state = historyScrollState,
                    contentPadding = PaddingValues(vertical = 14.dp),
                    verticalArrangement = Arrangement.spacedBy(2.dp),
                ) {
                    if (keyword.isEmpty()) {
                        item("shortcuts") {
                            HistoryShortcuts(assistantProfile, baseUrl, onAssistantProfile, onMemory, onRailCodeLookup)
                            RailDivider(Modifier.padding(vertical = 12.dp))
                        }
                    }
                    item("heading") {
                        BasicText(
                            when {
                                keyword.isEmpty() -> "最近对话"
                                results == null -> "正在搜索…"
                                else -> "搜索结果 · ${results.count}"
                            },
                            Modifier.padding(start = 8.dp, bottom = 4.dp)
                                .semantics { heading(); liveRegion = LiveRegionMode.Polite }
                                .testTag("history-results-heading"),
                            style = RailTheme.overlineStyle(RailTheme.inkSecondary),
                        )
                    }
                    results?.groups?.forEach { (label, matches) ->
                        item("group:$label") {
                            Box(Modifier.fillMaxWidth().testTag(
                                when (label) {
                                    "今天" -> "history-today-group"
                                    "昨天" -> "history-yesterday-group"
                                    "其他日期" -> "history-other-date-group"
                                    else -> "history-earlier-group"
                                },
                            )) {
                                BasicText(
                                    label,
                                    Modifier.padding(start = 8.dp, top = 8.dp, bottom = 4.dp)
                                        .semantics { heading() }
                                        .testTag("history-group-$label"),
                                    style = RailTheme.captionStyle(RailTheme.inkSecondary).copy(fontWeight = FontWeight.Medium),
                                )
                            }
                        }
                        items(matches, key = { "conversation:${it.row.id}" }, contentType = { "conversation" }) { match ->
                            val id = match.row.id
                            HistoryRow(
                                match = match,
                                keyword = keyword,
                                isCurrent = id == currentId,
                                isBusy = id in busyConversationIds,
                                isUnread = id in unreadConversationIds && id != currentId && id !in busyConversationIds,
                                onSelect = { onSelect(id) },
                                onMore = { anchor ->
                                    actionAnchor = anchor
                                    actionFor = match.row
                                },
                            )
                        }
                    }
                    if (results?.count == 0) {
                        item("empty") {
                            BasicText(
                                if (keyword.isEmpty()) "还没有对话" else "没有匹配的对话",
                                Modifier.padding(horizontal = 8.dp, vertical = 12.dp)
                                    .testTag("history-empty"),
                                style = RailTheme.cardBodyStyle(RailTheme.inkSecondary),
                            )
                        }
                    }
                }

                // Fixed bottom settings & help bar
                RailDivider(Modifier.testTag("history-footer-divider"))
                Row(
                    Modifier.fillMaxWidth()
                        .heightIn(min = 60.dp)
                        .padding(vertical = 6.dp)
                        .testTag("history-fixed-bottom-links"),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    Row(
                        Modifier.weight(1f)
                            .heightIn(min = 48.dp)
                            .clip(RoundedCornerShape(14.dp))
                            .clickable(role = Role.Button, onClick = onSettings)
                            .padding(horizontal = 8.dp)
                            .testTag("history-settings-hit-target"),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(10.dp),
                    ) {
                        RailRowGlyph("settings")
                        BasicText(
                            "设置",
                            Modifier.testTag("history-settings-label"),
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                            style = RailTheme.labelStyle(RailTheme.inkPrimary).copy(fontWeight = FontWeight.Medium),
                        )
                    }
                    Row(
                        Modifier.heightIn(min = 48.dp)
                            .clip(RoundedCornerShape(14.dp))
                            .clickable(role = Role.Button, onClick = onHelp)
                            .padding(horizontal = 10.dp)
                            .testTag("history-help-hit-target"),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(6.dp),
                    ) {
                        RailIcon("help", Modifier.size(18.dp), RailTheme.inkTertiary, "history-help-icon")
                        BasicText(
                            "帮助",
                            Modifier.testTag("history-help-label"),
                            style = RailTheme.labelStyle(RailTheme.inkSecondary),
                        )
                    }
                }
            }

            // Contextual row menu
            actionFor?.let { conversation ->
                val menuWidth = 216.dp.coerceAtMost(drawerWidth - 32.dp)
                val menuHeight = 113.dp
                val anchorLeft = with(density) { (actionAnchor.right - safeOrigin.x).toDp() }
                val anchorTop = with(density) { (actionAnchor.top - safeOrigin.y).toDp() }
                val anchorBottom = with(density) { (actionAnchor.bottom - safeOrigin.y).toDp() }
                val menuX = (anchorLeft - menuWidth).coerceIn(16.dp, (drawerWidth - menuWidth - 16.dp).coerceAtLeast(16.dp))
                val preferredY = if (anchorTop >= menuHeight + 8.dp) anchorTop - menuHeight - 8.dp else anchorBottom + 8.dp
                val menuY = preferredY.coerceIn(8.dp, (maxHeight - menuHeight - 8.dp).coerceAtLeast(8.dp))
                val menuShape = RoundedCornerShape(16.dp)

                Box(
                    Modifier.fillMaxSize()
                        .clickable(
                            interactionSource = remember { MutableInteractionSource() },
                            indication = null,
                            onClick = { actionFor = null },
                        )
                        .testTag("history-actions-dismiss"),
                )
                Column(
                    Modifier.offset(menuX, menuY)
                        .width(menuWidth)
                        .railEntrance()
                        .railElevation(menuShape, level = 2)
                        .clip(menuShape)
                        .background(RailTheme.surfaceRaised)
                        .pointerInput(Unit) { detectTapGestures {} }
                        .testTag("history-actions-panel")
                        .padding(vertical = 6.dp),
                ) {
                    HistoryMenuItem("重命名", "edit", "history-rename-menu") {
                        actionFor = null
                        renameFor = conversation
                    }
                    RailDivider(inset = 16.dp)
                    HistoryMenuItem("删除对话", "trash", "history-delete-menu", danger = true) {
                        actionFor = null
                        deleteFor = conversation
                    }
                }
            }
        }
    }

    renameFor?.let { conversation ->
        val dialogShape = RoundedCornerShape(RailTheme.cardRadius)
        Dialog(onDismissRequest = { renameFor = null }) {
            Column(
                Modifier.fillMaxWidth()
                    .railElevation(dialogShape, level = 3)
                    .clip(dialogShape)
                    .background(RailTheme.surfaceRaised)
                    .padding(20.dp),
                verticalArrangement = Arrangement.spacedBy(14.dp),
            ) {
                BasicText("重命名对话", style = RailTheme.headlineStyle(RailTheme.inkPrimary))
                RailTextField(
                    value = renameValue,
                    onValueChange = { renameValue = it },
                    placeholder = "输入对话标题",
                    leadingIcon = null,
                    tag = "history-rename",
                )
                Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                    RailButton(
                        label = "取消",
                        onClick = { renameFor = null },
                        modifier = Modifier.weight(1f),
                        style = RailButtonStyle.TONAL,
                        compact = true,
                    )
                    RailButton(
                        label = "保存",
                        onClick = {
                            onRename(conversation.id, renameValue)
                            renameFor = null
                        },
                        modifier = Modifier.weight(1f),
                        style = RailButtonStyle.PRIMARY,
                        compact = true,
                    )
                }
            }
        }
    }

    deleteFor?.let { conversation ->
        val dialogShape = RoundedCornerShape(RailTheme.cardRadius)
        Dialog(onDismissRequest = { deleteFor = null }) {
            Column(
                Modifier.fillMaxWidth()
                    .railElevation(dialogShape, level = 3)
                    .clip(dialogShape)
                    .background(RailTheme.surfaceRaised)
                    .padding(20.dp),
                verticalArrangement = Arrangement.spacedBy(14.dp),
            ) {
                BasicText("删除对话", style = RailTheme.headlineStyle(RailTheme.inkPrimary))
                BasicText(
                    "确定删除「${conversation.title}」？对话无法恢复，仅由本对话形成的自动记忆也会撤回。",
                    style = RailTheme.cardBodyStyle(RailTheme.inkSecondary),
                )
                Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                    RailButton(
                        label = "取消",
                        onClick = { deleteFor = null },
                        modifier = Modifier.weight(1f),
                        style = RailButtonStyle.TONAL,
                        compact = true,
                    )
                    RailButton(
                        label = "删除对话",
                        onClick = {
                            onDelete(conversation.id)
                            deleteFor = null
                        },
                        modifier = Modifier.weight(1f),
                        style = RailButtonStyle.DANGER,
                        compact = true,
                        tag = "history-delete-confirm",
                    )
                }
            }
        }
    }
}

private data class HistoryMatch(val row: HistoryConversation, val excerpt: String?)

private data class HistoryResults(
    val keyword: String,
    val count: Int,
    val groups: Map<String, List<HistoryMatch>>,
)

private suspend fun filterHistory(rows: List<HistoryConversation>, keyword: String): HistoryResults {
    val today = LocalDate.now()
    val yesterday = today.minusDays(1)
    val groups = linkedMapOf<String, MutableList<HistoryMatch>>()
    var count = 0
    val context = currentCoroutineContext()
    for (row in rows) {
        context.ensureActive()
        var excerpt: String? = null
        if (keyword.isNotEmpty() && !row.title.contains(keyword, ignoreCase = true)) {
            for (text in row.texts.asReversed()) {
                context.ensureActive()
                val at = text.indexOf(keyword, ignoreCase = true)
                if (at < 0) continue
                var start = (at - 10).coerceAtLeast(0)
                var end = (at + keyword.length + 40).coerceAtMost(text.length)
                if (start > 0 && text[start].isLowSurrogate()) start--
                if (end < text.length && text[end].isLowSurrogate()) end++
                excerpt = (if (start > 0) "…" else "") + text.substring(start, end)
                    .replace('\n', ' ').replace('\r', ' ').trim() + if (end < text.length) "…" else ""
                break
            }
            if (excerpt == null) continue
        }
        val date = localDate(row.updatedAt)
        val label = when {
            date.isAfter(today) -> "其他日期"
            date == today -> "今天"
            date == yesterday -> "昨天"
            else -> "更早"
        }
        groups.getOrPut(label) { mutableListOf() }.add(HistoryMatch(row, excerpt))
        count++
    }
    return HistoryResults(keyword, count, groups)
}

private fun historyText(text: String, keyword: String) = buildAnnotatedString {
    append(text)
    if (keyword.isNotEmpty()) {
        val start = text.indexOf(keyword, ignoreCase = true)
        if (start >= 0) addStyle(
            SpanStyle(color = RailTheme.accentStrong, fontWeight = FontWeight.SemiBold),
            start, start + keyword.length,
        )
    }
}

@Composable
private fun HistoryRow(
    match: HistoryMatch,
    keyword: String,
    isCurrent: Boolean,
    isBusy: Boolean,
    isUnread: Boolean,
    onSelect: () -> Unit,
    onMore: (Rect) -> Unit,
) {
    val conversation = match.row
    val rowShape = RoundedCornerShape(14.dp)
    var anchor by remember(conversation.id) { mutableStateOf(Rect.Zero) }
    Row(
        Modifier.fillMaxWidth()
            .heightIn(min = 48.dp)
            .clip(rowShape)
            .background(if (isCurrent) RailTheme.accentContainer else Color.Transparent)
            .testTag("history-row-${conversation.id}"),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Row(
            Modifier.weight(1f)
                .heightIn(min = 48.dp)
                .clip(rowShape)
                .clickable(role = Role.Button, onClick = onSelect)
                .semantics {
                    selected = isCurrent
                    if (isBusy) stateDescription = "正在回答"
                    else if (isUnread) stateDescription = "有未读回复"
                }
                .padding(start = 12.dp, end = 6.dp, top = 8.dp, bottom = 8.dp)
                .testTag("history-select-${conversation.id}"),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                BasicText(
                    historyText(conversation.title, keyword),
                    Modifier.testTag("history-title-${conversation.id}"),
                    style = RailTheme.bodyStyle(
                        if (isCurrent) RailTheme.accentOnContainer else RailTheme.inkPrimary,
                    ).copy(
                        fontWeight = if (isCurrent || isUnread) FontWeight.SemiBold else FontWeight.Normal,
                        lineHeight = RailTheme.bodyStyle().fontSize * 1.3f,
                    ),
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
                match.excerpt?.let { excerpt ->
                    BasicText(
                        historyText(excerpt, keyword),
                        Modifier.testTag("history-excerpt-${conversation.id}"),
                        style = RailTheme.captionStyle(RailTheme.inkSecondary),
                        maxLines = 2,
                        overflow = TextOverflow.Ellipsis,
                    )
                }
            }
            if (isBusy) {
                HistoryBusySpinner(
                    tint = if (isCurrent) RailTheme.accentOnContainer else RailTheme.accent,
                    tag = "history-busy-${conversation.id}",
                )
            } else if (isUnread) {
                Box(
                    Modifier.size(8.dp).clip(CircleShape).background(RailTheme.accent)
                        .testTag("history-unread-${conversation.id}"),
                )
            }
        }
        Box(
            Modifier.size(44.dp)
                .clip(CircleShape)
                .onGloballyPositioned { anchor = it.boundsInRoot() }
                .clickable(role = Role.Button) { onMore(anchor) }
                .semantics { contentDescription = "${conversation.title}，更多操作" }
                .testTag("history-more-${conversation.id}"),
            contentAlignment = Alignment.Center,
        ) {
            HistoryMoreIcon(
                Modifier.size(18.dp).testTag("history-more-icon-${conversation.id}"),
                tint = if (isCurrent) RailTheme.accentOnContainer else RailTheme.inkTertiary,
            )
        }
    }
}

@Composable
private fun HistoryShortcuts(
    assistantProfile: AssistantProfile,
    baseUrl: String?,
    onAssistantProfile: () -> Unit,
    onMemory: () -> Unit,
    onRailCodeLookup: () -> Unit,
) {
    // Quick shortcuts
    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
        Row(
            Modifier.fillMaxWidth()
                .heightIn(min = 52.dp)
                .clip(RoundedCornerShape(14.dp))
                .clickable(role = Role.Button, onClick = onAssistantProfile)
                .semantics {
                    contentDescription = "助手与人格"
                    role = Role.Button
                }
                .testTag("sidebar-assistant-profile")
                .padding(horizontal = 8.dp, vertical = 6.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            AssistantAvatarImage(
                avatar = assistantProfile.avatar,
                baseUrl = baseUrl,
                size = 34.dp,
                revision = assistantProfile.revision,
            )
            Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(1.dp)) {
                BasicText(
                    assistantProfile.name,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    style = RailTheme.bodyStyle(RailTheme.inkPrimary).copy(fontWeight = FontWeight.Medium),
                )
                BasicText(
                    "名字、头像与人格",
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    style = RailTheme.captionStyle(),
                )
            }
            RailIcon("chevron", Modifier.size(16.dp), RailTheme.inkTertiary)
        }

        Row(
            Modifier.fillMaxWidth()
                .heightIn(min = 50.dp)
                .clip(RoundedCornerShape(14.dp))
                .clickable(role = Role.Button, onClick = onMemory)
                .semantics {
                    contentDescription = "个人记忆"
                    role = Role.Button
                }
                .testTag("sidebar-memory")
                .padding(horizontal = 8.dp, vertical = 6.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            RailRowGlyph("memory")
            BasicText(
                "记忆",
                Modifier.weight(1f),
                style = RailTheme.bodyStyle(RailTheme.inkPrimary).copy(fontWeight = FontWeight.Medium),
            )
            RailIcon("chevron", Modifier.size(16.dp), RailTheme.inkTertiary)
        }

        Row(
            Modifier.fillMaxWidth()
                .heightIn(min = 50.dp)
                .clip(RoundedCornerShape(14.dp))
                .clickable(role = Role.Button, onClick = onRailCodeLookup)
                .semantics {
                    contentDescription = "新旧车次互查"
                    role = Role.Button
                }
                .testTag("sidebar-rail-code-lookup")
                .padding(horizontal = 8.dp, vertical = 6.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            RailRowGlyph("repeat")
            BasicText(
                "新旧车次互查",
                Modifier.weight(1f),
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
                style = RailTheme.bodyStyle(RailTheme.inkPrimary).copy(fontWeight = FontWeight.Medium),
            )
            RailStatusPill("CR 2026", tone = RailTone.NEUTRAL)
        }
    }
}

@Composable
private fun HistoryBusySpinner(tint: Color, tag: String) {
    val transition = rememberInfiniteTransition(label = "history-busy-spin")
    val angle by transition.animateFloat(
        initialValue = 0f,
        targetValue = 360f,
        animationSpec = infiniteRepeatable(
            animation = tween(durationMillis = 900, easing = LinearEasing),
            repeatMode = RepeatMode.Restart,
        ),
        label = "history-busy-angle",
    )
    RailIcon(
        name = "loader",
        modifier = Modifier
            .size(16.dp)
            .graphicsLayer { rotationZ = angle }
            .testTag(tag),
        tint = tint,
    )
}

@Composable
private fun HistoryMoreIcon(modifier: Modifier = Modifier, tint: Color = RailTheme.inkTertiary) {
    RailIcon("more", modifier, tint)
}

@Composable
private fun HistoryMenuItem(text: String, icon: String, tag: String, danger: Boolean = false, onClick: () -> Unit) {
    val contentColor = if (danger) RailTheme.danger else RailTheme.inkPrimary
    Row(
        Modifier.fillMaxWidth()
            .heightIn(min = 48.dp)
            .clip(RoundedCornerShape(10.dp))
            .clickable(role = Role.Button, onClick = onClick)
            .testTag(tag)
            .padding(horizontal = 16.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        RailIcon(icon, Modifier.size(18.dp), contentColor, "icon-$icon")
        BasicText(
            text,
            Modifier.testTag("$tag-label"),
            style = RailTheme.bodyStyle(contentColor).copy(fontWeight = FontWeight.Medium),
        )
    }
}

private fun localDate(millis: Long): LocalDate = Instant.ofEpochMilli(millis).atZone(ZoneId.systemDefault()).toLocalDate()
