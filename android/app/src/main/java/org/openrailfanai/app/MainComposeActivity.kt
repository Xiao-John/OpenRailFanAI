package org.openrailfanai.app

import androidx.compose.animation.AnimatedContent
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.core.tween
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.content.ServiceConnection
import android.content.ClipData
import android.content.ClipboardManager
import android.widget.Toast
import android.os.Bundle
import android.os.IBinder
import androidx.activity.ComponentActivity
import androidx.activity.enableEdgeToEdge
import androidx.activity.compose.BackHandler
import androidx.activity.compose.setContent
import androidx.compose.foundation.border
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.size
import androidx.compose.runtime.Composable
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.ime
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawing
import androidx.compose.foundation.layout.windowInsetsPadding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicText
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.remember
import androidx.compose.ui.platform.LocalUriHandler
import androidx.compose.ui.platform.UriHandler
import androidx.compose.runtime.key
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.snapshotFlow
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.role
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.flow.collect
import java.net.HttpURLConnection
import java.net.URL
import java.util.concurrent.Executors

/** Main's native application host; the stable launcher dispatches here for Main builds. */
class MainComposeActivity : ComponentActivity(), BackendService.Listener {
    private var status by mutableStateOf("等待设备内服务…")
    private var input by mutableStateOf("")
    private var thinkingEnabled by mutableStateOf(true)
    private val sessionMachines = mutableMapOf<String, ChatStateMachine>()
    private val sessionStates = mutableStateMapOf<String, ChatUiState>()
    private val sessionQuestions = mutableMapOf<String, PendingQuestion>()
    private val streamClosers = mutableMapOf<String, () -> Unit>()
    private var unreadCompletedSessions by mutableStateOf<Set<String>>(emptySet())
    private fun machineFor(id: String): ChatStateMachine = sessionMachines.getOrPut(id) { ChatStateMachine() }
    private fun stateFor(id: String): ChatUiState = sessionStates[id] ?: ChatUiState()
    private val chatState: ChatUiState get() = stateFor(conversationId)
    private val mainHandler by lazy { android.os.Handler(android.os.Looper.getMainLooper()) }
    private var connectedPort by mutableStateOf(0)
    private var pageNavigation by mutableStateOf(MainPageNavigation.root())
    private var activeTab by mutableStateOf(WorkspaceTab.CHAT)
    private var lookupInitialQuery by mutableStateOf("")
    private var selectedTrainChip by mutableStateOf<String?>(null)
    private var ocrExtractedEntities by mutableStateOf<OcrExtractedEntities?>(null)
    private var pendingCameraOcrMode by mutableStateOf(false)
    private val pageDrafts = mutableStateMapOf<String, UiContextPayload>()
    private var pendingUiContext: UiContextPayload?
        get() = pageDrafts[conversationId]
        set(value) {
            if (value == null) pageDrafts.remove(conversationId) else pageDrafts[conversationId] = value
        }
    private var memorySettings by mutableStateOf<MemorySettings?>(null)
    private var excludedMemoryIds by mutableStateOf<Set<String>>(emptySet())
    private var assistantProfile by mutableStateOf(AssistantProfile())
    private var backendReady by mutableStateOf(false)
    private var startupFailedDetail by mutableStateOf<String?>(null)
    private var settingsKeyError by mutableStateOf(false)
    private lateinit var conversationStore: ConversationStore
    private var conversationId by mutableStateOf("")
    private var conversationRevision by mutableStateOf(0)
    private lateinit var settingsRepository: MainSettingsRepository
    private var pendingExport: String? = null
    private var pendingAgentExport: ByteArray? = null
    private var previousAgentTheme: String? = null
    private var pendingImportConversationId: String? = null
    private var pendingCameraPath: String? = null
    private lateinit var attachmentStore: AttachmentStore
    private val agentFiles = mutableStateMapOf<String, org.json.JSONObject>()
    private val busy: Boolean get() = chatState.busy
    private val io = Executors.newSingleThreadExecutor()
    private val streamIo = Executors.newCachedThreadPool()
    private val titleIo = Executors.newSingleThreadExecutor()
    private val titleJobs = mutableSetOf<String>()
    @Volatile private var titleClient: ConversationTitleClient? = null
    private var backendService: BackendService? = null
    private var bound = false
    private var repository: ChatRepository? = null
    private val connection = object : ServiceConnection {
        override fun onServiceConnected(name: ComponentName?, binder: IBinder?) {
            backendService = (binder as BackendService.LocalBinder).service()
            backendService?.addListener(this@MainComposeActivity)
        }
        override fun onServiceDisconnected(name: ComponentName?) { backendService = null }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        // Compose owns safe-area and IME consumption on every supported Android version.
        enableEdgeToEdge()
        pendingImportConversationId = savedInstanceState?.getString("pending_import_conversation")
        pendingCameraPath = savedInstanceState?.getString("pending_camera_path")
        pageNavigation = MainPageNavigation.restore(savedInstanceState?.getStringArrayList(STATE_PAGE_STACK))
        if (intent.getBooleanExtra("open_update_settings", false)) {
            pageNavigation = pageNavigation.navigateTo(MainPage.SETTINGS)
            UpdateTasks.get(this).focus(intent.getStringExtra("update_focus").orEmpty())
            intent.removeExtra("open_update_settings")
        }
        settingsRepository = MainSettingsRepository(this)
        NativeColors.preference = settingsRepository.theme()
        NativeColors.systemDark = (resources.configuration.uiMode and android.content.res.Configuration.UI_MODE_NIGHT_MASK) == android.content.res.Configuration.UI_MODE_NIGHT_YES
        conversationStore = ConversationStore(this)
        attachmentStore = AttachmentStore(this)
        val drafts = conversationStore.draftAttachments()
        agentFiles.putAll(drafts)
        io.execute {
            conversationStore.all().forEach { conversation ->
                runCatching { attachmentStore.cleanup(conversation.id, conversation.requestReferences(),
                    listOfNotNull(drafts[conversation.id])) }
            }
        }
        conversationId = (conversationStore.current() ?: conversationStore.create()).id
        input = conversationStore.draft(conversationId)
        setContent {
            CompositionLocalProvider(LocalUriHandler provides object : UriHandler {
                override fun openUri(uri: String) {
                    runCatching { AppLinkBrowser.open(this@MainComposeActivity, uri) }
                        .onFailure { Toast.makeText(this@MainComposeActivity, "链接未能打开，请检查浏览器", Toast.LENGTH_SHORT).show() }
                }
            }) {
            BackHandler(enabled = backendReady && pageNavigation.canGoBack) {
                navigateBackOrDelegateToActivity()
            }
            if (!backendReady) {
                StartupSplashScreen(errorDetail = startupFailedDetail)
            } else AnimatedContent(
                targetState = pageNavigation,
                modifier = Modifier.fillMaxSize().background(RailTheme.canvas),
                transitionSpec = { RailMotion.pageTransition(forward = targetState.depth >= initialState.depth) },
                contentKey = { nav -> if (nav.current == MainPage.HISTORY) MainPage.CHAT else nav.current },
                label = "main-page",
            ) { nav -> when (nav.current) {
                MainPage.RAIL_CODE_LOOKUP -> {
                    RailCodeLookupScreen(
                        baseUrl = if (connectedPort > 0) "http://127.0.0.1:$connectedPort" else null,
                        initialQuery = lookupInitialQuery,
                        onBack = { lookupInitialQuery = ""; navigateBackOrDelegateToActivity() },
                        onAskSchedule = { draft ->
                            input = draft
                            lookupInitialQuery = ""
                            activeTab = WorkspaceTab.CHAT
                            pageNavigation = MainPageNavigation.root()
                        },
                        onAskTicket = { draft ->
                            input = draft
                            lookupInitialQuery = ""
                            activeTab = WorkspaceTab.CHAT
                            pageNavigation = MainPageNavigation.root()
                        },
                    )
                }
                MainPage.MEMORY -> {
                    Column(Modifier.fillMaxSize().background(RailTheme.canvas).windowInsetsPadding(WindowInsets.safeDrawing)) {
                        RailTopBar(
                            title = "个人记忆",
                            modifier = Modifier.padding(horizontal = 12.dp),
                            onBack = { navigateBackOrDelegateToActivity() },
                        )
                        Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(16.dp)) {
                            if (connectedPort > 0) PersonalMemorySection(
                                settings = settingsRepository,
                                baseUrl = "http://127.0.0.1:$connectedPort",
                                sessionId = conversationId,
                                assistantName = assistantProfile.name,
                                onSettingsChanged = { memorySettings = it },
                            )
                            else BasicText("正在连接设备内服务…", style = RailTheme.bodyStyle(RailTheme.inkSecondary))
                        }
                    }
                }
                MainPage.ASSISTANT_PROFILE -> {
                    Column(Modifier.fillMaxSize().background(RailTheme.canvas).windowInsetsPadding(WindowInsets.safeDrawing)) {
                        RailTopBar(
                            title = "助手与人格",
                            modifier = Modifier.padding(horizontal = 12.dp),
                            onBack = { navigateBackOrDelegateToActivity() },
                        )
                        Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(16.dp)) {
                            if (connectedPort > 0) AssistantProfileSection(
                                baseUrl = "http://127.0.0.1:$connectedPort",
                                onOpenPersonalityEditor = { pageNavigation = pageNavigation.navigateTo(MainPage.PERSONALITY_EDITOR) },
                                onProfileChanged = { assistantProfile = it },
                            )
                        }
                    }
                }
                MainPage.PERSONALITY_EDITOR -> {
                    if (connectedPort > 0) PersonalityEditorScreen(
                        baseUrl = "http://127.0.0.1:$connectedPort",
                        onBack = { navigateBackOrDelegateToActivity() },
                    ) else Box(Modifier.fillMaxSize().background(RailTheme.canvas).windowInsetsPadding(WindowInsets.safeDrawing), contentAlignment = androidx.compose.ui.Alignment.Center) {
                        BasicText("正在连接设备内服务…", style = RailTheme.bodyStyle(RailTheme.inkSecondary))
                    }
                }
                MainPage.SETTINGS -> {
                Column(Modifier.fillMaxSize().background(NativeColors.background).windowInsetsPadding(WindowInsets.safeDrawing)) {
                    val port = connectedPort
                    if (port > 0) MainSettingsScreen(
                        repository = settingsRepository,
                        client = SettingsClient("http://127.0.0.1:$port"),
                        onBack = { navigateBackOrDelegateToActivity() },
                        onSaved = { pageNavigation = MainPageNavigation.root() },
                        onCopy = { text ->
                            (getSystemService(CLIPBOARD_SERVICE) as? ClipboardManager)?.setPrimaryClip(ClipData.newPlainText("RailFanAI", text))
                        },
                        onPaste = {
                            val clipboard = getSystemService(CLIPBOARD_SERVICE) as? ClipboardManager
                            if (clipboard?.hasPrimaryClip() == true) clipboard.primaryClip?.getItemAt(0)?.coerceToText(this@MainComposeActivity)?.toString().orEmpty() else ""
                        },
                        keyError = settingsKeyError,
                        onKeyEdited = { settingsKeyError = false },
                        onShare = { text ->
                            startActivity(Intent.createChooser(Intent(Intent.ACTION_SEND).setType("text/plain").putExtra(Intent.EXTRA_TEXT, text), "分享"))
                        },
                        onExport = { text -> exportSettings(text) },
                        onOpenUrl = { url -> startActivity(Intent(Intent.ACTION_VIEW, android.net.Uri.parse(url))) },
                        onOpenSetupUrl = { url -> ProviderGuideBrowser.open(this@MainComposeActivity, url) },
                        onThemeChanged = { NativeColors.preference = it },
                        onOpenPersonalityEditor = { pageNavigation = pageNavigation.navigateTo(MainPage.PERSONALITY_EDITOR) },
                        onAssistantProfileChanged = { assistantProfile = it },
                    ) else BasicText("正在连接设备内服务…")
                }
                }
                MainPage.CHAT, MainPage.HISTORY -> Box(Modifier.fillMaxSize()) {
                val baseUrl = if (connectedPort > 0) "http://127.0.0.1:$connectedPort" else null
                androidx.compose.runtime.LaunchedEffect(baseUrl, pageNavigation) {
                    if (baseUrl != null && pageNavigation.current == MainPage.CHAT) {
                        io.execute {
                            val memory = runCatching { MemoryV2Repository(baseUrl).getSettings() }.getOrNull()
                            val profile = runCatching { AssistantProfileRepository(baseUrl).getProfile() }.getOrNull()
                            runOnUiThread {
                                if (memory != null) memorySettings = memory
                                if (profile != null) assistantProfile = profile
                            }
                        }
                    }
                }
                val railLogRepo = androidx.compose.runtime.remember(baseUrl) { RailLogRepository(this@MainComposeActivity, baseUrl) }
                Column(Modifier.fillMaxSize().background(RailTheme.canvas).windowInsetsPadding(WindowInsets.safeDrawing)) {
                Box(Modifier.weight(1f).fillMaxWidth()) {
                AnimatedContent(activeTab, Modifier.fillMaxSize(), transitionSpec = { RailMotion.tabTransition() }, label = "workspace-tab") { tab -> when (tab) {
                WorkspaceTab.CHAT -> key(conversationId) {
                // Share one committed snapshot across keystrokes and streaming frames.
                // The file revision includes changes made by settings and the retained WebView.
                val fileRevision by conversationStore.fileRevision.collectAsState()
                val conversation = remember(conversationId, fileRevision) { conversationStore.find(conversationId) }
                val thinkingCollapsed = remember(fileRevision) { settingsRepository.thinkingCollapsed() }
                if (conversation == null) {
                    LaunchedEffect(conversationId, fileRevision) {
                        val replacement = conversationStore.current() ?: return@LaunchedEffect
                        if (replacement.id != conversationId) {
                            if (busy) stopQueryFor(conversationId, persist = false)
                            conversationId = replacement.id
                            input = conversationStore.draft(replacement.id)
                        }
                    }
                }
                MainChatScreen(
                status = status,
                connected = connectedPort > 0,
                photoBackendUrl = baseUrl,
                chatState = chatState,
                messages = conversation?.messages.orEmpty(),
                showLiveReply = sessionQuestions[conversationId]?.let { question ->
                    val latest = conversation?.messages?.lastOrNull()
                    if (chatState.phase == ChatPhase.STOPPED) {
                        latest?.role == "assistant" && latest.meta?.optString("request_ref") == question.requestRef
                    } else question.matches(latest)
                } != false,
                conversationTokens = conversation?.totalTokens ?: 0L,
                input = input,
                onInputChange = { input = it },
                thinkingEnabled = thinkingEnabled,
                onThinkingEnabledChange = { thinkingEnabled = it },
                thinkingDefaultCollapsed = thinkingCollapsed,
                pendingAttachment = agentFiles[conversationId]?.let { file ->
                    val bytes = file.optLong("size")
                    PendingAttachment(file.optString("name"), bytes, AppAgent.isImage(file.optString("name"), file.optString("mime")))
                },
                onImportAttachment = { imagesOnly -> openAgentImport(imagesOnly) },
                onTakePhoto = { openAgentCamera() },
                onRemoveAttachment = { if (!busy) { agentFiles.remove(conversationId); conversationStore.saveDraftAttachment(conversationId, null); status = "附件已移除" } },
                onOpenHistory = { pageNavigation = pageNavigation.navigateTo(MainPage.HISTORY) },
                onRailCodeLookup = { lookupInitialQuery = ""; pageNavigation = pageNavigation.navigateTo(MainPage.RAIL_CODE_LOOKUP) },
                onNewConversation = { openNewConversation() },
                onBack = { navigateBackOrDelegateToActivity() },
                onSubmit = { submitQuery() },
                onStop = { stopQuery() },
                onReadingChange = { reading ->
                    val sm = machineFor(conversationId)
                    if (sm.state.reading != reading) {
                        sm.setReading(reading)
                        sessionStates[conversationId] = sm.state
                    }
                },
                onAction = { action, prompt, preserve -> submitQuery(prompt, action, preserve) },
                onRetry = { retryLatestRequest(chatState.query) },
                onSettings = { category ->
                    settingsKeyError = category == "auth"
                    pageNavigation = pageNavigation.navigateTo(MainPage.SETTINGS)
                },
                onCopy = { text ->
                    (getSystemService(CLIPBOARD_SERVICE) as? ClipboardManager)?.setPrimaryClip(ClipData.newPlainText("RailFanAI", text))
                },
                onShare = { text ->
                    val share = Intent(Intent.ACTION_SEND).apply {
                        type = "text/plain"
                        putExtra(Intent.EXTRA_TEXT, text)
                    }
                    startActivity(Intent.createChooser(share, "分享回复"))
                },
                onRegenerate = { query -> submitQuery(query) },
                onRegenerateMessage = { message -> regenerateMessage(message, conversation?.messages.orEmpty()) },
                onEditUserMessage = ::editUserMessage,
                onRetryQuery = { query -> retryLatestRequest(query) },
                onFollowup = { draft -> input = draft },
                onTrainTap = { code -> selectedTrainChip = code },
                onSaveRailLogEntry = { entry ->
                    io.execute {
                        runCatching { railLogRepo.addEntry(entry) }
                        runOnUiThread {
                            Toast.makeText(this@MainComposeActivity, "已记入运转本：${entry.trainCode}", Toast.LENGTH_SHORT).show()
                        }
                    }
                },
                pendingUiContext = pendingUiContext,
                onClearUiContext = { pendingUiContext = null },
                memorySessionId = conversationId,
                excludedMemoryIds = excludedMemoryIds,
                onToggleExcludeMemory = { id ->
                    excludedMemoryIds = if (id in excludedMemoryIds) excludedMemoryIds - id else excludedMemoryIds + id
                },
                onClearExcludedMemories = { excludedMemoryIds = emptySet() },
                assistantProfile = assistantProfile,
                onOpenAssistantProfile = { pageNavigation = pageNavigation.navigateTo(MainPage.ASSISTANT_PROFILE) },
                applySystemInsets = false,
                ) }
                WorkspaceTab.TOOLS -> ToolsWorkbenchScreen(
                    onSettings = { pageNavigation = pageNavigation.navigateTo(MainPage.SETTINGS) },
                    onCardAction = { action, prompt, preserve ->
                        if (submitQuery(prompt, action, preserve)) activeTab = WorkspaceTab.CHAT
                        else if (busy) Toast.makeText(this@MainComposeActivity, "请等待当前回答结束后再查询", Toast.LENGTH_SHORT).show()
                    },
                    baseUrl = baseUrl,
                    onOpenRailCodeLookup = { lookupInitialQuery = ""; pageNavigation = pageNavigation.navigateTo(MainPage.RAIL_CODE_LOOKUP) },
                    onAskWithContext = { draft, ctx ->
                        pendingUiContext = ctx
                        input = draft
                        activeTab = WorkspaceTab.CHAT
                    },
                    onTrainTap = { code -> selectedTrainChip = code },
                    onOpenCameraOcr = {
                        pendingCameraOcrMode = true
                        openAgentCamera()
                    },
                    applySystemInsets = false,
                )
                WorkspaceTab.RAILLOG -> RailLogScreen(
                    repository = railLogRepo,
                    onAskAiToLog = { draft ->
                        input = draft
                        activeTab = WorkspaceTab.CHAT
                    },
                    onAskWithContext = { draft, ctx ->
                        pendingUiContext = ctx
                        input = draft
                        activeTab = WorkspaceTab.CHAT
                    },
                    onTrainTap = { code -> selectedTrainChip = code },
                    onOpenCameraOcr = {
                        pendingCameraOcrMode = true
                        openAgentCamera()
                    },
                    applySystemInsets = false,
                )
                } }
                }
                ImeAwareWorkspaceBottomBar(
                    selected = activeTab,
                    onSelect = { activeTab = it },
                )
                }
                selectedTrainChip?.let { code ->
                    TrainChipSheet(
                        trainCode = code,
                        onDismiss = { selectedTrainChip = null },
                        onLookupAlias = { target ->
                            selectedTrainChip = null
                            lookupInitialQuery = target
                            pageNavigation = pageNavigation.navigateTo(MainPage.RAIL_CODE_LOOKUP)
                        },
                        onAskSchedule = { draft ->
                            selectedTrainChip = null
                            input = draft
                            activeTab = WorkspaceTab.CHAT
                        },
                        onAskRouting = { draft ->
                            selectedTrainChip = null
                            input = draft
                            activeTab = WorkspaceTab.CHAT
                        },
                        onAskTicket = { draft ->
                            selectedTrainChip = null
                            input = draft
                            activeTab = WorkspaceTab.CHAT
                        },
                        onLogTrip = { draft ->
                            selectedTrainChip = null
                            input = draft
                            activeTab = WorkspaceTab.CHAT
                        },
                    )
                }
                ocrExtractedEntities?.let { entities ->
                    OcrEntitySheet(
                        entities = entities,
                        onDismiss = { ocrExtractedEntities = null },
                        onAskRouting = { draft ->
                            ocrExtractedEntities = null
                            input = draft
                            activeTab = WorkspaceTab.CHAT
                        },
                        onAskSchedule = { draft ->
                            ocrExtractedEntities = null
                            input = draft
                            activeTab = WorkspaceTab.CHAT
                        },
                        onLookupAlias = { code ->
                            ocrExtractedEntities = null
                            lookupInitialQuery = code
                            pageNavigation = pageNavigation.navigateTo(MainPage.RAIL_CODE_LOOKUP)
                        },
                        onLogTrip = { entry ->
                            ocrExtractedEntities = null
                            io.execute {
                                runCatching { railLogRepo.addEntry(entry) }
                                    .onSuccess { runOnUiThread { Toast.makeText(this@MainComposeActivity, "已记入运转本：${entry.trainCode}", Toast.LENGTH_SHORT).show() } }
                                    .onFailure { err -> runOnUiThread { Toast.makeText(this@MainComposeActivity, err.message ?: "记录失败", Toast.LENGTH_SHORT).show() } }
                            }
                        },
                        onSendToAi = { draft ->
                            ocrExtractedEntities = null
                            input = draft
                            activeTab = WorkspaceTab.CHAT
                        },
                    )
                }
                AnimatedVisibility(pageNavigation.current == MainPage.HISTORY, enter = fadeIn(tween(160)), exit = fadeOut(tween(140))) {
                    HistoryScreen(
                        store = conversationStore, currentId = conversationId, revision = conversationRevision,
                        onBack = { if (pageNavigation.current == MainPage.HISTORY) navigateBackOrDelegateToActivity() },
                        onCreate = createFromHistory@{
                            if (pageNavigation.current != MainPage.HISTORY) return@createFromHistory
                            openNewConversation()
                        },
                        onSelect = selectFromHistory@{ id ->
                            if (pageNavigation.current != MainPage.HISTORY) return@selectFromHistory
                            // Keep any running generation in the previous conversation alive in the background.
                            saveCurrentDraft()
                            conversationStore.select(id)
                            conversationId = id
                            unreadCompletedSessions = unreadCompletedSessions - id
                            conversationRevision++
                            input = conversationStore.draft(id)
                            pageNavigation = MainPageNavigation.root()
                        },
                        onRename = { id, title -> conversationStore.rename(id, title); conversationRevision++ },
                        onDelete = deleteFromHistory@{ id ->
                            val removed = runCatching {
                                if (conversationId != id) saveCurrentDraft()
                                conversationStore.delete(id)
                            }
                            if (removed.isFailure) {
                                Toast.makeText(this@MainComposeActivity, "对话删除失败，请检查本机存储后重试。", Toast.LENGTH_LONG).show()
                                return@deleteFromHistory
                            }
                            if (stateFor(id).busy) stopQueryFor(id, persist = false)
                            sessionMachines.remove(id)
                            sessionStates.remove(id)
                            sessionQuestions.remove(id)
                            unreadCompletedSessions = unreadCompletedSessions - id
                            if (baseUrl != null) retryMemoryRetractions(baseUrl, notifyPending = true)
                            pageDrafts.remove(id)
                            agentFiles.remove(id)
                            io.execute { runCatching { attachmentStore.deleteConversation(id) } }
                            conversationId = conversationStore.currentId()
                            input = conversationStore.draft(conversationId)
                            conversationRevision++
                        },
                        onSettings = { pageNavigation = pageNavigation.navigateTo(MainPage.SETTINGS) },
                        onMemory = { pageNavigation = pageNavigation.navigateTo(MainPage.MEMORY) },
                        onAssistantProfile = { pageNavigation = pageNavigation.navigateTo(MainPage.ASSISTANT_PROFILE) },
                        onRailCodeLookup = { pageNavigation = pageNavigation.navigateTo(MainPage.RAIL_CODE_LOOKUP) },
                        assistantProfile = assistantProfile,
                        baseUrl = baseUrl,
                        busyConversationIds = sessionStates.filterValues { it.busy }.keys,
                        unreadConversationIds = unreadCompletedSessions,
                        onHelp = { startActivity(Intent(Intent.ACTION_VIEW, android.net.Uri.parse(HELP_URL))) },
                    )
                }
                }
            } }
        }
        }
        val intent = Intent(this, BackendService::class.java)
        startService(intent)
        bound = bindService(intent, connection, Context.BIND_AUTO_CREATE)
    }

    private fun navigateBackOrDelegateToActivity() {
        val previous = pageNavigation.pop()
        if (previous != null) {
            pageNavigation = previous
        } else {
            onBackPressedDispatcher.onBackPressed()
        }
    }

    private fun saveCurrentDraft() {
        if (::conversationStore.isInitialized) conversationStore.saveDraft(conversationId, input)
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        if (intent.getBooleanExtra("open_update_settings", false)) {
            pageNavigation = pageNavigation.navigateTo(MainPage.SETTINGS)
            UpdateTasks.get(this).focus(intent.getStringExtra("update_focus").orEmpty())
            intent.removeExtra("open_update_settings")
        }
    }

    override fun onPause() {
        saveCurrentDraft()
        super.onPause()
    }

    override fun onSaveInstanceState(outState: Bundle) {
        saveCurrentDraft()
        outState.putStringArrayList(STATE_PAGE_STACK, ArrayList(pageNavigation.savedPages()))
        outState.putString("pending_import_conversation", pendingImportConversationId)
        outState.putString("pending_camera_path", pendingCameraPath)
        super.onSaveInstanceState(outState)
    }

    override fun onBackendStage(stage: String) {
        // 启动阶段由纯净启动页承接，不向用户暴露内部步骤文案。
    }

    override fun onBackendReady(port: Int, selfCheck: String) {
        io.execute {
            val base = "http://127.0.0.1:$port"
            val probe = runCatching {
                val connection = URL("$base/health").openConnection() as HttpURLConnection
                connection.connectTimeout = 3000
                connection.readTimeout = 3000
                try {
                    val code = connection.responseCode
                    check(code == 200) { "HTTP $code" }
                } finally { connection.disconnect() }
            }
            val memory = if (probe.isSuccess) runCatching { MemoryV2Repository(base).getSettings() }.getOrNull() else null
            val profile = if (probe.isSuccess) runCatching { AssistantProfileRepository(base).getProfile() }.getOrNull() else null
            runOnUiThread {
                if (probe.isSuccess) {
                    repository = ChatRepository(base, applicationContext)
                    connectedPort = port
                    memorySettings = memory
                    retryMemoryRetractions(base, notifyPending = memory?.enabled == true)
                    if (profile != null) assistantProfile = profile
                    startupFailedDetail = null
                    status = ""
                    backendReady = true
                } else {
                    connectedPort = 0
                    startupFailedDetail = probe.exceptionOrNull()?.message ?: "服务连接失败"
                }
            }
        }
    }

    override fun onBackendFailed(detail: String) {
        startupFailedDetail = detail
    }

    private fun retryMemoryRetractions(base: String, notifyPending: Boolean = false) {
        if (streamIo.isShutdown) return
        streamIo.execute {
            val delivered = conversationStore.memoryRetractions.deliver(MemoryV2Repository(base)::retractSources)
            if (!delivered && notifyPending) runOnUiThread {
                if (!isDestroyed) Toast.makeText(this, "自动记忆撤回待完成，下次发送或启动时会重试。", Toast.LENGTH_LONG).show()
            }
        }
    }

    private fun openNewConversation() {
        val current = conversationStore.find(conversationId)
        if (!busy && current?.messages?.isEmpty() == true) {
            Toast.makeText(this, "已在新对话中", Toast.LENGTH_SHORT).show()
            pageNavigation = MainPageNavigation.root()
            return
        }
        // Keep any in-flight generation in the previous conversation running in the background.
        saveCurrentDraft()
        conversationId = conversationStore.pendingOrCreate().id
        conversationRevision++
        input = conversationStore.draft(conversationId)
        pageNavigation = MainPageNavigation.root()
    }

    private class AttachmentInputException(cause: Throwable) : IllegalStateException("原附件已丢失或损坏，请重新导入后发送；本次未发送请求。", cause)

    private fun retryLatestRequest(query: String) {
        val previous = conversationStore.find(conversationId)?.messages.orEmpty()
            .lastOrNull { it.role == "assistant" && it.meta?.optString("query") == query }
        if (previous != null) regenerateMessage(previous) else submitQuery(query)
    }

    private fun regenerateMessage(
        message: StoredMessage,
        messages: List<StoredMessage> = conversationStore.find(conversationId)?.messages.orEmpty(),
    ) {
        if (busy) return
        val msgIndex = messages.indexOfLast { it.role == "assistant" && it.sameMessage(message) }
        if (msgIndex < 0) { showChangedConversation(); return }
        val truncateAt = if (msgIndex > 0 && messages[msgIndex - 1].role == "user") msgIndex - 1 else msgIndex
        val ref = message.meta?.optString("request_ref").orEmpty()
        if (ref.isNotBlank()) {
            runCatching { attachmentStore.request(conversationId, ref) }
                .onSuccess { submitQuery(replay = it, truncateFromIndex = truncateAt, editSnapshot = messages) }
                .onFailure { status = it.message ?: "原请求无法恢复，请重新导入附件后发送。"; Toast.makeText(this, status, Toast.LENGTH_LONG).show() }
        } else {
            val query = message.meta?.optString("query").orEmpty()
                .ifBlank { if (msgIndex > 0 && messages[msgIndex - 1].role == "user") messages[msgIndex - 1].content else "" }
            if (query.isBlank()) { status = "旧回复缺少原提问，无法重新生成。"; return }
            if (AppAgent.requiresReimport(messages, query)) {
                status = "旧版未保存原附件，请重新导入后发送。"; Toast.makeText(this, status, Toast.LENGTH_LONG).show(); return
            }
            // Old plain-text replies must never borrow the current attachment draft.
            val legacy = org.json.JSONObject().put("message", query).put("attachments", org.json.JSONArray())
            messages[truncateAt].takeIf { it.role == "user" }?.let {
                legacy.put("memory_source_id", memorySourceIdentity(conversationId, it))
            }
            submitQuery(replay = legacy, truncateFromIndex = truncateAt, editSnapshot = messages)
        }
    }

    private fun showChangedConversation() {
        status = "对话内容已更新，请查看最新消息后重试。"
        Toast.makeText(this, status, Toast.LENGTH_LONG).show()
    }

    private fun editUserMessage(messageIndex: Int, newContent: String, messages: List<StoredMessage>): Boolean {
        if (busy) return false
        val clean = newContent.trim()
        if (clean.isEmpty()) return false
        if (messageIndex !in messages.indices || messages[messageIndex].role != "user") return false
        val target = messages[messageIndex]
        val ref = target.meta?.optString("request_ref").orEmpty()
        val original = if (ref.isNotBlank()) runCatching { attachmentStore.request(conversationId, ref) }.getOrNull() else null
        val attachments = if (ref.isNotBlank()) {
            original?.optJSONArray("attachments")
                ?: target.meta?.optJSONArray("attachments")
                ?: org.json.JSONArray()
        } else {
            target.meta?.optJSONArray("attachments") ?: org.json.JSONArray()
        }
        val editReplay = org.json.JSONObject()
            .put("message", clean)
            .put("attachments", attachments)
            .put("memory_source_id", editedMemorySource(conversationId, messages, messageIndex, clean, original))
        original?.optJSONObject("ui_context")?.let { editReplay.put("ui_context", it) }
        return submitQuery(replay = editReplay, truncateFromIndex = messageIndex, editSnapshot = messages)
    }

    private fun beginLocalAction(id: String, query: String): PendingQuestion? {
        val question = PendingQuestion(query)
        if (!conversationStore.commitUserTurn(id, query, question.userMeta(), clearDraft = true)) {
            showChangedConversation()
            return null
        }
        input = ""
        sessionQuestions.remove(id)
        val machine = machineFor(id)
        machine.reset()
        sessionStates[id] = machine.state
        conversationRevision++
        return question
    }

    private fun saveLocalAnswer(id: String, question: PendingQuestion, answer: String) {
        if (conversationStore.commitReply(id, question, answer, org.json.JSONObject().put("intent", "app_action")) != ReplyPlacement.STALE) {
            conversationRevision++
        }
    }

    /** Editors keep their draft until this returns true for a committed question. */
    private fun submitQuery(
        retryQuery: String? = null,
        displayAction: org.json.JSONObject? = null,
        preserveResults: Boolean = false,
        replay: org.json.JSONObject? = null,
        truncateFromIndex: Int? = null,
        editSnapshot: List<StoredMessage>? = null,
    ): Boolean {
        val query = (replay?.optString("message") ?: retryQuery ?: input).trim()
        if (query.isEmpty() || busy) return false
        if (replay == null && retryQuery != null && displayAction == null && AppAgent.requiresReimport(conversationStore.find(conversationId)?.messages.orEmpty(), query)) {
            status = "该提问使用了附件，请重新导入后重新发送；不会改用当前附件。"
            Toast.makeText(this, "请重新导入原附件，再发送这条问题。", Toast.LENGTH_LONG).show()
            return false
        }
        if (replay == null && displayAction == null && query == "移除附件") {
            agentFiles.remove(conversationId); conversationStore.saveDraftAttachment(conversationId, null)
            input = ""; saveCurrentDraft(); status = "附件已移除"; return false
        }
        if (displayAction == null && replay == null && !agentFiles.containsKey(conversationId)) {
            val memoryCommand = Regex("^(?:请)?记住[：:]([\\s\\S]+)$").matchEntire(query)
            if (memoryCommand != null) {
                val base = if (connectedPort > 0) "http://127.0.0.1:$connectedPort" else null
                val memoText = memoryCommand.groupValues[1].trim()
                val reqConvId = conversationId
                val question = beginLocalAction(reqConvId, query) ?: return false
                if (base == null) {
                    saveLocalAnswer(reqConvId, question, "本地服务尚未就绪，暂无法保存记忆。")
                } else {
                    io.execute {
                        val answer = runCatching {
                            val res = MemoryV2Repository(base).createAndConfirm(
                                sessionId = reqConvId,
                                text = memoText,
                                kind = "note",
                                source = "user",
                                scope = "global",
                            )
                            "已保存到本机个人记忆（rev ${res.storeRevision}），可在设置中查看、总结、编辑或关闭。"
                        }.getOrElse { it.message ?: "记忆未保存，请到设置检查。" }
                        runOnUiThread { saveLocalAnswer(reqConvId, question, answer) }
                    }
                }
                return true
            }
            val theme = AppAgent.themeCommand(query)
            if (theme != null) {
                val curId = conversationId
                val question = beginLocalAction(curId, query) ?: return false
                val target = if (theme == "undo") previousAgentTheme else theme
                val answer = if (target == null) "没有可撤销的主题切换。" else {
                    val old = settingsRepository.theme()
                    settingsRepository.setTheme(target)
                    NativeColors.preference = target
                    previousAgentTheme = if (theme == "undo") null else old
                    if (theme == "undo") "已撤销主题切换。" else "已切换为${when (target) { "dark" -> "深色"; "light" -> "浅色"; else -> "跟随系统" }}模式。"
                }
                saveLocalAnswer(curId, question, answer)
                return true
            }
            if (AppAgent.importCommand(query)) {
                openAgentImport(query.contains("图片"))
                return false
            }
        }
        val client = repository ?: return false
        val requestBackendUrl = "http://127.0.0.1:$connectedPort"
        val requestConversationId = conversationId
        val savedAction = displayAction ?: replay?.optJSONObject("display_action")
        val attachmentRefs = replay?.optJSONArray("attachments") ?: org.json.JSONArray().also { refs ->
            if (savedAction == null) agentFiles[requestConversationId]?.let { refs.put(org.json.JSONObject(it.toString())) }
        }
        val requestContext = when {
            replay != null -> replay.optJSONObject("ui_context")?.let { UiContextPayload.restore(it) }
            retryQuery != null || savedAction != null -> null
            else -> pendingUiContext
        }
        val effectiveAction = savedAction
            ?: if (requestContext == null && attachmentRefs.length() == 0) railNewsAction(query) else null
        val newsOnly = effectiveAction?.optString("kind") == "rail_news"
        val fileOperation = effectiveAction == null && (AppAgent.fileCommand(query) || attachmentRefs.length() > 0)
        val sourceMessages = editSnapshot ?: conversationStore.find(requestConversationId)?.messages.orEmpty()
        val previous = if (truncateFromIndex != null) sourceMessages.take(truncateFromIndex.coerceIn(0, sourceMessages.size))
            else sourceMessages
        val priorMessages = if (newsOnly) emptyList() else previous
            .filter { it.role == "user" || (it.role == "assistant" && it.meta?.has("error") != true && it.meta?.optBoolean("stopped") != true) }
            .takeLast(20).map {
                val content = if (fileOperation && it.role == "assistant") {
                    listOfNotNull(it.content,
                        it.meta?.optJSONArray("displayResults")?.takeIf { data -> data.length() > 0 }?.let { data -> "[已展示的结构化结果]\n$data" },
                        it.meta?.optJSONArray("sources")?.takeIf { data -> data.length() > 0 }?.let { data -> "[来源]\n$data" },
                    ).joinToString("\n\n")
                } else if (it === previous.lastOrNull() && it.role == "assistant") {
                    railNewsHistory(it.content, it.meta?.optJSONArray("displayResults"))
                } else it.content
                ChatMessage(it.role, content)
            }
        val requestHistory = replay?.optJSONArray("history")?.let { saved ->
            (0 until saved.length()).map { index -> saved.getJSONObject(index).let { ChatMessage(it.getString("role"), it.getString("content")) } }
        } ?: priorMessages
        val spec = if (newsOnly) null else settingsRepository.requestLlmSpec()?.let { org.json.JSONObject(it.toString()) }
        replay?.optJSONArray("input_types")?.let { spec?.put("input_types", it) }
        // Always respect the user's live thinking toggle within the conversation (including regenerate/edit).
        val requestThinking = thinkingEnabled
        val memorySourceId = replay?.optString("memory_source_id")?.takeIf(String::isNotBlank)
            ?: java.util.UUID.randomUUID().toString()
        val snapshot = org.json.JSONObject().put("version", 1).put("message", query)
            .put("memory_source_id", memorySourceId)
            .put("history", org.json.JSONArray().also { rows -> requestHistory.forEach { rows.put(it.toJson()) } })
            .put("attachments", attachmentRefs).put("thinking_enabled", requestThinking)
            .put("input_types", spec?.optJSONArray("input_types") ?: org.json.JSONArray().put("text"))
        val attachedContext = requestContext.takeUnless { fileOperation || effectiveAction != null }
        attachedContext?.let { snapshot.put("ui_context", it.toJson()) }
        effectiveAction?.let { snapshot.put("display_action", it) }
        val requestRef = runCatching { attachmentStore.saveRequest(requestConversationId, snapshot) }.getOrElse {
            status = "无法保存请求，请检查本机存储后重试。"; Toast.makeText(this, status, Toast.LENGTH_LONG).show(); return false
        }
        val question = PendingQuestion(query, memorySourceId, requestRef)
        val clearDraft = retryQuery == null && replay == null
        val committed = runCatching {
            conversationStore.commitUserTurn(
                requestConversationId, query,
                question.userMeta()
                    .put("attachment_input", attachmentRefs.length() > 0).put("attachments", attachmentRefs),
                truncateAt = truncateFromIndex, expected = editSnapshot, clearDraft = clearDraft,
            )
        }
        if (committed.getOrNull() != true) {
            runCatching { attachmentStore.discardUncommittedRequest(requestConversationId, requestRef) }
            if (committed.isFailure) {
                status = "对话保存失败，请检查本机存储后重试。"
                Toast.makeText(this, status, Toast.LENGTH_LONG).show()
            } else showChangedConversation()
            return false
        }
        val sm = machineFor(requestConversationId)
        sessionQuestions[requestConversationId] = question
        conversationRevision++
        if (clearDraft) input = ""
        status = "正在查询…"
        val requestId = sm.begin(query, preserveResults = preserveResults)
        sessionStates[requestConversationId] = sm.state
        if (clearDraft && attachedContext != null) pendingUiContext = null
        val requestExcluded = excludedMemoryIds.toList()
        if (requestExcluded.isNotEmpty()) excludedMemoryIds = emptySet()
        val requestMemory = memorySettings
        val request = ChatStreamRequest(
            query,
            history = requestHistory,
            sessionId = requestConversationId,
            displayAction = effectiveAction,
            llmSpec = spec,
            memoryExcludeIds = requestExcluded,
            thinkingEnabled = requestThinking,
            uiContext = attachedContext,
            memorySourceId = memorySourceId,
        )
        // Coalesce high-frequency text/thinking SSE deltas at ~30fps so streaming & scrolling stay silky-smooth.
        val pending = ChatDeltaBuffer(requestId)
        val flushDeltas = Runnable {
            if (pending.flush(sm)) sessionStates[requestConversationId] = sm.state
        }
        streamClosers[requestId] = {
            mainHandler.removeCallbacks(flushDeltas)
            pending.flush(sm, close = true)
        }
        streamIo.execute {
            val response = runCatching {
                // Drain committed edits before using automatic memory, including retries after a restart.
                val mode = conversationStore.memoryRetractions.modeForTurn(
                    requestMemory, MemoryV2Repository(requestBackendUrl)::retractSources,
                    retryInBackground = { retryMemoryRetractions(requestBackendUrl) },
                    onMemorySkipped = { runOnUiThread {
                        if (!pending.closed && conversationId == requestConversationId) {
                            Toast.makeText(this, "旧记忆撤回待完成，本次已跳过记忆，下次会重试。", Toast.LENGTH_LONG).show()
                        }
                    } },
                )
                if (pending.closed) throw InterruptedException("Request cancelled")
                val files = runCatching { org.json.JSONArray().also { rows ->
                    for (index in 0 until attachmentRefs.length()) rows.put(attachmentStore.load(requestConversationId, attachmentRefs.getJSONObject(index)))
                } }.getOrElse { throw AttachmentInputException(it) }
                if (pending.closed || !conversationStore.isAwaitingReply(requestConversationId, question)) {
                    throw InterruptedException("Request cancelled")
                }
                client.stream(request.copy(memoryMode = mode, agentFiles = files.takeIf { it.length() > 0 }), requestId = requestId) { event ->
                    if (pending.closed) return@stream
                    val type = event.optString("type")
                    val chunk = event.streamText(type)
                    if (chunk != null) {
                        if (pending.append(type, chunk)) mainHandler.postDelayed(flushDeltas, 32L)
                        return@stream
                    }
                    runOnUiThread {
                        if (pending.closed) return@runOnUiThread
                        flushDeltas.run()
                        if (type == "agent_file" && sm.state.requestId == requestId && sm.state.busy) {
                            event.optJSONObject("file")?.let { file ->
                                runCatching {
                                    val name = file.getString("name")
                                    require(Regex("railfan-draft\\.(csv|md|json|ics)").matches(name))
                                    val bytes = android.util.Base64.decode(file.getString("content_base64"), android.util.Base64.DEFAULT)
                                    require(bytes.size <= 1024 * 1024)
                                    pendingAgentExport = bytes
                                    startActivityForResult(Intent(Intent.ACTION_CREATE_DOCUMENT).apply {
                                        addCategory(Intent.CATEGORY_OPENABLE)
                                        this.type = file.getString("mime")
                                        putExtra(Intent.EXTRA_TITLE, name)
                                    }, REQUEST_AGENT_EXPORT)
                                }.onFailure { if (conversationId == requestConversationId) status = "无法保存文件：${it.javaClass.simpleName}" }
                            }
                        }
                        val toolStep = when (type) {
                            "tool_call" -> ToolStep(
                                callId = event.optString("call_id").ifBlank { "tc_${sm.state.toolSteps.size + 1}" },
                                tool = event.optString("tool", "tool"),
                                label = event.optString("label").ifBlank { event.optString("tool", "工具查询") },
                                status = "running",
                                summary = event.optString("summary", ""),
                            )
                            "tool_result" -> ToolStepParser.parse(event)
                            else -> null
                        }
                        val cardObj = if (type == "display_result") event.optJSONObject("card") else null
                        val displayCard = cardObj?.let(DisplayResultParser::parseSingle)
                        val displayCardId = cardObj?.optString("card_id")?.takeIf(String::isNotBlank)
                        val memCtx = if (type == "memory_context") MemoryContextParser.parse(event) else null
                        val profileStr = if (type == "assistant_profile") event.optJSONObject("profile")?.toString() else null
                        val persStr = if (type == "assistant_personality") event.optJSONObject("personality")?.toString() else null
                        if (sm.onEvent(
                                requestId, type, event.optString("delta"),
                                event.optString("text"), event.optString("message"),
                                event.optString("stage"), event.optString("recognized"),
                                if (event.isNull("thinking")) "" else event.optString("thinking"),
                                toolStep = toolStep,
                                displayCard = displayCard,
                                displayCardId = displayCardId,
                                displayCardJson = cardObj,
                                memoryContext = memCtx,
                                assistantProfileJson = profileStr,
                                assistantPersonalityJson = persStr,
                            )) {
                            sessionStates[requestConversationId] = sm.state
                            if (conversationId == requestConversationId) {
                                if (type == "stage") status = "正在查询：${event.optString("stage")}"
                                else if (type == "tool_call" && toolStep != null) status = "正在执行：${toolStep.label}"
                            }
                        }
                    }
                }
            }
            runOnUiThread {
                streamClosers.remove(requestId)?.invoke()
                response.onSuccess { outcome ->
                    if (sm.complete(requestId, outcome)) {
                        val meta = org.json.JSONObject()
                            .put("thinking", outcome.thinking)
                            .put("intent", outcome.intent)
                            .put("sources", org.json.JSONArray(outcome.sources))
                            .put("displayResults", org.json.JSONArray(outcome.displayResultsJson))
                            .put("processLogs", org.json.JSONArray(outcome.processLogs))
                            .put("usage", outcome.usage)
                            .put("latencyMs", outcome.latencyMs)
                            .also { obj ->
                                if (outcome.toolSteps.isNotEmpty()) obj.put("toolSteps", ToolStepParser.toJsonArray(outcome.toolSteps))
                                outcome.answerPolicy?.let { obj.put("answerPolicy", it) }
                                outcome.memoryContext?.let { obj.put("memoryContext", it.toJson()) }
                                outcome.assistantProfile?.let { obj.put("assistant", it) }
                                outcome.assistantPersonality?.let { obj.put("personality", it) }
                            }
                        outcome.photoSpotJson?.let { meta.put("photoSpots", org.json.JSONObject(it)) }
                        if (outcome.error != null) {
                            meta.put("error", outcome.error).put("errorCategory", mainErrorCategory(outcome.error))
                            outcome.errorId?.let { meta.put("errorId", it) }
                            outcome.errorType?.let { meta.put("errorType", it) }
                        }
                        val consumed = if (outcome.intent == "file_tool" && replay == null) {
                            attachmentRefs.optJSONObject(0)?.optString("id")?.takeIf(String::isNotBlank)
                        } else null
                        val saved = finishQuery(requestConversationId, sm, outcome.answer, meta, outcome.error ?: "查询完成", consumed)
                        if (saved == ReplyPlacement.LATEST && consumed != null && agentFiles[requestConversationId]?.optString("id") == consumed) {
                            agentFiles.remove(requestConversationId)
                        }
                        if (saved != ReplyPlacement.STALE && outcome.error == null && !newsOnly) {
                            scheduleConversationTitle(requestConversationId, request.llmSpec)
                        }
                    }
                }.onFailure { error ->
                    val message = when (error) {
                        is MemoryRetractionPendingException -> error.message.orEmpty()
                        is AttachmentInputException -> error.message.orEmpty()
                        is ChatHttpException -> error.serverMessage?.let { "请求失败（HTTP ${error.statusCode}）：$it" } ?: "请求失败（HTTP ${error.statusCode}）"
                        else -> "连接失败，请重试（${error.javaClass.simpleName}）"
                    }
                    if (sm.fail(requestId, message)) {
                        val failMeta = org.json.JSONObject()
                            .put("thinking", sm.state.thinking)
                            .put("error", message)
                            .put("errorCategory", mainErrorCategory(message))
                        if (error is ChatHttpException) {
                            error.errorId?.let { failMeta.put("errorId", it) }
                            error.errorType?.let { failMeta.put("errorType", it) }
                        } else {
                            failMeta.put("errorType", error.javaClass.simpleName)
                        }
                        finishQuery(requestConversationId, sm, sm.state.answer, failMeta, message)
                    }
                }
            }
        }
        return true
    }

    /** Called only after the state machine accepts the request ID, including stop and failure. */
    private fun finishQuery(
        id: String,
        machine: ChatStateMachine,
        content: String,
        meta: org.json.JSONObject,
        completionStatus: String,
        consumedAttachmentId: String? = null,
    ): ReplyPlacement {
        val question = sessionQuestions[id]
        if (!meta.has("displayResults") && machine.state.streamedCards.isNotEmpty()) {
            meta.put("displayResults", org.json.JSONArray(machine.state.streamedCards.filterNotNull()))
        }
        val saved = runCatching {
            if (question == null) ReplyPlacement.STALE else conversationStore.commitReply(id, question, content, meta, consumedAttachmentId)
        }
        val placement = saved.getOrDefault(ReplyPlacement.STALE)
        if (placement != ReplyPlacement.STALE) {
            conversationRevision++
            if (id != conversationId && machine.state.phase != ChatPhase.STOPPED) {
                unreadCompletedSessions = unreadCompletedSessions + id
            }
        }
        // Never project results for a prior question onto another client's newer turn.
        if (placement != ReplyPlacement.LATEST) machine.reset()
        if (machine.state.phase != ChatPhase.STOPPED) sessionQuestions.remove(id)
        sessionStates[id] = machine.state
        if (id == conversationId) {
            status = when {
                saved.isFailure -> "回复保存失败，请检查本机存储后重试。"
                placement == ReplyPlacement.STALE -> "原提问已更新，已忽略旧回复。"
                placement == ReplyPlacement.EARLIER -> "回复已保存到原提问下方。"
                else -> completionStatus
            }
        }
        return placement
    }

    private fun scheduleConversationTitle(id: String, spec: org.json.JSONObject?) {
        if (connectedPort <= 0 || !conversationStore.needsGeneratedTitle(id) || !titleJobs.add(id)) return
        val snapshot = conversationStore.find(id) ?: run { titleJobs.remove(id); return }
        val client = ConversationTitleClient("http://127.0.0.1:$connectedPort")
        titleIo.execute {
            titleClient = client
            val result = runCatching { client.generate(snapshot.messages, spec) }
            if (titleClient === client) titleClient = null
            runOnUiThread {
                titleJobs.remove(id)
                if (!isDestroyed) result.onSuccess { generated ->
                    conversationStore.applyGeneratedTitle(id, generated.title, generated.tokens)
                    conversationRevision++
                }
            }
        }
    }

    private fun stopQuery() = stopQueryFor(conversationId, persist = true)

    private fun stopQueryFor(targetConversationId: String, persist: Boolean) {
        val sm = sessionMachines[targetConversationId] ?: return
        val id = sm.state.requestId ?: return
        streamClosers.remove(id)?.invoke()
        if (sm.stop(id)) {
            repository?.cancel(id)
            if (persist) {
                finishQuery(targetConversationId, sm, sm.state.answer, org.json.JSONObject()
                    .put("stopped", true).put("thinking", sm.state.thinking), "已停止生成")
            } else {
                sessionQuestions.remove(targetConversationId)
                sm.reset()
                sessionStates[targetConversationId] = sm.state
            }
        }
    }

    private fun openAgentCamera() {
        if (busy || pendingImportConversationId != null) return
        pendingImportConversationId = conversationId
        runCatching {
            val directory = java.io.File(cacheDir, "attachment-camera").apply { mkdirs() }
            val file = java.io.File.createTempFile("photo-", ".jpg", directory)
            pendingCameraPath = file.absolutePath
            val uri = androidx.core.content.FileProvider.getUriForFile(this, "$packageName.updates", file)
            startActivityForResult(Intent(android.provider.MediaStore.ACTION_IMAGE_CAPTURE).apply {
                putExtra(android.provider.MediaStore.EXTRA_OUTPUT, uri)
                clipData = ClipData.newRawUri("拍照导入", uri)
                addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_GRANT_WRITE_URI_PERMISSION)
            }, REQUEST_AGENT_CAMERA)
        }.onFailure {
            pendingCameraPath?.let { java.io.File(it).delete() }
            pendingCameraPath = null
            pendingImportConversationId = null
            status = "无法打开相机，请改用相册或文件导入。"
            Toast.makeText(this, status, Toast.LENGTH_LONG).show()
        }
    }

    private fun openAgentImport(imagesOnly: Boolean) {
        if (busy || pendingImportConversationId != null) return
        pendingImportConversationId = conversationId
        runCatching {
            startActivityForResult(Intent(Intent.ACTION_OPEN_DOCUMENT).apply {
                addCategory(Intent.CATEGORY_OPENABLE)
                type = if (imagesOnly) "image/*" else "*/*"
                putExtra(Intent.EXTRA_MIME_TYPES, if (imagesOnly) arrayOf("image/png", "image/jpeg", "image/webp", "image/gif")
                    else arrayOf("text/*", "application/json", "application/x-tex", "application/msword", "application/vnd.openxmlformats-officedocument.wordprocessingml.document", "application/rtf"))
            }, REQUEST_AGENT_IMPORT)
        }.onFailure { pendingImportConversationId = null; status = "无法打开文件选择器" }
    }

    private fun exportSettings(text: String) {
        pendingExport = text
        runCatching {
            startActivityForResult(Intent(Intent.ACTION_CREATE_DOCUMENT).apply {
                addCategory(Intent.CATEGORY_OPENABLE)
                type = "text/plain"
                putExtra(Intent.EXTRA_TITLE, "railfanai-settings.txt")
            }, REQUEST_EXPORT)
        }.onFailure { status = "无法打开系统文件保存界面：${it.javaClass.simpleName}" }
    }

    @Deprecated("Deprecated by Android, retained for the SAF result callback")
    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        super.onActivityResult(requestCode, resultCode, data)
        if (requestCode == REQUEST_AGENT_IMPORT || requestCode == REQUEST_AGENT_CAMERA) {
            val cameraFile = if (requestCode == REQUEST_AGENT_CAMERA) pendingCameraPath?.let { java.io.File(it) } else null
            val ocrMode = requestCode == REQUEST_AGENT_CAMERA && pendingCameraOcrMode
            val modelSupportsImage = settingsRepository.activeModelSupportsImage()
            val runLocalOcrFallback = ocrMode && !modelSupportsImage
            pendingCameraOcrMode = false
            pendingCameraPath = null
            val targetConversation = pendingImportConversationId
            pendingImportConversationId = null
            val uri = if (cameraFile != null) androidx.core.content.FileProvider.getUriForFile(this, "$packageName.updates", cameraFile) else data?.data
            if (resultCode != RESULT_OK || uri == null || targetConversation == null) {
                cameraFile?.delete()
                if (uri != null && cameraFile != null) revokeUriPermission(uri, Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_GRANT_WRITE_URI_PERMISSION)
                return
            }
            io.execute {
                var ocrExtracted: OcrExtractedEntities? = null
                val result = runCatching {
                    val name = contentResolver.query(uri, arrayOf(android.provider.OpenableColumns.DISPLAY_NAME), null, null, null)?.use {
                        if (it.moveToFirst()) it.getString(0) else null
                    } ?: "import.txt"
                    require(!name.contains('/') && !name.contains('\\')) { "文件名不能包含路径" }
                    val mime = contentResolver.getType(uri).orEmpty()
                    require(name.substringAfterLast('.', "").lowercase() in AppAgent.documentExtensions + AppAgent.imageExtensions) { "不支持的文件类型" }
                    val bytes = contentResolver.openInputStream(uri)?.use { stream ->
                        val output = java.io.ByteArrayOutputStream()
                        val buffer = ByteArray(8192)
                        while (true) {
                            val n = stream.read(buffer); if (n < 0) break
                            require(output.size() + n <= AppAgent.MAX_INPUT_BYTES) { "文件超过 8 MiB" }
                            output.write(buffer, 0, n)
                        }
                        output.toByteArray()
                    } ?: error("无法读取文件")
                    if (runLocalOcrFallback) {
                        val recognized = runCatching { ImageTextRecognizer.text(applicationContext, bytes) }.getOrDefault("")
                        ocrExtracted = OcrEntityExtractor.extract(recognized)
                    }
                    attachmentStore.saveAttachment(targetConversation, name, mime, bytes)
                }
                cameraFile?.let {
                    revokeUriPermission(uri, Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_GRANT_WRITE_URI_PERMISSION)
                    it.delete()
                }
                runOnUiThread {
                    result.onSuccess {
                        if (conversationStore.all().none { conversation -> conversation.id == targetConversation }) return@onSuccess
                        conversationStore.saveDraftAttachment(targetConversation, it)
                        agentFiles[targetConversation] = it
                        if (conversationId == targetConversation) {
                            if (AppAgent.importCommand(input.trim())) input = ""
                            saveCurrentDraft()
                        }
                        if (runLocalOcrFallback && ocrExtracted != null) {
                            ocrExtractedEntities = ocrExtracted
                        } else if (ocrMode && modelSupportsImage) {
                            if (conversationId == targetConversation && input.isBlank()) {
                                input = "请识别这张图片里的列车、车次或车票信息"
                                saveCurrentDraft()
                            }
                            activeTab = WorkspaceTab.CHAT
                            pageNavigation = MainPageNavigation.root()
                            status = "已附加 ${it.optString("name")}，将直接输入多模态模型识别。"
                            Toast.makeText(this, "图片已就绪，点击发送即可交给模型直接识别。", Toast.LENGTH_SHORT).show()
                        } else {
                            status = "已导入 ${it.optString("name")}；发送问题后处理，输入“移除附件”可清除。"
                            Toast.makeText(this, "附件已就绪，发送问题后处理。", Toast.LENGTH_SHORT).show()
                        }
                    }.onFailure {
                        status = "导入失败：请使用 8 MiB 内的 TXT/MD/TEX/CSV/JSON/DOC/DOCX/RTF 或 PNG/JPEG/WebP/GIF。"
                        Toast.makeText(this, status, Toast.LENGTH_LONG).show()
                    }
                }
            }
            return
        }
        if (requestCode == REQUEST_AGENT_EXPORT) {
            val bytes = pendingAgentExport; pendingAgentExport = null
            val uri = data?.data
            if (resultCode == RESULT_OK && bytes != null && uri != null) {
                runCatching {
                    val stream = contentResolver.openOutputStream(uri) ?: error("无法写入文件")
                    stream.use { it.write(bytes) }
                }.onSuccess { status = "文件已保存" }.onFailure { status = "文件保存失败" }
            } else status = "已取消保存，原文件未改动"
            return
        }
        if (requestCode != REQUEST_EXPORT) return
        val contents = pendingExport
        pendingExport = null
        val uri = data?.data ?: return
        if (resultCode != RESULT_OK || contents == null) return
        runCatching { contentResolver.openOutputStream(uri)?.use { it.write(contents.toByteArray(Charsets.UTF_8)) } }
            .onFailure { status = "导出失败：${it.javaClass.simpleName}" }
    }

    override fun onDestroy() {
        if (bound) {
            backendService?.removeListener(this)
            unbindService(connection)
        }
        repository?.cancel()
        titleClient?.cancel()
        titleIo.shutdownNow()
        streamIo.shutdownNow()
        io.shutdownNow()
        super.onDestroy()
    }

    companion object {
        private const val REQUEST_EXPORT = 8741
        private const val REQUEST_AGENT_IMPORT = 8742
        private const val REQUEST_AGENT_EXPORT = 8743
        private const val REQUEST_AGENT_CAMERA = 8744
        private const val STATE_PAGE_STACK = "main_page_stack"
        private const val HELP_URL = "https://github.com/OpenRailFanAI/OpenRailFanAI"
    }
}

