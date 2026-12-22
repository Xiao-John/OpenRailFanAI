package org.openrailfanai.app

import androidx.compose.ui.draw.clip

import androidx.compose.animation.animateContentSize
import androidx.compose.animation.animateColorAsState
import androidx.compose.animation.core.tween
import androidx.compose.foundation.gestures.scrollBy
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.requiredSize
import androidx.compose.foundation.layout.safeDrawing
import androidx.compose.foundation.layout.windowInsetsPadding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.selection.toggleable
import androidx.compose.foundation.text.BasicText
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.runtime.getValue
import androidx.compose.runtime.snapshotFlow
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.withFrameNanos
import androidx.compose.ui.Modifier
import androidx.compose.ui.layout.layout
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.role
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.style.TextOverflow
import androidx.activity.compose.BackHandler
import androidx.compose.ui.focus.onFocusChanged
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.platform.LocalSoftwareKeyboardController
import androidx.compose.ui.unit.dp
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.sp
import org.json.JSONObject
import kotlinx.coroutines.flow.collect
import kotlinx.coroutines.launch
import java.time.LocalDate

private data class UserMessageEdit(val index: Int, val draft: String, val snapshot: List<StoredMessage>)

@Composable
private fun UserMessageEditor(
    edit: UserMessageEdit,
    messages: List<StoredMessage>,
    busy: Boolean,
    onEdit: (UserMessageEdit?) -> Unit,
    onSend: ((Int, String, List<StoredMessage>) -> Boolean)?,
    onCopy: (String) -> Unit,
) {
    val original = edit.snapshot[edit.index]
    val sameTarget = remember(original, messages) { original.sameMessage(messages.getOrNull(edit.index)) }
    val conflict = remember(edit.snapshot, messages) {
        edit.snapshot.size != messages.size || edit.snapshot.indices.any { !edit.snapshot[it].sameMessage(messages[it]) }
    }
    val focus = remember { FocusRequester() }
    LaunchedEffect(Unit) { runCatching { focus.requestFocus() } }
    Column(
        Modifier.fillMaxWidth().padding(top = 8.dp, start = 20.dp, end = 40.dp)
            .clip(RoundedCornerShape(18.dp)).background(RailTheme.surface)
            .border(1.5.dp, RailTheme.accent, RoundedCornerShape(18.dp))
            .padding(12.dp).testTag("edit-user-message-inline"),
        verticalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        BasicTextField(
            value = edit.draft,
            onValueChange = { onEdit(edit.copy(draft = it)) },
            modifier = Modifier.fillMaxWidth().heightIn(min = 44.dp, max = 200.dp)
                .focusRequester(focus).testTag("edit-user-message-input"),
            textStyle = RailTheme.bodyStyle(RailTheme.inkPrimary),
            cursorBrush = SolidColor(RailTheme.accent),
            maxLines = 8,
        )
        if (conflict) {
            BasicText(
                if (sameTarget) "对话已更新。继续修改后发送将替换这条提问及后续消息。"
                else "原提问已变更，修改内容已保留。可复制后重新选择提问。",
                Modifier.testTag("edit-user-message-conflict"),
                style = RailTheme.captionStyle(RailTheme.inkSecondary),
            )
        }
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.End,
            verticalAlignment = androidx.compose.ui.Alignment.CenterVertically) {
            RailButton("取消", { onEdit(null) }, style = RailButtonStyle.GHOST, compact = true)
            Spacer(Modifier.width(8.dp))
            when {
                !sameTarget -> RailButton("复制修改", { onCopy(edit.draft) }, compact = true, tag = "edit-user-copy")
                conflict -> RailButton("继续修改", { onEdit(edit.copy(snapshot = messages.toList())) },
                    compact = true, enabled = !busy, tag = "edit-user-reload")
                else -> RailButton(
                    label = "发送",
                    onClick = {
                        val clean = edit.draft.trim()
                        if (clean.isNotEmpty() && onSend?.invoke(edit.index, clean, edit.snapshot) == true) onEdit(null)
                    },
                    icon = "send", compact = true, enabled = !busy && edit.draft.isNotBlank(),
                    tag = "edit-user-send",
                )
            }
        }
    }
}

/** The production Main chat page. Instrumentation fixtures call this same screen and its real children. */
@OptIn(ExperimentalLayoutApi::class)
@Composable
internal fun MainChatScreen(
    status: String,
    connected: Boolean,
    chatState: ChatUiState,
    messages: List<StoredMessage>,
    input: String,
    onInputChange: (String) -> Unit,
    onOpenHistory: () -> Unit,
    onRailCodeLookup: (() -> Unit)? = null,
    onNewConversation: () -> Unit,
    onSubmit: () -> Unit,
    onStop: () -> Unit,
    onReadingChange: (Boolean) -> Unit,
    onAction: (JSONObject, String, Boolean) -> Unit,
    onRetry: () -> Unit,
    onSettings: (String?) -> Unit,
    onCopy: (String) -> Unit = {},
    onRegenerate: (String) -> Unit = {},
    onRegenerateMessage: ((StoredMessage) -> Unit)? = null,
    onEditUserMessage: ((Int, String, List<StoredMessage>) -> Boolean)? = null,
    onShare: (String) -> Unit = {},
    onRetryQuery: (String) -> Unit = { onRetry() },
    onFollowup: (String) -> Unit = {},
    datePicker: ((LocalDate, (LocalDate) -> Unit) -> Unit)? = null,
    modifier: Modifier = Modifier,
    applySystemInsets: Boolean = true,
    systemInsets: WindowInsets = WindowInsets.safeDrawing,
    onScrollDiagnostics: ((Int, Int, Int, Int, List<Int>) -> Unit)? = null,
    onLayoutDiagnostics: ((String, IntArray, IntArray) -> Unit)? = null,
    autoScrollToLatest: Boolean = true,
    onBack: () -> Unit = {},
    conversationTokens: Long? = null,
    photoBackendUrl: String? = null,
    pendingAttachment: PendingAttachment? = null,
    onImportAttachment: ((Boolean) -> Unit)? = null,
    onRemoveAttachment: () -> Unit = {},
    onTakePhoto: (() -> Unit)? = null,
    thinkingEnabled: Boolean = false,
    onThinkingEnabledChange: (Boolean) -> Unit = {},
    thinkingDefaultCollapsed: Boolean = true,
    onTrainTap: (String) -> Unit = {},
    onSaveRailLogEntry: (RailLogEntry) -> Unit = {},
    pendingUiContext: UiContextPayload? = null,
    onClearUiContext: () -> Unit = {},
    memorySessionId: String? = null,
    excludedMemoryIds: Set<String> = emptySet(),
    onToggleExcludeMemory: (String) -> Unit = {},
    onClearExcludedMemories: () -> Unit = {},
    assistantProfile: AssistantProfile = AssistantProfile(),
    onOpenAssistantProfile: () -> Unit = {},
    showLiveReply: Boolean = true,
) {
    var saveMemory by remember { mutableStateOf<Pair<String, String>?>(null) }
    var editingUserMessage by remember { mutableStateOf<UserMessageEdit?>(null) }
    val edit = editingUserMessage
    val editStillAnchored = remember(edit?.index, edit?.snapshot, messages) {
        edit != null && edit.snapshot[edit.index].sameMessage(messages.getOrNull(edit.index))
    }
    // 同一个阈值同时控制输入消息和回复的记忆入口。
    val memoryIconOnly = LocalConfiguration.current.screenWidthDp < 460 * LocalDensity.current.fontScale
    var showImport by remember { mutableStateOf(false) }
    val keyboard = LocalSoftwareKeyboardController.current
    val focusManager = LocalFocusManager.current
    BackHandler(enabled = showImport) { showImport = false }
    LaunchedEffect(chatState.busy) { if (chatState.busy) showImport = false }
    val listState = rememberLazyListState()
    LaunchedEffect(edit?.index, editStillAnchored) {
        if (edit != null && !editStillAnchored) listState.scrollToItem(messages.size)
    }
    val density = LocalDensity.current
    fun nearBottom(): Boolean {
        val info = listState.layoutInfo
        if (info.totalItemsCount == 0 || !listState.canScrollForward) return true
        val last = info.visibleItemsInfo.lastOrNull() ?: return true
        if (last.index < info.totalItemsCount - 2) return false
        val threshold = with(density) {
            minOf(maxOf(140.dp.toPx(), info.viewportSize.height * 0.22f), info.viewportSize.height * 0.35f)
        }
        if (last.index == info.totalItemsCount - 1) {
            return (last.offset + last.size - info.viewportEndOffset) <= threshold
        }
        // Second-to-last item is visible and extends near the bottom: check remaining slack.
        return false
    }
    fun isActuallyAtBottom(): Boolean = nearBottom()
    val tokenTotal = remember(conversationTokens, messages) {
        conversationTokens ?: messages.filter { it.role == "assistant" }.sumOf { replyTokenUsage(it.meta) ?: 0L }
    }
    val persistedResults = remember(messages) {
        messages.filter { it.role == "assistant" }.flatMap {
            DisplayResultParser.parseArray(it.meta?.optJSONArray("displayResults"))
        }
    }
    val unpersistedResults = remember(chatState.results, persistedResults) {
        chatState.results.filterNot { it in persistedResults }
    }
    val stoppedAnswerPersisted = remember(messages, chatState.answer) {
        messages.lastOrNull()?.let {
            it.role == "assistant" && it.meta?.optBoolean("stopped") == true && it.content == chatState.answer
        } == true
    }
    val followupSchedule = remember(messages) {
        messages.lastOrNull()?.takeIf { it.role == "assistant" }?.let { message ->
            DisplayResultParser.parseArray(message.meta?.optJSONArray("displayResults"))
                .filterIsInstance<TrainScheduleDisplay>().lastOrNull()
        }
    }
    val readingBaseline = remember(chatState.reading) {
        Triple(messages.size, chatState.answer.length + chatState.thinking.length, chatState.results.size)
    }
    val hasNewReadingContent = chatState.reading && (messages.size > readingBaseline.first ||
        chatState.answer.length + chatState.thinking.length > readingBaseline.second || chatState.results.size > readingBaseline.third)
    val inputFocusRequester = remember { FocusRequester() }
    val scope = rememberCoroutineScope()
    var scrollingToLatest by remember { mutableStateOf(false) }
    val latestReading by rememberUpdatedState(chatState.reading)
    val reportReading by rememberUpdatedState(onReadingChange)
    suspend fun scrollToActualBottom(): Boolean {
        // A stream can append, replace or drop a row while a jump is being laid out.
        // Re-read its measured tail instead of waiting for a stale last index.
        repeat(5) {
            val info = listState.layoutInfo
            val tailIndex = info.totalItemsCount - 1
            if (tailIndex < 0 || !listState.canScrollForward) return true
            val last = info.visibleItemsInfo.lastOrNull()
            if (last == null || last.index != tailIndex) {
                listState.scrollToItem(tailIndex)
            } else {
                val gap = last.offset + last.size + info.afterContentPadding - info.viewportEndOffset
                if (gap <= 0 || listState.scrollBy(gap.toFloat()) <= 0f) return nearBottom()
            }
            withFrameNanos { }
        }
        return isActuallyAtBottom()
    }
    LaunchedEffect(listState) {
        snapshotFlow {
            val layout = listState.layoutInfo
            val atBottom = if (layout.totalItemsCount > 0) {
                isActuallyAtBottom()
            } else null
            ScrollDiagnostics(
                firstVisibleIndex = listState.firstVisibleItemIndex,
                firstVisibleOffset = listState.firstVisibleItemScrollOffset,
                viewportStart = layout.viewportStartOffset,
                viewportEnd = layout.viewportEndOffset,
                visibleIndices = layout.visibleItemsInfo.map { it.index },
                atBottom = atBottom,
            )
        }.collect { diagnostic ->
            onScrollDiagnostics?.invoke(diagnostic.firstVisibleIndex, diagnostic.firstVisibleOffset,
                diagnostic.viewportStart, diagnostic.viewportEnd, diagnostic.visibleIndices)
            diagnostic.atBottom?.let { near ->
                // IME 导致的视口变化不算“用户离开底部”；只有真实滚动才更新阅读状态。
                if (!scrollingToLatest && listState.isScrollInProgress) {
                    reportReading(!near)
                } else if (!scrollingToLatest && near && latestReading) {
                    reportReading(false)
                }
            }
        }
    }
    val canFollow = autoScrollToLatest && !chatState.reading && edit == null && showLiveReply
    LaunchedEffect(canFollow) {
        if (!canFollow) return@LaunchedEffect
        snapshotFlow {
            // Observe actual layout state, including the first turn after the empty welcome.
            val layout = listState.layoutInfo
            val tail = layout.visibleItemsInfo.lastOrNull()?.takeIf { it.index == layout.totalItemsCount - 1 }
            Triple(layout.totalItemsCount, tail?.size, layout.viewportSize.height)
        }.collect {
            // A restored card, streaming output and the IME may all change the viewport
            // in one layout pass. Scroll once, after it completes, and yield to user input.
            withFrameNanos { }
            if (!latestReading && !listState.isScrollInProgress && listState.layoutInfo.totalItemsCount > 0) {
                scrollingToLatest = true
                try {
                    scrollToActualBottom()
                } finally { scrollingToLatest = false }
            }
        }
    }

    val pageModifier = modifier.fillMaxSize().background(RailTheme.canvas)
        .sidebarSwipe(opening = true, onSwipe = onOpenHistory)
    // Insets are consumed here once; the composer ends at the live safe bottom,
    // without adding a fixed gap copied from the mockup's device illustration.
    Column((if (applySystemInsets) pageModifier.windowInsetsPadding(systemInsets) else pageModifier)
        .captureLayoutConstraints("main-safe-content", onLayoutDiagnostics)
        .testTag("main-safe-content")) {
      Column(Modifier.fillMaxSize().railEntrance().padding(horizontal = RailTheme.gutter).testTag("main-page-content")) {
        Box(
            Modifier.fillMaxWidth().height(56.dp).captureLayoutConstraints("main-topbar", onLayoutDiagnostics).testTag("main-topbar"),
        ) {
            Box(
                Modifier.align(androidx.compose.ui.Alignment.CenterStart).requiredSize(44.dp)
                    .clip(CircleShape)
                    .clickable(onClick = onOpenHistory).semantics { contentDescription = "打开侧栏"; role = Role.Button }
                    .testTag("main-sidebar-control"), contentAlignment = androidx.compose.ui.Alignment.Center,
            ) {
                RailIcon("sidebar", Modifier.size(22.dp), RailTheme.inkPrimary, "main-sidebar-icon")
            }
            Row(
                Modifier.align(androidx.compose.ui.Alignment.Center)
                    .heightIn(min = 44.dp)
                    .clip(CircleShape)
                    .clickable(role = Role.Button, onClick = onOpenAssistantProfile)
                    .semantics {
                        contentDescription = "助手与人格设置"
                        role = Role.Button
                    }
                    .testTag("main-persona-entry")
                    .padding(horizontal = 12.dp, vertical = 6.dp),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
                verticalAlignment = androidx.compose.ui.Alignment.CenterVertically,
            ) {
                if (assistantProfile.avatar.kind != "logo" && !photoBackendUrl.isNullOrBlank()) {
                    AssistantAvatarImage(
                        avatar = assistantProfile.avatar,
                        baseUrl = photoBackendUrl,
                        size = 30.dp,
                        revision = assistantProfile.revision,
                        modifier = Modifier.testTag("main-brand-icon"),
                    )
                } else {
                    RailIcon("train-logo", Modifier.width(28.dp).height(30.dp), RailTheme.accent, "main-brand-icon")
                }
                BasicText(assistantProfile.name, Modifier.testTag("main-brand-label"), style = TextStyle(
                    color = RailTheme.inkPrimary,
                    fontSize = 18.sp,
                    fontWeight = FontWeight.Bold,
                    letterSpacing = (-0.2).sp,
                ))
            }
            Box(
                Modifier.align(androidx.compose.ui.Alignment.CenterEnd).requiredSize(44.dp)
                    .clip(CircleShape)
                    .clickable(onClick = onNewConversation).semantics { contentDescription = "新建对话"; role = Role.Button }
                    .testTag("main-new-control"),
                contentAlignment = androidx.compose.ui.Alignment.Center,
            ) {
                RailIcon("plus", Modifier.size(22.dp), RailTheme.inkPrimary, "main-new-icon")
            }
        }
        if (!connected && status.isNotBlank()) {
            Box(Modifier.fillMaxWidth().padding(bottom = 6.dp), contentAlignment = androidx.compose.ui.Alignment.Center) {
                RailStatusPill(status, tone = RailTone.WARNING, dot = true)
            }
        }
        Box(Modifier.weight(1f).fillMaxWidth()
            .captureLayoutConstraints("main-list-container", onLayoutDiagnostics).testTag("main-list-container")) {
        if (messages.isEmpty() && !chatState.busy && edit == null) {
            ChatWelcome(
                assistantProfile = assistantProfile,
                baseUrl = photoBackendUrl,
                onDraft = { draft -> onFollowup(draft); inputFocusRequester.requestFocus() },
                onRailCodeLookup = onRailCodeLookup,
            )
        } else LazyColumn(
            state = listState,
            modifier = Modifier.fillMaxSize().captureLayoutConstraints("main-message-list", onLayoutDiagnostics).testTag("main-message-list"),
            contentPadding = PaddingValues(top = 6.dp, bottom = 12.dp),
            verticalArrangement = Arrangement.spacedBy(14.dp),
        ) {
            messages.forEachIndexed { index, message ->
                item(key = "message-$index-${message.role}", contentType = message.role) {
                    if (message.role == "user") {
                        if (edit != null && editStillAnchored && edit.index == index) {
                            UserMessageEditor(edit, messages, chatState.busy, { editingUserMessage = it }, onEditUserMessage, onCopy)
                        } else {
                            val promptStyle = TextStyle(color = RailTheme.onAccent, fontSize = 15.5.sp, lineHeight = 22.sp)
                            val bubbleShape = RoundedCornerShape(topStart = 20.dp, topEnd = 20.dp, bottomStart = 20.dp, bottomEnd = 6.dp)
                            Box(Modifier.fillMaxWidth().padding(top = 8.dp)
                                .captureLayoutConstraints("main-user-prompt-row", onLayoutDiagnostics).testTag("main-user-prompt-row")) {
                                Row(Modifier.fillMaxWidth().padding(start = 40.dp, end = 40.dp), horizontalArrangement = Arrangement.End) {
                                    Box(
                                        Modifier.heightIn(min = 44.dp)
                                            .captureLayoutConstraints("main-user-prompt-frame", onLayoutDiagnostics)
                                            .clip(bubbleShape)
                                            .background(RailTheme.accentFill)
                                            .testTag("main-user-prompt-frame"),
                                        contentAlignment = androidx.compose.ui.Alignment.CenterStart,
                                    ) {
                                        BasicText(message.content, Modifier.padding(horizontal = 15.dp, vertical = 11.dp)
                                            .captureLayoutConstraints("main-user-prompt-text", onLayoutDiagnostics).testTag("main-user-prompt"),
                                            style = promptStyle)
                                    }
                                }
                                Box(Modifier.align(androidx.compose.ui.Alignment.BottomEnd)
                                    .size(32.dp).clip(CircleShape).background(RailTheme.surfaceVariant).testTag("main-user-avatar"),
                                    contentAlignment = androidx.compose.ui.Alignment.Center) {
                                    RailIcon("person", Modifier.size(17.dp), RailTheme.inkSecondary, "main-user-avatar-icon")
                                }
                            }
                            Row(Modifier.fillMaxWidth().padding(end = 40.dp), horizontalArrangement = Arrangement.End) {
                                ResultAction("修改", "edit", "user-edit-$index", iconOnly = memoryIconOnly) {
                                    if (onEditUserMessage != null && !chatState.busy) {
                                        editingUserMessage = UserMessageEdit(index, message.content, messages.toList())
                                    } else {
                                        onFollowup(message.content); inputFocusRequester.requestFocus()
                                    }
                                }
                                Spacer(Modifier.width(4.dp))
                                ResultAction("记忆", "memory", "user-memory-$index", iconOnly = memoryIconOnly) {
                                    saveMemory = message.content to "用户选定的输入消息"
                                }
                            }
                        }
                    } else {
                        val metadata = message.meta
                        val storedResults = remember(metadata) { DisplayResultParser.parseArray(metadata?.optJSONArray("displayResults")) }
                        val storedToolSteps = remember(metadata) { ToolStepParser.parseArray(metadata?.optJSONArray("toolSteps")) }
                        val storedAnswerPolicy = remember(metadata) { metadata?.optString("answerPolicy")?.takeIf(String::isNotBlank) }
                        val storedLatencyMs = remember(metadata) { metadata?.takeIf { it.has("latencyMs") && !it.isNull("latencyMs") }?.optDouble("latencyMs") }
                        val storedMemoryContext = remember(metadata) { MemoryContextParser.parse(metadata?.optJSONObject("memoryContext")) }
                        val messageProfile = remember(metadata, assistantProfile) { metadata?.optJSONObject("assistant")?.let(AssistantProfileRepository::parseProfile) ?: assistantProfile }
                        val presentationBody = remember(message.content, storedResults) { farePresentationBody(message.content, storedResults) }
                        val hasHeaderMeta = message.meta?.optString("thinking").orEmpty().isNotBlank() ||
                            storedToolSteps.isNotEmpty() ||
                            (storedMemoryContext != null && !storedMemoryContext.stale && (storedMemoryContext.refs.isNotEmpty() || storedMemoryContext.sessionRefs.isNotEmpty()))
                        if (hasHeaderMeta) Row(Modifier.fillMaxWidth(), verticalAlignment = androidx.compose.ui.Alignment.Top) {
                            Box(Modifier.width(42.dp).heightIn(min = 34.dp), contentAlignment = androidx.compose.ui.Alignment.TopStart) {
                                AssistantAvatar(tagged = true, profile = messageProfile, baseUrl = photoBackendUrl)
                            }
                            Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                                if (storedToolSteps.isNotEmpty()) {
                                    AgentTraceStrip(storedToolSteps, busy = false, latencyMs = storedLatencyMs)
                                }
                                if (storedMemoryContext != null && !storedMemoryContext.stale && (storedMemoryContext.refs.isNotEmpty() || storedMemoryContext.sessionRefs.isNotEmpty())) {
                                    MemoryContextStrip(
                                        info = storedMemoryContext,
                                        excludedIds = excludedMemoryIds,
                                        onToggleExclude = onToggleExcludeMemory,
                                    )
                                }
                                ThinkingDisclosure(message.meta?.optString("thinking").orEmpty(), thinkingDefaultCollapsed,
                                    "stored-thinking-$index")
                            }
                        }
                        val storedRequest = ChatUiState(
                            query = metadata?.optString("query").orEmpty(), phase = ChatPhase.COMPLETED,
                            results = storedResults, intent = metadata?.optString("intent"),
                            sources = metadata?.optJSONArray("sources")?.let { values ->
                                (0 until values.length()).map { values.optString(it) }
                            }.orEmpty(),
                            usageJson = metadata?.optJSONObject("usage")?.toString() ?: "{}",
                            latencyMs = storedLatencyMs,
                            processLogs = metadata?.optJSONArray("processLogs")?.let { values ->
                                (0 until values.length()).map { values.optString(it) }
                            }.orEmpty(),
                            toolSteps = storedToolSteps,
                            answerPolicy = storedAnswerPolicy,
                        )
                        val storedFareCards = storedResults.filterIsInstance<TicketFareDisplay>()
                        val useGroupedFares = storedFareCards.size >= 2
                        val renderedResults = if (useGroupedFares) storedResults.filterNot { it is TicketFareDisplay } else storedResults
                        val legacyPhotoSnapshot = metadata?.optJSONObject("photoSpots")
                        val fallbackErrorMsg = metadata?.optString("error")?.takeIf { it.isNotBlank() && storedResults.none { result -> result is ErrorDisplay } }
                        var avatarRendered = hasHeaderMeta
                        var hasAboveBlock = hasHeaderMeta
                        if (useGroupedFares) {
                            val showAvatarHere = !avatarRendered
                            avatarRendered = true
                            Row(Modifier.fillMaxWidth().padding(top = if (hasAboveBlock) 8.dp else 0.dp).captureLayoutConstraints("result-card-host", onLayoutDiagnostics)) {
                                Box(Modifier.width(42.dp).heightIn(min = 32.dp), contentAlignment = androidx.compose.ui.Alignment.TopStart) {
                                    if (showAvatarHere) AssistantAvatar(tagged = true, profile = messageProfile, baseUrl = photoBackendUrl)
                                }
                                FareResultList(storedFareCards, Modifier.weight(1f), onTrainTap = onTrainTap)
                            }
                            hasAboveBlock = true
                        }
                        renderedResults.forEachIndexed { _, result ->
                            val showAvatarHere = !avatarRendered
                            avatarRendered = true
                            Row(Modifier.fillMaxWidth().padding(top = if (hasAboveBlock) 8.dp else 0.dp).captureLayoutConstraints("result-card-host", onLayoutDiagnostics)) {
                                Box(
                                    Modifier.width(42.dp).heightIn(min = 32.dp),
                                    contentAlignment = androidx.compose.ui.Alignment.TopStart,
                                ) {
                                    if (showAvatarHere) {
                                        AssistantAvatar(tagged = true, profile = messageProfile, baseUrl = photoBackendUrl)
                                    }
                                }
                                DisplayResultCard(
                                    result, storedRequest, onAction,
                                    onRetry = { onRegenerateMessage?.invoke(message) ?: onRetryQuery(metadata?.optString("query").orEmpty()) },
                                    modifier = Modifier.weight(1f).captureLayoutConstraints("result-card", onLayoutDiagnostics),
                                    onSettings = {
                                        val category = (result as? ErrorDisplay)?.value?.message?.let(::mainErrorCategory)
                                            ?: metadata?.optString("error")?.let(::mainErrorCategory)
                                        onSettings(category)
                                    },
                                    datePicker = datePicker,
                                    onFollowup = { draft -> onFollowup(draft); inputFocusRequester.requestFocus() },
                                    onTrainTap = onTrainTap,
                                    onSaveRailLogEntry = onSaveRailLogEntry,
                                    memoryBaseUrl = photoBackendUrl,
                                    memorySessionId = memorySessionId,
                                    excludedMemoryIds = excludedMemoryIds,
                                    onToggleExcludeMemory = onToggleExcludeMemory,
                                )
                            }
                            hasAboveBlock = true
                        }
                        legacyPhotoSnapshot?.let { snapshot ->
                            val showAvatarHere = !avatarRendered
                            avatarRendered = true
                            Row(Modifier.fillMaxWidth().padding(top = if (hasAboveBlock) 8.dp else 0.dp)) {
                                Box(Modifier.width(42.dp)) {
                                    if (showAvatarHere) {
                                        AssistantAvatar(tagged = true, profile = messageProfile, baseUrl = photoBackendUrl)
                                    }
                                }
                                PhotoSpotResults(snapshot, photoBackendUrl, Modifier.weight(1f))
                            }
                            hasAboveBlock = true
                        }
                        fallbackErrorMsg?.let { errorMessage ->
                            val showAvatarHere = !avatarRendered
                            avatarRendered = true
                            Row(Modifier.fillMaxWidth().padding(top = if (hasAboveBlock) 8.dp else 0.dp)) {
                                Box(Modifier.width(42.dp)) {
                                    if (showAvatarHere) {
                                        AssistantAvatar(tagged = false, profile = messageProfile, baseUrl = photoBackendUrl)
                                    }
                                }
                                DisplayResultCard(
                                    ErrorDisplay(
                                        ErrorResult(
                                            status = "failed",
                                            message = errorMessage,
                                            category = metadata.optString("errorCategory"),
                                            tool = null,
                                            errorId = metadata.optString("errorId").takeIf(String::isNotBlank),
                                            errorType = metadata.optString("errorType").takeIf(String::isNotBlank),
                                            errorDetail = metadata.optString("errorDetail").takeIf(String::isNotBlank),
                                        ),
                                    ),
                                    chatState, onAction,
                                    onRetry = { onRegenerateMessage?.invoke(message) ?: onRetryQuery(metadata.optString("query")) },
                                    onSettings = { onSettings(mainErrorCategory(errorMessage)) },
                                    modifier = Modifier.weight(1f),
                                )
                            }
                            hasAboveBlock = true
                        }
                        val hasAnswerBlock = presentationBody.isNotBlank()
                        if (hasAnswerBlock) {
                            val showAvatarHere = !avatarRendered
                            avatarRendered = true
                            Row(Modifier.fillMaxWidth().padding(top = if (hasAboveBlock) 8.dp else 0.dp), verticalAlignment = androidx.compose.ui.Alignment.Top) {
                                Box(Modifier.width(42.dp).heightIn(min = if (showAvatarHere) 34.dp else 0.dp), contentAlignment = androidx.compose.ui.Alignment.TopStart) {
                                    if (showAvatarHere) {
                                        AssistantAvatar(tagged = true, profile = messageProfile, baseUrl = photoBackendUrl)
                                    }
                                }
                                Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                                    MarkdownAnswer(presentationBody, Modifier.testTag("main-answer-$index"), firstTextTag = "main-answer-$index-text")
                                }
                            }
                        }
                        val replyText = listOf(presentationBody.takeIf(String::isNotBlank),
                            storedResults.joinToString("\n\n") { replyClipboardText(it) }.takeIf(String::isNotBlank),
                            photoClipboardText(metadata?.optJSONObject("photoSpots")).takeIf(String::isNotBlank),
                            metadata?.optString("error")?.takeIf(String::isNotBlank)).filterNotNull().distinct().joinToString("\n\n")
                        val originalQuery = metadata?.optString("query")?.takeIf(String::isNotBlank)
                            ?: messages.take(index).lastOrNull { it.role == "user" }?.content.orEmpty()
                        Row(
                            Modifier.fillMaxWidth().padding(start = 42.dp, top = 2.dp),
                            verticalAlignment = androidx.compose.ui.Alignment.CenterVertically,
                        ) {
                            FlowRow(
                                Modifier.weight(1f).captureLayoutConstraints("result-actions", onLayoutDiagnostics).testTag("result-actions"),
                                horizontalArrangement = Arrangement.spacedBy(4.dp),
                            ) {
                                ResultAction("复制", "copy", "result-copy", iconOnly = memoryIconOnly) { onCopy(replyText) }
                                ResultAction("重新生成", "refresh", "result-regenerate", iconOnly = memoryIconOnly) { onRegenerateMessage?.invoke(message) ?: onRegenerate(originalQuery) }
                                ResultAction("分享", "share", "result-share", iconOnly = memoryIconOnly) { onShare(replyText) }
                                ResultAction("记忆", "memory", "result-memory-$index", iconOnly = memoryIconOnly) {
                                    saveMemory = replyText to "用户选定的助手回复，未经独立核实"
                                }
                            }
                            val tokens = replyTokenUsage(metadata)
                            BasicText(
                                tokens?.let { "${formatTokenCount(it)} Token" } ?: "Token 未返回",
                                Modifier.testTag("reply-token-usage-$index"),
                                style = RailTheme.tabularStyle(RailTheme.inkTertiary, sizeSp = 11.5f, weight = FontWeight.Normal),
                            )
                        }

                    }
                }
            }
            if (edit != null && !editStillAnchored) item(key = "unanchored-edit") {
                UserMessageEditor(edit, messages, chatState.busy, { editingUserMessage = it }, onEditUserMessage, onCopy)
            }
            if (showLiveReply && chatState.busy) item(key = "live-assistant") {
                val liveProfile = chatState.assistantProfileJson
                    ?.let { runCatching { AssistantProfileRepository.parseProfile(JSONObject(it)) }.getOrNull() }
                    ?: assistantProfile
                Row(Modifier.fillMaxWidth(), verticalAlignment = androidx.compose.ui.Alignment.Top) {
                    Box(Modifier.width(42.dp)) {
                        AssistantAvatar(tagged = false, profile = liveProfile, baseUrl = photoBackendUrl, liveTag = true)
                    }
                    Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                        if (chatState.toolSteps.isNotEmpty()) {
                            AgentTraceStrip(chatState.toolSteps, busy = true)
                        }
                        chatState.memoryContext?.takeIf { !it.stale && (it.refs.isNotEmpty() || it.sessionRefs.isNotEmpty()) }?.let { mc ->
                            MemoryContextStrip(
                                info = mc,
                                excludedIds = excludedMemoryIds,
                                onToggleExclude = onToggleExcludeMemory,
                            )
                        }
                        ThinkingDisclosure(chatState.thinking, thinkingDefaultCollapsed, "live-thinking",
                            busy = chatState.busy, stateKey = chatState.requestId.orEmpty())
                        RailReveal(chatState.answer.isBlank() && chatState.toolSteps.isEmpty() && unpersistedResults.isEmpty()) {
                            QueryLoadingCard(chatState.recognized, chatState.stage)
                        }
                    }
                }
            }
            itemsIndexed(if (showLiveReply && (chatState.busy || chatState.phase == ChatPhase.STOPPED)) unpersistedResults else emptyList()) { resultIndex, result ->
                Row(Modifier.fillMaxWidth()) {
                    Box(Modifier.width(42.dp)) {
                        if (!chatState.busy && resultIndex == 0) {
                            AssistantAvatar(tagged = false)
                        }
                    }
                    DisplayResultCard(
                        result, chatState, onAction, onRetry,
                        onSettings = { onSettings(chatState.error?.let(::mainErrorCategory)) },
                        modifier = Modifier.weight(1f),
                        onFollowup = { draft -> onFollowup(draft); inputFocusRequester.requestFocus() },
                        onTrainTap = onTrainTap,
                        onSaveRailLogEntry = onSaveRailLogEntry,
                        memoryBaseUrl = photoBackendUrl,
                        memorySessionId = memorySessionId,
                        excludedMemoryIds = excludedMemoryIds,
                        onToggleExcludeMemory = onToggleExcludeMemory,
                    )
                }
            }
            if (showLiveReply && chatState.answer.isNotBlank() &&
                (chatState.busy || (chatState.phase == ChatPhase.STOPPED && !stoppedAnswerPersisted))) item(key = "live-answer") {
                Row(Modifier.fillMaxWidth()) {
                    Box(Modifier.width(42.dp)) {
                        if (!chatState.busy && unpersistedResults.isEmpty()) {
                            AssistantAvatar(tagged = false)
                        }
                    }
                    Box(Modifier.weight(1f)) { MarkdownAnswer(chatState.answer) }
                }
            }
            if (!chatState.busy && messages.any { it.role == "assistant" }) item(key = "assistant-ai-disclaimer") {
                Box(
                    Modifier.fillMaxWidth().padding(start = 42.dp, end = 6.dp, top = 2.dp, bottom = 6.dp),
                    contentAlignment = androidx.compose.ui.Alignment.CenterStart,
                ) {
                    BasicText(
                        "${assistantProfile.name} is AI and can make mistakes. Its memories and knowledge may be inaccurate, incomplete, or outdated. Please double-check before relying on them.",
                        Modifier.testTag("assistant-ai-disclaimer"),
                        style = RailTheme.captionStyle(RailTheme.inkTertiary).copy(
                            fontSize = 11.sp,
                            lineHeight = 15.sp,
                        ),
                    )
                }
            }
        }
        // Float only the button above the list: no opaque full-width band or reserved row.
        RailReveal(chatState.reading, Modifier.align(androidx.compose.ui.Alignment.BottomCenter).padding(bottom = 8.dp)) {
            Box(
                Modifier.heightIn(min = 44.dp)
                    .clip(CircleShape)
                    .clickable {
                        scope.launch {
                            scrollingToLatest = true
                            try {
                                val atBottom = scrollToActualBottom()
                                onReadingChange(!atBottom)
                            } finally { scrollingToLatest = false }
                        }
                    }
                    .semantics {
                        contentDescription = "回到底部"
                        role = Role.Button
                    }
                    .testTag("return-to-bottom"),
                contentAlignment = androidx.compose.ui.Alignment.Center,
            ) {
                Row(
                    Modifier
                        .testTag("return-to-bottom-visual")
                        .railElevation(CircleShape, level = 2)
                        .clip(CircleShape)
                        .background(RailTheme.surface)
                        .padding(horizontal = 16.dp, vertical = 9.dp),
                    verticalAlignment = androidx.compose.ui.Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    RailIcon("down", Modifier.size(16.dp), RailTheme.accent, "return-to-bottom-icon")
                    BasicText(
                        if (hasNewReadingContent) "有新内容 · 回到底部" else "回到底部",
                        Modifier.testTag("return-to-bottom-label"),
                        style = RailTheme.labelStyle(RailTheme.accent).copy(fontWeight = FontWeight.SemiBold),
                    )
                }
            }
        }
        }
        followupSchedule?.let { schedule ->
            ScheduleFollowupActions(schedule.value, chatState.reading, inputFocusRequester, onFollowup, onLayoutDiagnostics)
        }
        if (messages.isNotEmpty() || tokenTotal > 0L) {
            Box(Modifier.fillMaxWidth().padding(top = 2.dp, end = 6.dp), contentAlignment = androidx.compose.ui.Alignment.CenterEnd) {
                BasicText(
                    "本对话累计 ${formatTokenCount(tokenTotal)} Token",
                    Modifier.testTag("conversation-token-total"),
                    style = RailTheme.tabularStyle(RailTheme.inkTertiary, sizeSp = 11.5f, weight = FontWeight.Normal),
                )
            }
        }
        if (excludedMemoryIds.isNotEmpty()) {
            val exShape = RoundedCornerShape(14.dp)
            Row(
                Modifier.fillMaxWidth()
                    .padding(top = 6.dp)
                    .clip(exShape)
                    .background(RailTheme.warningContainer)
                    .padding(start = 10.dp, end = 4.dp, top = 4.dp, bottom = 4.dp)
                    .testTag("pending-memory-exclude"),
                verticalAlignment = androidx.compose.ui.Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                RailIconTile("bookmark", tone = RailTone.WARNING, size = 30.dp, iconSize = 15.dp)
                BasicText(
                    "下轮对话将排除 ${excludedMemoryIds.size} 条记忆",
                    Modifier.weight(1f),
                    style = RailTheme.labelStyle(RailTheme.warning).copy(fontWeight = FontWeight.SemiBold),
                )
                RailIconButton(
                    icon = "close",
                    contentDescription = "清除排除列表",
                    onClick = onClearExcludedMemories,
                    tint = RailTheme.warning,
                    enabled = !chatState.busy,
                    size = 44.dp,
                    iconSize = 18.dp,
                )
            }
        }
        pendingUiContext?.let { ctx ->
            val ctxShape = RoundedCornerShape(14.dp)
            Row(
                Modifier.fillMaxWidth()
                    .padding(top = 6.dp)
                    .clip(ctxShape)
                    .background(RailTheme.accentContainer)
                    .padding(start = 10.dp, end = 4.dp, top = 4.dp, bottom = 4.dp)
                    .testTag("pending-ui-context"),
                verticalAlignment = androidx.compose.ui.Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                RailIconTile("sparkles", tone = RailTone.VIOLET, size = 30.dp, iconSize = 15.dp)
                Column(Modifier.weight(1f).padding(vertical = 4.dp)) {
                    BasicText("附带页面内容", style = RailTheme.captionStyle(RailTheme.accentOnContainer).copy(fontWeight = FontWeight.SemiBold))
                    BasicText(ctx.summary, maxLines = 1, overflow = TextOverflow.Ellipsis, style = RailTheme.cardBodyStyle(RailTheme.inkPrimary))
                }
                RailIconButton(
                    icon = "close",
                    contentDescription = "移除页面上下文",
                    onClick = onClearUiContext,
                    tint = RailTheme.accentOnContainer,
                    enabled = !chatState.busy,
                    size = 44.dp,
                    iconSize = 18.dp,
                )
            }
        }
        pendingAttachment?.let { attachment ->
            val attShape = RoundedCornerShape(14.dp)
            Row(
                Modifier.fillMaxWidth()
                    .padding(top = 6.dp)
                    .clip(attShape)
                    .background(RailTheme.surfaceVariant)
                    .padding(start = 10.dp, end = 4.dp, top = 4.dp, bottom = 4.dp)
                    .testTag("pending-attachment"),
                verticalAlignment = androidx.compose.ui.Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                RailIconTile(if (attachment.image) "image" else "file", tone = RailTone.INFO, size = 32.dp, iconSize = 16.dp)
                Column(Modifier.weight(1f).padding(vertical = 4.dp)) {
                    BasicText(attachment.name, maxLines = 1, overflow = TextOverflow.Ellipsis, style = RailTheme.labelStyle(RailTheme.inkPrimary))
                    BasicText("${if (attachment.image) "图片" else "文档"} · ${attachment.sizeLabel} · 发送后处理",
                        style = RailTheme.captionStyle(RailTheme.inkSecondary))
                }
                RailIconButton(
                    icon = "close",
                    contentDescription = "移除附件",
                    onClick = onRemoveAttachment,
                    tint = RailTheme.inkSecondary,
                    enabled = !chatState.busy,
                    size = 44.dp,
                    iconSize = 18.dp,
                    tag = "remove-attachment",
                )
            }
        }
        val composerShape = RoundedCornerShape(RailTheme.composerRadius)
        Row(
            Modifier.fillMaxWidth()
                .padding(top = 8.dp).heightIn(min = 54.dp)
                .railElevation(composerShape, level = 2)
                .clip(composerShape)
                .background(RailTheme.surface)
                .captureLayoutConstraints("main-fixed-input", onLayoutDiagnostics).testTag("main-fixed-input"),
            verticalAlignment = androidx.compose.ui.Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(4.dp),
        ) {
            if (onImportAttachment != null) Box(
                Modifier.padding(start = 5.dp).size(44.dp)
                    .clip(CircleShape)
                    .background(if (showImport) RailTheme.accentContainer else Color.Transparent)
                    .clickable(enabled = !chatState.busy, role = Role.Button) {
                        focusManager.clearFocus()
                        keyboard?.hide()
                        showImport = !showImport
                    }
                    .semantics { contentDescription = "导入附件" }.testTag("import-attachment"),
                contentAlignment = androidx.compose.ui.Alignment.Center,
            ) {
                RailIcon(if (showImport) "close" else "plus", Modifier.size(20.dp), if (showImport) RailTheme.accentOnContainer else RailTheme.inkSecondary)
            }
            BasicTextField(
                value = input,
                onValueChange = onInputChange,
                maxLines = 5,
                textStyle = RailTheme.bodyStyle(RailTheme.inkPrimary),
                cursorBrush = SolidColor(RailTheme.accent),
                modifier = Modifier.weight(1f)
                    .heightIn(min = 52.dp, max = 140.dp)
                    .padding(start = if (onImportAttachment != null) 4.dp else 18.dp, end = 6.dp, top = 14.dp, bottom = 14.dp)
                    .onFocusChanged { if (it.isFocused) showImport = false }
                    .focusRequester(inputFocusRequester)
                    .semantics { contentDescription = "消息输入框" }.testTag("main-input-field"),
                decorationBox = { inner ->
                    if (input.isEmpty()) BasicText(
                        if (messages.isEmpty()) "问点什么…" else "继续追问…",
                        Modifier.testTag("main-input-placeholder"),
                        style = RailTheme.bodyStyle(RailTheme.inkTertiary),
                    )
                    inner()
                },
            )
            val thinkingBg by animateColorAsState(if (thinkingEnabled) RailTheme.violetContainer else Color.Transparent, tween(180), label = "thinking-bg")
            Row(
                Modifier.heightIn(min = 44.dp)
                    .clip(CircleShape)
                    .background(thinkingBg)
                    .toggleable(value = thinkingEnabled, enabled = true, role = Role.Switch, onValueChange = onThinkingEnabledChange)
                    .semantics { contentDescription = if (thinkingEnabled) "深度思考：开" else "深度思考：关" }
                    .testTag("thinking-enabled-control")
                    .padding(horizontal = if (thinkingEnabled) 10.dp else 12.dp),
                verticalAlignment = androidx.compose.ui.Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(4.dp),
            ) {
                RailIcon("sparkles", Modifier.size(18.dp), if (thinkingEnabled) RailTheme.violet else RailTheme.inkTertiary)
                androidx.compose.animation.AnimatedVisibility(thinkingEnabled) {
                    BasicText("思考", style = RailTheme.labelStyle(RailTheme.violet).copy(fontWeight = FontWeight.SemiBold))
                }
            }
            val sendEnabled = if (chatState.busy) true else connected && input.isNotBlank()
            val sendBg = when {
                chatState.busy -> RailTheme.danger
                sendEnabled -> RailTheme.accentFill
                else -> RailTheme.surfaceVariant
            }
            val sendTint = if (chatState.busy || sendEnabled) RailTheme.onAccent else RailTheme.inkTertiary
            Box(
                Modifier.padding(end = 5.dp).size(44.dp)
                    .clip(CircleShape)
                    .background(sendBg)
                    .clickable(enabled = sendEnabled, role = Role.Button) {
                        if (chatState.busy) onStop() else onSubmit()
                    }
                    .semantics {
                        contentDescription = if (chatState.busy) "停止生成" else "查询"
                        role = Role.Button
                    }.testTag("main-submit-control"),
                contentAlignment = androidx.compose.ui.Alignment.Center,
            ) {
                RailIcon(
                    if (chatState.busy) "stop" else "send",
                    Modifier.size(19.dp),
                    sendTint,
                    if (chatState.busy) "main-stop-icon" else "main-send-icon",
                )
            }
        }
        RailReveal(showImport && onImportAttachment != null, modifier = Modifier.fillMaxWidth()) {
            AttachmentImportPanel(
                cameraAvailable = onTakePhoto != null,
                onCamera = { showImport = false; onTakePhoto?.invoke() },
                onGallery = { showImport = false; onImportAttachment?.invoke(true) },
                onFile = { showImport = false; onImportAttachment?.invoke(false) },
            )
        }
        Spacer(Modifier.height(10.dp))
      }
    }

    saveMemory?.let { (text, source) ->
        SaveMessageMemoryDialog(
            text = text,
            source = source,
            baseUrl = photoBackendUrl,
            sessionId = memorySessionId.orEmpty().ifBlank { "chat" },
            onDismiss = { saveMemory = null },
        )
    }

}