/** Isolated IME-visibility observer so per-frame IME inset changes never recompose the chat screen. */
@Composable
private fun ImeAwareWorkspaceBottomBar(
    selected: WorkspaceTab,
    onSelect: (WorkspaceTab) -> Unit,
) {
    val ime = WindowInsets.ime
    val density = androidx.compose.ui.platform.LocalDensity.current
    val imeVisible by androidx.compose.runtime.remember(ime, density) {
        androidx.compose.runtime.derivedStateOf { ime.getBottom(density) > 0 }
    }
    AnimatedVisibility(
        visible = !imeVisible,
        enter = androidx.compose.animation.expandVertically(tween(140)) + fadeIn(tween(140)),
        exit = androidx.compose.animation.shrinkVertically(tween(100)) + fadeOut(tween(80)),
    ) {
        WorkspaceBottomBar(selected = selected, onSelect = onSelect)
    }
}

/**
 * Pure brand launch screen shown while the local backend initializes.
 * Shows only the brand logo and slogan — never exposes technical "正在启动…" stage strings.
 */
@Composable
private fun StartupSplashScreen(errorDetail: String?) {
    Box(
        modifier = Modifier
            .fillMaxSize()
            .background(RailTheme.canvas)
            .windowInsetsPadding(WindowInsets.safeDrawing)
            .padding(horizontal = 32.dp),
        contentAlignment = androidx.compose.ui.Alignment.Center,
    ) {
        if (errorDetail != null) {
            RailEmptyState(
                icon = "cloud-error",
                title = "服务启动失败",
                body = errorDetail,
                tone = RailTone.DANGER,
            )
        } else {
            Column(
                horizontalAlignment = androidx.compose.ui.Alignment.CenterHorizontally,
                verticalArrangement = Arrangement.spacedBy(18.dp),
                modifier = Modifier.railEntrance(),
            ) {
                RailIcon("train-logo", Modifier.size(84.dp), RailTheme.accent)
                BasicText(
                    text = "OpenRailFanAI",
                    style = RailTheme.headlineStyle(RailTheme.inkPrimary).copy(fontWeight = androidx.compose.ui.text.font.FontWeight.Bold),
                )
                BasicText(
                    text = "让铁路出行更简单",
                    style = TextStyle(
                        color = RailTheme.inkTertiary,
                        fontSize = 14.sp,
                        lineHeight = 20.sp,
                        letterSpacing = 2.sp,
                    ),
                )
            }
        }
    }
}