@Composable
private fun AssistantAvatar(
    tagged: Boolean,
    profile: AssistantProfile = AssistantProfile(),
    baseUrl: String? = null,
    liveTag: Boolean = false,
) {
    val base = Modifier.size(34.dp).clip(CircleShape).background(RailTheme.accentContainer)
    val mod = when {
        liveTag -> base.testTag("main-live-assistant-avatar")
        tagged -> base.testTag("main-assistant-avatar")
        else -> base
    }
    if (profile.avatar.kind != "logo" && !baseUrl.isNullOrBlank()) {
        AssistantAvatarImage(
            avatar = profile.avatar,
            baseUrl = baseUrl,
            size = 34.dp,
            revision = profile.revision,
            modifier = mod,
        )
    } else {
        Box(mod, contentAlignment = androidx.compose.ui.Alignment.Center) {
            RailIcon(
                "train-logo",
                Modifier.width(20.dp).height(21.dp),
                RailTheme.accent,
                if (tagged) "main-assistant-avatar-icon" else null,
            )
        }
    }
}

@Composable
private fun ThinkingDisclosure(
    text: String,
    defaultCollapsed: Boolean,
    tag: String,
    busy: Boolean = false,
    stateKey: String = tag,
) {
    if (text.isBlank()) return
    var expanded by remember(stateKey) { mutableStateOf(!defaultCollapsed) }
    LaunchedEffect(busy, defaultCollapsed, stateKey) {
        if (!busy) expanded = !defaultCollapsed
    }
    val shape = RoundedCornerShape(14.dp)
    Column(Modifier.fillMaxWidth().padding(bottom = 4.dp)
        .clip(shape)
        .background(RailTheme.surfaceVariant)
        .testTag(tag)) {
        Row(
            Modifier.fillMaxWidth().heightIn(min = 44.dp)
                .clickable(role = Role.Button) { expanded = !expanded }
                .semantics { contentDescription = if (expanded) "收起思考内容" else "展开思考内容"; role = Role.Button }
                .padding(horizontal = 12.dp),
            verticalAlignment = androidx.compose.ui.Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            RailIcon("sparkles", Modifier.size(15.dp), RailTheme.violet)
            BasicText("思考内容", Modifier.weight(1f), style = RailTheme.labelStyle(RailTheme.inkSecondary))
            RailIcon(if (expanded) "chevron-down" else "chevron", Modifier.size(16.dp), RailTheme.inkTertiary)
        }
        RailReveal(expanded) {
            MarkdownAnswer(text, Modifier.fillMaxWidth().padding(start = 12.dp, end = 12.dp, bottom = 12.dp))
        }
    }
}

/** 输入框下方的推入式工具区；占据正常布局空间，不盖住消息或另开悬浮窗口。 */
@Composable
private fun AttachmentImportPanel(cameraAvailable: Boolean, onCamera: () -> Unit, onGallery: () -> Unit, onFile: () -> Unit) {
    Column(Modifier.fillMaxWidth().padding(top = 12.dp, bottom = 8.dp).testTag("attachment-import-panel"),
        verticalArrangement = Arrangement.spacedBy(10.dp)) {
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            AttachmentImportAction("拍照", "camera", RailTone.WARNING, "attachment-camera", Modifier.weight(1f), cameraAvailable, onCamera)
            AttachmentImportAction("相册", "image", RailTone.INFO, "attachment-gallery", Modifier.weight(1f), true, onGallery)
            AttachmentImportAction("文件", "paperclip", RailTone.ACCENT, "attachment-file", Modifier.weight(1f), true, onFile)
        }
        BasicText(
            "一次一份，最大 8 MiB。模型不支持看图时，会在本机识别图中文字。",
            style = RailTheme.captionStyle(RailTheme.inkTertiary),
        )
    }
}

@Composable
private fun AttachmentImportAction(
    label: String,
    icon: String,
    tone: RailTone,
    tag: String,
    modifier: Modifier,
    enabled: Boolean,
    onClick: () -> Unit,
) {
    RailCard(
        modifier = modifier.heightIn(min = 92.dp),
        onClick = if (enabled) onClick else null,
        elevation = 1,
        contentPadding = PaddingValues(vertical = 14.dp, horizontal = 8.dp),
        tag = tag,
    ) {
        Column(
            Modifier.fillMaxWidth(),
            horizontalAlignment = androidx.compose.ui.Alignment.CenterHorizontally,
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            RailIconTile(icon, tone = if (enabled) tone else RailTone.NEUTRAL, size = 40.dp, iconSize = 20.dp)
            BasicText(
                label,
                style = RailTheme.labelStyle(if (enabled) RailTheme.inkPrimary else RailTheme.inkTertiary).copy(fontWeight = FontWeight.SemiBold),
            )
        }
    }
}

/** Muse-style single-persona welcome centered around the active assistant (default 叶芃). */
@Composable
private fun ChatWelcome(
    assistantProfile: AssistantProfile,
    baseUrl: String?,
    onDraft: (String) -> Unit,
    onRailCodeLookup: (() -> Unit)? = null,
) {
    Column(
        Modifier.fillMaxSize()
            .verticalScroll(rememberScrollState())
            .padding(horizontal = 16.dp, vertical = 32.dp)
            .testTag("chat-welcome"),
        verticalArrangement = Arrangement.Center,
        horizontalAlignment = androidx.compose.ui.Alignment.CenterHorizontally,
    ) {
        if (assistantProfile.avatar.kind != "logo" && !baseUrl.isNullOrBlank()) {
            AssistantAvatarImage(
                avatar = assistantProfile.avatar,
                baseUrl = baseUrl,
                size = 72.dp,
                revision = assistantProfile.revision,
            )
        } else {
            Box(
                Modifier.size(72.dp)
                    .clip(CircleShape)
                    .background(RailTheme.accentContainer),
                contentAlignment = androidx.compose.ui.Alignment.Center,
            ) {
                RailIcon("train-logo", Modifier.size(46.dp), RailTheme.accent)
            }
        }
        Spacer(Modifier.height(18.dp))
        BasicText(
            "你好，我是${assistantProfile.name}",
            style = RailTheme.headlineStyle(RailTheme.inkSecondary).copy(
                fontSize = 17.sp,
                lineHeight = 23.sp,
                fontWeight = FontWeight.Medium,
                textAlign = TextAlign.Center,
            ),
        )
        Spacer(Modifier.height(6.dp))
        BasicText(
            "想查什么列车？",
            style = RailTheme.displayStyle(RailTheme.inkPrimary).copy(
                fontSize = 26.sp,
                lineHeight = 33.sp,
                textAlign = TextAlign.Center,
            ),
        )
        if (onRailCodeLookup != null) {
            Spacer(Modifier.height(22.dp))
            Row(
                Modifier.heightIn(min = 44.dp)
                    .clip(CircleShape)
                    .background(RailTheme.accentContainer)
                    .clickable(role = Role.Button, onClick = onRailCodeLookup)
                    .padding(horizontal = 18.dp, vertical = 10.dp)
                    .testTag("welcome-rail-code-lookup"),
                verticalAlignment = androidx.compose.ui.Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                RailIcon("compare", Modifier.size(16.dp), RailTheme.accentOnContainer)
                BasicText(
                    "CR 2026 新旧车次互查",
                    style = RailTheme.labelStyle(RailTheme.accentOnContainer).copy(fontWeight = FontWeight.SemiBold),
                )
                RailIcon("arrow-right", Modifier.size(15.dp), RailTheme.accentOnContainer)
            }
        }
    }
}

@Composable
private fun ResultAction(label: String, icon: String, tag: String, iconOnly: Boolean = false, onClick: () -> Unit) {
    Box(
        Modifier.heightIn(min = 44.dp).widthIn(min = 44.dp)
            .clip(RoundedCornerShape(10.dp))
            .clickable(role = Role.Button, onClick = onClick)
            .semantics { contentDescription = label; role = Role.Button }.testTag("$tag-action"),
        contentAlignment = androidx.compose.ui.Alignment.Center,
    ) {
        Row(
            Modifier.padding(horizontal = if (iconOnly) 0.dp else 8.dp),
            horizontalArrangement = Arrangement.spacedBy(6.dp),
            verticalAlignment = androidx.compose.ui.Alignment.CenterVertically,
        ) {
            RailIcon(icon, Modifier.size(16.dp), RailTheme.inkTertiary, "$tag-icon")
            if (!iconOnly) BasicText(label, Modifier.testTag("$tag-label"), style = RailTheme.captionStyle(RailTheme.inkSecondary))
        }
    }
}

@Composable
private fun ScheduleFollowupActions(
    schedule: ScheduleResult,
    reading: Boolean,
    inputFocusRequester: FocusRequester,
    onFollowup: (String) -> Unit,
    onLayoutDiagnostics: ((String, IntArray, IntArray) -> Unit)?,
) {
    val future = runCatching { LocalDate.parse(schedule.date).isAfter(LocalDate.now(java.time.ZoneId.of("Asia/Shanghai"))) }.getOrDefault(false)
    val choices = if (reading) listOf("查余票" to "ticket", "换个日期" to "calendar")
        else if (future) listOf("查票价" to "ticket", "换个日期" to "calendar")
        else listOf("查票价" to "ticket", "查担当车组" to "train")
    Box(Modifier.fillMaxWidth().padding(top = 4.dp, bottom = 4.dp), contentAlignment = androidx.compose.ui.Alignment.Center) {
        Row(Modifier.captureLayoutConstraints("result-suggestions", onLayoutDiagnostics).testTag("result-suggestions"), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            choices.forEachIndexed { choiceIndex, (choice, icon) ->
                Box(
                    Modifier.heightIn(min = 44.dp)
                        .clip(CircleShape)
                        .clickable(role = Role.Button) {
                            onFollowup(suggestedQuery(choice, schedule))
                            inputFocusRequester.requestFocus()
                        }.semantics { contentDescription = choice; role = Role.Button }
                        .testTag("result-followup-${choiceIndex + 1}"),
                    contentAlignment = androidx.compose.ui.Alignment.Center,
                ) {
                    Row(
                        Modifier.testTag("result-followup-${choiceIndex + 1}-visual")
                            .railElevation(CircleShape, level = 1)
                            .clip(CircleShape)
                            .background(RailTheme.surface)
                            .padding(horizontal = 14.dp, vertical = 8.dp),
                        horizontalArrangement = Arrangement.spacedBy(6.dp),
                        verticalAlignment = androidx.compose.ui.Alignment.CenterVertically,
                    ) {
                        RailIcon(icon, Modifier.size(15.dp), RailTheme.accent)
                        BasicText(choice, Modifier.testTag("result-followup-${choiceIndex + 1}-label"), style = RailTheme.labelStyle(RailTheme.inkPrimary))
                    }
                }
            }
        }
    }
}

private fun Modifier.captureLayoutConstraints(
    tag: String,
    observer: ((String, IntArray, IntArray) -> Unit)?,
): Modifier = if (observer == null) this else layout { measurable, constraints ->
    val placeable = measurable.measure(constraints)
    observer(tag, intArrayOf(constraints.minWidth, constraints.minHeight, constraints.maxWidth, constraints.maxHeight),
        intArrayOf(placeable.width, placeable.height))
    layout(placeable.width, placeable.height) { placeable.place(0, 0) }
}

private data class ScrollDiagnostics(
    val firstVisibleIndex: Int,
    val firstVisibleOffset: Int,
    val viewportStart: Int,
    val viewportEnd: Int,
    val visibleIndices: List<Int>,
    val atBottom: Boolean?,
)

private fun scheduleClipboardText(value: ScheduleResult): String = buildString {
    append(value.trainCode.orEmpty()).append(' ').append(listOfNotNull(value.fromStation, value.toStation).joinToString(" → "))
    value.date?.let { append('\n').append(it) }
    value.duration?.let { append(" · ").append(it) }
    value.stops.forEach { stop -> append('\n').append(stop.station.orEmpty()).append("  ").append(stop.arriveTime ?: "--").append("  ").append(stop.startTime ?: "--") }
}

private fun suggestedQuery(choice: String, value: ScheduleResult): String = when (choice) {
    "查余票" -> if (!value.fromStation.isNullOrBlank() && !value.toStation.isNullOrBlank())
        "查一下 ${value.date.orEmpty()} ${value.trainCode.orEmpty()} ${value.fromStation} 到 ${value.toStation} 的余票"
    else "查一下 ${value.date.orEmpty()} ${value.trainCode.orEmpty()} 从出发站到到达站的余票"
    "换个日期" -> "查一下 ${value.trainCode.orEmpty()} 其他日期的时刻表"
    "查票价" -> "查一下 ${value.date.orEmpty()} ${value.trainCode.orEmpty()} ${value.fromStation.orEmpty()} 到 ${value.toStation.orEmpty()} 的票价"
    else -> "查一下 ${value.date.orEmpty()} ${value.trainCode.orEmpty()} 的担当车组"
}

private fun replyClipboardText(result: DisplayResult): String = when (result) {
    is TrainScheduleDisplay -> scheduleClipboardText(result.value)
    is TicketFareDisplay -> fareClipboardText(result.value)
    is TrainBatchDisplay -> result.value.items.joinToString("\n\n") { replyClipboardText(it) }
    is RoutingDisplay -> buildString {
        append(result.value.query.orEmpty()).append(" · ").append(result.value.focusDate.orEmpty())
        append("\n以下为交路记录时间，不是列车到发时间。")
        result.value.records.forEach { record ->
            append("\n").append(record.optString("train_code")).append("  ").append(record.optString("date")).append("  ").append(record.optString("time"))
            val units = record.optJSONArray("units")
            if (units != null) append("  ").append((0 until units.length()).joinToString(" + ") { units.optJSONObject(it)?.optString("emu_no_display").orEmpty() })
            if (record.optBoolean("coupled")) append("（重联）")
        }
    }
    is RailCodeAliasDisplay -> buildString {
        append("新旧车次对照：").append(result.value.query.orEmpty())
        result.value.items.forEach { item ->
            append("\n").append(item.oldCode).append(" → ").append(item.newCode)
            val route = listOfNotNull(item.origin, item.destination).filter(String::isNotBlank).joinToString("→")
            if (route.isNotBlank()) append("（").append(route).append("）")
        }
    }
    is StationScreenDisplay -> buildString {
        append(result.value.station.orEmpty()).append(" 车站大屏（").append(result.value.date.orEmpty()).append("）")
        result.value.rows.take(15).forEach { row ->
            append("\n").append(row.trainCode).append("  ").append(row.departTime ?: row.arriveTime ?: "—")
            if (!row.toStation.isNullOrBlank()) append(" → ").append(row.toStation)
        }
    }
    is RailNewsDisplay -> result.value.items.joinToString("\n\n") {
        "${it.published} · ${it.source}\n${it.title}\n${it.url}"
    }.ifBlank { result.value.message }
    is RailRouteDisplay -> buildString {
        val route = result.value
        append(route.itinerary)
        route.options.forEach { option ->
            append("\n").append(option.label)
            option.route.totalDistanceKm?.let { append(" ").append(formatRailRouteKm(it)).append(" km（").append(option.route.distanceLabel).append("）") }
            option.deltaLabel?.let { append(" · ").append(it) }
            option.sharedKm?.let { append(" · 同向共用 ").append(formatRailRouteKm(it)).append(" km") }
            (option.route.error ?: option.differenceNote)?.let { append("\n").append(it) }
        }
        route.totalDistanceKm?.let {
            append("（").append(route.distanceLabel).append(if (route.confident) " " else "约 ")
            append(formatRailRouteKm(it)).append(" km）")
        }
        route.error?.let { append("\n").append(it) }
        route.segments.forEach { seg ->
            append("\n").append(seg.lineName)
            if (seg.fromStation != null && seg.toStation != null) append(" ").append(seg.fromStation).append(" → ").append(seg.toStation)
            seg.distanceKm?.let { append(" ").append(formatRailRouteKm(it)).append(" km") }
        }
        route.note?.let { append("\n").append(it) }
    }
    is RailLogSummaryDisplay -> "个人运转本：共 ${result.value.totalTrips} 趟 · ${result.value.totalMileageKm} km · ${result.value.uniqueStations} 站"
    is RailLogDraftDisplay -> "运转本草稿：${result.value.entry.date} ${result.value.entry.trainCode} ${result.value.entry.fromStation}→${result.value.entry.toStation}"
    is SpottingWindowDisplay -> buildString {
        append(result.value.location.orEmpty()).append(" 过车窗口（").append(result.value.windowLabel.orEmpty()).append("）")
        result.value.items.take(15).forEach { item ->
            append("\n").append(item.time).append("  ").append(item.trainCode)
            if (!item.trainModel.isNullOrBlank()) append("  ").append(item.trainModel)
        }
    }
    is TransferPlanDisplay -> buildString {
        append("联程方案：").append(result.value.origin.orEmpty()).append(" → ").append(result.value.destination.orEmpty())
        result.value.options.firstOrNull()?.legs?.forEach { leg ->
            append("\n").append(leg.trainCode).append(" ").append(leg.fromStation).append("→").append(leg.toStation)
        }
    }
    is MemoryCandidatesDisplay -> "记忆草稿（${MemoryV2Repository.operationLabel(result.value.operation)}）：${result.value.text}"
    is MemoryResultsDisplay -> buildString {
        append("相关个人记忆（共 ${result.value.items.size} 条）")
        result.value.items.forEach { item -> append("\n- ").append(item.text) }
    }
    is PhotoSpotsDisplay -> photoClipboardText(runCatching { JSONObject(result.snapshotJson) }.getOrNull())
    is DataExportDisplay -> JSONObject(result.snapshotJson).let { "${it.optString("label")}：${it.optInt("exported_rows")} 条，${it.optString("filename")}" }
    is EmptyDisplay -> "${result.value.query.orEmpty()} ${result.value.date.orEmpty()}：未查到记录，不能据此判断停运。"
    is ErrorDisplay -> result.value.message.orEmpty()
    is UnsupportedDisplay -> "当前客户端暂不支持该结果格式。"
}

private fun formatTokenCount(value: Long): String = java.text.NumberFormat.getIntegerInstance(java.util.Locale.CHINA).format(value)


