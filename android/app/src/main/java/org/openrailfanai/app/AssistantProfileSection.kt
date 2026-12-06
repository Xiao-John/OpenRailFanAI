package org.openrailfanai.app

import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.Canvas as AndroidCanvas
import android.graphics.Matrix
import android.graphics.Paint
import androidx.activity.compose.BackHandler
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.detectTransformGestures
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicText
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.verticalScroll
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Rect
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.PathFillType
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.layout.onSizeChanged
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.IntSize
import androidx.compose.ui.unit.dp
import androidx.compose.ui.window.Dialog
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.io.ByteArrayOutputStream
import kotlin.math.max
import kotlin.math.min
import kotlin.math.roundToInt

/**
 * Renders the assistant avatar according to `avatar.kind`:
 * - `"logo"`: bundled `R.drawable.brand_logo` via `RailIcon("train-logo")`
 * - `"preset"` / `"custom"`: fetched from local backend `baseUrl + avatar.url`, discarding stale
 *   responses when `revision` advances.
 */
@Composable
internal fun AssistantAvatarImage(
    avatar: AssistantAvatar,
    baseUrl: String?,
    size: Dp,
    revision: Int = 0,
    modifier: Modifier = Modifier,
    onAvatarMissing: (() -> Unit)? = null,
) {
    var bitmap by remember(avatar.kind, avatar.url, revision) { mutableStateOf<Bitmap?>(null) }

    LaunchedEffect(avatar.kind, avatar.url, baseUrl, revision) {
        if (avatar.kind == "logo" || baseUrl.isNullOrBlank()) {
            bitmap = null
            return@LaunchedEffect
        }
        val expectedRev = revision
        val expectedUrl = avatar.url
        val loaded = withContext(Dispatchers.IO) {
            runCatching { AssistantProfileRepository(baseUrl).loadBitmap(expectedUrl) }.getOrNull()
        }
        // Discard stale responses if revision or URL changed while loading.
        if (expectedRev == revision && expectedUrl == avatar.url) {
            bitmap = loaded
            if (loaded == null && avatar.kind == "custom") {
                onAvatarMissing?.invoke()
            }
        }
    }

    val shape = CircleShape
    Box(
        modifier
            .size(size)
            .clip(shape)
            .background(RailTheme.accentContainer),
        contentAlignment = Alignment.Center,
    ) {
        val bmp = bitmap
        if (avatar.kind != "logo" && bmp != null) {
            Image(
                bitmap = bmp.asImageBitmap(),
                contentDescription = "助手头像",
                contentScale = ContentScale.Crop,
                modifier = Modifier.fillMaxSize(),
            )
        } else {
            RailIcon("train-logo", Modifier.size(size * 0.72f), RailTheme.accent)
        }
    }
}

private data class PendingAvatarCrop(
    val source: Bitmap,
)

private fun decodeScaledBitmap(bytes: ByteArray, maxDim: Int = 2048): Bitmap? {
    val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
    BitmapFactory.decodeByteArray(bytes, 0, bytes.size, bounds)
    if (bounds.outWidth <= 0 || bounds.outHeight <= 0) return null
    var sample = 1
    while (bounds.outWidth / sample > maxDim || bounds.outHeight / sample > maxDim) {
        sample *= 2
    }
    val opts = BitmapFactory.Options().apply { inSampleSize = sample }
    return BitmapFactory.decodeByteArray(bytes, 0, bytes.size, opts)
}

/**
 * Renders the current interactive crop window into a clean 512x512 PNG byte array.
 * Guaranteed standard PNG (no trailing JPEG/EXIF/MPF bytes, always well within 2 MiB & 4MP limits).
 */
private fun renderCroppedAvatarPng(
    source: Bitmap,
    viewportPx: Int,
    scale: Float,
    offsetX: Float,
    offsetY: Float,
    outputSize: Int = 512,
): ByteArray {
    val vp = viewportPx.coerceAtLeast(1).toFloat()
    val bw = source.width.toFloat()
    val bh = source.height.toFloat()
    val baseScale = max(vp / bw, vp / bh)
    val totalScale = baseScale * scale
    val factor = outputSize.toFloat() / vp

    val out = Bitmap.createBitmap(outputSize, outputSize, Bitmap.Config.ARGB_8888)
    val canvas = AndroidCanvas(out)
    val matrix = Matrix().apply {
        postTranslate(-bw / 2f, -bh / 2f)
        postScale(totalScale * factor, totalScale * factor)
        postTranslate(outputSize / 2f + offsetX * factor, outputSize / 2f + offsetY * factor)
    }
    canvas.drawBitmap(source, matrix, Paint(Paint.ANTI_ALIAS_FLAG or Paint.FILTER_BITMAP_FLAG))
    val baos = ByteArrayOutputStream()
    out.compress(Bitmap.CompressFormat.PNG, 100, baos)
    out.recycle()
    return baos.toByteArray()
}

/**
 * Settings card for Assistant Profile (name, avatar presets/upload/reset) + `personality.md` entry.
 * Keeps profile revision strictly separate from personality revision.
 */
@Composable
internal fun AssistantProfileSection(
    baseUrl: String,
    onOpenPersonalityEditor: () -> Unit,
    onProfileChanged: ((AssistantProfile) -> Unit)? = null,
) {
    val context = LocalContext.current
    val repo = remember(baseUrl) { AssistantProfileRepository(baseUrl) }
    val scope = rememberCoroutineScope()

    // Profile revision domain (name + avatar)
    var profile by remember { mutableStateOf(AssistantProfile()) }
    var profileLoaded by remember { mutableStateOf(false) }
    var profileLoading by remember { mutableStateOf(false) }
    var profileSaving by remember { mutableStateOf(false) }
    var profileError by remember { mutableStateOf<String?>(null) }
    var profileNotice by remember { mutableStateOf<String?>(null) }
    var profileConflict by remember { mutableStateOf(false) }

    var nameDraft by remember { mutableStateOf("叶芃") }
    var nameDirty by remember { mutableStateOf(false) }

    // Presets (read-only)
    var presets by remember { mutableStateOf<List<AvatarPreset>>(emptyList()) }
    var previewPreset by remember { mutableStateOf<AvatarPreset?>(null) }
    var pendingCrop by remember { mutableStateOf<PendingAvatarCrop?>(null) }
    var confirmResetProfile by remember { mutableStateOf(false) }

    // Personality revision domain (summary only; never mixed with profile.revision)
    var personalityMeta by remember { mutableStateOf<AssistantPersonalityDoc?>(null) }
    var personalityError by remember { mutableStateOf<String?>(null) }

    fun loadProfile() {
        scope.launch {
            profileLoading = true
            profileError = null
            val res = runCatching { withContext(Dispatchers.IO) { repo.getProfile() } }
            profileLoading = false
            res.onSuccess { p ->
                profile = p
                profileLoaded = true
                if (!nameDirty) nameDraft = p.name
                onProfileChanged?.invoke(p)
            }.onFailure { err ->
                profileError = err.message ?: "无法读取助手资料。"
            }
        }
    }

    fun loadPresets() {
        scope.launch {
            runCatching { withContext(Dispatchers.IO) { repo.listAvatarPresets() } }
                .onSuccess { presets = it }
        }
    }

    fun loadPersonalitySummary() {
        scope.launch {
            personalityError = null
            runCatching { withContext(Dispatchers.IO) { repo.getPersonality() } }
                .onSuccess { personalityMeta = it }
                .onFailure { personalityError = it.message ?: "无法读取人格文档状态。" }
        }
    }

    LaunchedEffect(baseUrl) {
        loadProfile()
        loadPresets()
        loadPersonalitySummary()
    }

    val imagePicker = rememberLauncherForActivityResult(ActivityResultContracts.GetContent()) { uri ->
        if (uri == null) return@rememberLauncherForActivityResult
        scope.launch {
            val loaded = withContext(Dispatchers.IO) {
                runCatching {
                    val bytes = context.contentResolver.openInputStream(uri)?.use { it.readBytes() }
                        ?: throw IllegalArgumentException("无法读取所选图片")
                    val bmp = decodeScaledBitmap(bytes, maxDim = 2048)
                        ?: throw IllegalArgumentException("图片无法解码，请更换有效图片。")
                    PendingAvatarCrop(source = bmp)
                }
            }
            loaded.onSuccess {
                pendingCrop = it
                profileError = null
            }.onFailure { err ->
                profileError = err.message ?: "无法读取所选头像。"
            }
        }
    }

    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
        RailSectionHeader("助手资料与人格")
        RailCard(contentPadding = PaddingValues(16.dp), tag = "assistant-profile-card") {
            Column(verticalArrangement = Arrangement.spacedBy(14.dp)) {
                Row(
                    Modifier.fillMaxWidth(),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(14.dp),
                ) {
                    AssistantAvatarImage(
                        avatar = profile.avatar,
                        baseUrl = baseUrl,
                        size = 56.dp,
                        revision = profile.revision,
                        onAvatarMissing = { loadProfile() },
                    )
                    Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(3.dp)) {
                        BasicText(
                            text = profile.name,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                            style = RailTheme.headlineStyle(),
                        )
                        val avatarDesc = when (profile.avatar.kind) {
                            "preset" -> "预设头像 · ${presets.firstOrNull { it.id == profile.avatar.id }?.label ?: profile.avatar.id.orEmpty()}"
                            "custom" -> "自定义头像"
                            else -> "默认品牌 Logo"
                        }
                        BasicText(
                            text = "$avatarDesc · 档案 rev ${profile.revision}",
                            style = RailTheme.captionStyle(),
                        )
                    }
                    if (profileLoading) {
                        RailStatusPill("同步中", tone = RailTone.NEUTRAL)
                    }
                }

                // Name editor (uses PATCH /api/assistant/name)
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    BasicText("助手名称（1–32 字，仅通过名称接口修改）", style = RailTheme.captionStyle())
                    RailTextField(
                        value = nameDraft,
                        onValueChange = {
                            nameDraft = it
                            nameDirty = it.trim() != profile.name
                        },
                        placeholder = "输入助手名称（默认：叶芃）",
                        leadingIcon = "edit",
                        contentDescription = "助手名称输入框",
                        tag = "assistant-name-input",
                    )
                    Row(
                        Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        BasicText(
                            "${nameDraft.trim().length} / 32 字",
                            Modifier.weight(1f),
                            style = RailTheme.tabularStyle(
                                if (nameDraft.trim().length > 32) RailTheme.danger else RailTheme.inkTertiary,
                                sizeSp = 12f,
                                weight = FontWeight.Normal,
                            ),
                        )
                        RailButton(
                            label = if (profileSaving) "保存中…" else "保存名字",
                            onClick = {
                                val trimmed = nameDraft.trim()
                                if (trimmed.isEmpty() || trimmed.length > 32) {
                                    profileError = "名字需为 1–32 个有效字符。"
                                    return@RailButton
                                }
                                scope.launch {
                                    profileSaving = true
                                    profileError = null
                                    profileNotice = null
                                    profileConflict = false
                                    val res = runCatching {
                                        withContext(Dispatchers.IO) {
                                            repo.rename(trimmed, expectedRevision = profile.revision, confirmed = true)
                                        }
                                    }
                                    profileSaving = false
                                    res.onSuccess { updated ->
                                        profile = updated
                                        nameDraft = updated.name
                                        nameDirty = false
                                        profileNotice = "名字已保存为「${updated.name}」，下次回复生效。"
                                        onProfileChanged?.invoke(updated)
                                    }.onFailure { err ->
                                        if (err is AssistantConflictException) {
                                            profileConflict = true
                                            profileError = "档案已在别处更新，请核对最新档案后再提交。"
                                            loadProfile()
                                        } else {
                                            profileError = err.message ?: "保存名字失败。"
                                        }
                                    }
                                }
                            },
                            style = RailButtonStyle.PRIMARY,
                            icon = "check",
                            enabled = profileLoaded && !profileSaving && nameDraft.trim().isNotEmpty() && nameDraft.trim().length <= 32,
                            compact = true,
                            tag = "assistant-name-save",
                        )
                    }
                }

                RailDivider()

                // Avatar presets + upload + reset logo
                Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                    BasicText("头像设置（先预览，确认后再保存）", style = RailTheme.captionStyle())
                    if (presets.isNotEmpty()) {
                        Row(
                            Modifier.fillMaxWidth(),
                            horizontalArrangement = Arrangement.spacedBy(8.dp),
                        ) {
                            presets.forEach { preset ->
                                val selected = profile.avatar.kind == "preset" && profile.avatar.id == preset.id
                                val shape = RoundedCornerShape(14.dp)
                                Column(
                                    Modifier.weight(1f)
                                        .clip(shape)
                                        .background(if (selected) RailTheme.accentContainer else RailTheme.surfaceVariant)
                                        .then(if (selected) Modifier.border(1.5.dp, RailTheme.accent, shape) else Modifier)
                                        .clickable(enabled = !profileSaving, role = Role.Button) { previewPreset = preset }
                                        .padding(vertical = 10.dp, horizontal = 6.dp)
                                        .testTag("avatar-preset-${preset.id}"),
                                    horizontalAlignment = Alignment.CenterHorizontally,
                                    verticalArrangement = Arrangement.spacedBy(6.dp),
                                ) {
                                    AssistantAvatarImage(
                                        avatar = AssistantAvatar(kind = "preset", id = preset.id, url = preset.url),
                                        baseUrl = baseUrl,
                                        size = 44.dp,
                                    )
                                    BasicText(
                                        preset.label,
                                        maxLines = 1,
                                        overflow = TextOverflow.Ellipsis,
                                        style = RailTheme.captionStyle(if (selected) RailTheme.accentOnContainer else RailTheme.inkPrimary)
                                            .copy(fontWeight = if (selected) FontWeight.SemiBold else FontWeight.Medium),
                                    )
                                }
                            }
                        }
                    }

                    Row(
                        Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        RailButton(
                            label = "上传头像",
                            onClick = { imagePicker.launch("image/*") },
                            modifier = Modifier.weight(1f),
                            style = RailButtonStyle.TONAL,
                            icon = "image",
                            enabled = profileLoaded && !profileSaving,
                            compact = true,
                            tag = "assistant-avatar-upload",
                        )
                        RailButton(
                            label = "恢复默认 Logo",
                            onClick = {
                                scope.launch {
                                    profileSaving = true
                                    profileError = null
                                    profileNotice = null
                                    val res = runCatching {
                                        withContext(Dispatchers.IO) {
                                            repo.resetAvatarToLogo(expectedRevision = profile.revision, confirmed = true)
                                        }
                                    }
                                    profileSaving = false
                                    res.onSuccess { updated ->
                                        profile = updated
                                        profileNotice = "已恢复默认品牌 Logo。"
                                        onProfileChanged?.invoke(updated)
                                    }.onFailure { err ->
                                        profileError = err.message ?: "恢复头像失败。"
                                        if (err is AssistantConflictException) loadProfile()
                                    }
                                }
                            },
                            modifier = Modifier.weight(1f),
                            style = RailButtonStyle.GHOST,
                            enabled = profileLoaded && !profileSaving && profile.avatar.kind != "logo",
                            compact = true,
                            tag = "assistant-avatar-reset-logo",
                        )
                    }
                }

                if (profileConflict) {
                    RailButton(
                        label = "载入最新名字（放弃草稿）",
                        onClick = { nameDirty = false; nameDraft = profile.name; profileConflict = false; profileError = null },
                        modifier = Modifier.fillMaxWidth(),
                        style = RailButtonStyle.GHOST,
                        compact = true,
                    )
                }

                profileNotice?.let { RailStatusPill(it, tone = RailTone.POSITIVE, icon = "check") }
                profileError?.let {
                    Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                        RailStatusPill(it, tone = RailTone.DANGER, icon = "circle-x")
                        if (!profileLoaded) {
                            RailButton("重试读取档案", { loadProfile() }, style = RailButtonStyle.GHOST, compact = true)
                        }
                    }
                }

                RailDivider()

                // Entry to personality.md editor (independent revision domain)
                RailListRow(
                    title = personalityMeta?.filename ?: "personality.md",
                    subtitle = when {
                        personalityError != null -> personalityError
                        personalityMeta == null -> "你希望助手怎样与你交流（点击编辑 Markdown）"
                        personalityMeta!!.isDefault -> "默认人格 · 独立于跨对话记忆开关"
                        else -> "已自定义 · 人格 rev ${personalityMeta!!.revision}"
                    },
                    icon = "sparkles",
                    tone = RailTone.VIOLET,
                    onClick = onOpenPersonalityEditor,
                    tag = "open-personality-editor",
                    trailing = {
                        Row(
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.spacedBy(6.dp),
                        ) {
                            personalityMeta?.let { doc ->
                                RailStatusPill(
                                    text = if (doc.isDefault) "默认" else "rev ${doc.revision}",
                                    tone = if (doc.isDefault) RailTone.NEUTRAL else RailTone.VIOLET,
                                )
                            }
                            RailIcon("chevron", Modifier.size(18.dp), RailTheme.inkTertiary)
                        }
                    },
                )

                RailButton(
                    label = "恢复默认名字和头像",
                    onClick = { confirmResetProfile = true },
                    modifier = Modifier.fillMaxWidth(),
                    style = RailButtonStyle.GHOST,
                    icon = "refresh",
                    enabled = profileLoaded && !profileSaving,
                    compact = true,
                    tag = "assistant-profile-reset",
                )
            }
        }
    }

    // Preset avatar preview & confirm dialog
    previewPreset?.let { preset ->
        var dialogError by remember(preset.id) { mutableStateOf<String?>(null) }
        Dialog(onDismissRequest = { if (!profileSaving) previewPreset = null }) {
            SettingsSheetDialog(
                title = "预览预设头像：${preset.label}",
                subtitle = "确认后将更新为当前助手头像；取消将保持原有头像。",
                icon = "image",
                tone = RailTone.ACCENT,
            ) {
                Box(Modifier.fillMaxWidth(), contentAlignment = Alignment.Center) {
                    AssistantAvatarImage(
                        avatar = AssistantAvatar(kind = "preset", id = preset.id, url = preset.url),
                        baseUrl = baseUrl,
                        size = 112.dp,
                    )
                }
                dialogError?.let { RailStatusPill(it, tone = RailTone.DANGER, icon = "circle-x") }
                RailButton(
                    label = if (profileSaving) "保存中…" else "确认保存头像",
                    onClick = {
                        scope.launch {
                            profileSaving = true
                            dialogError = null
                            val res = runCatching {
                                withContext(Dispatchers.IO) {
                                    repo.selectAvatarPreset(preset.id, expectedRevision = profile.revision, confirmed = true)
                                }
                            }
                            profileSaving = false
                            res.onSuccess { updated ->
                                profile = updated
                                previewPreset = null
                                profileNotice = "头像已切换为「${preset.label}」。"
                                onProfileChanged?.invoke(updated)
                            }.onFailure { err ->
                                dialogError = err.message ?: "保存头像失败，请重试。"
                                if (err is AssistantConflictException) loadProfile()
                            }
                        }
                    },
                    modifier = Modifier.fillMaxWidth(),
                    style = RailButtonStyle.PRIMARY,
                    icon = "check",
                    enabled = !profileSaving,
                )
                RailButton("取消", { previewPreset = null }, Modifier.fillMaxWidth(), style = RailButtonStyle.GHOST, enabled = !profileSaving)
            }
        }
    }

    // Interactive in-app circular avatar cropper & uploader
    pendingCrop?.let { crop ->
        AvatarCropDialog(
            source = crop.source,
            saving = profileSaving,
            onDismiss = { if (!profileSaving) pendingCrop = null },
            onConfirmUpload = { pngBytes, onError ->
                scope.launch {
                    profileSaving = true
                    val res = runCatching {
                        withContext(Dispatchers.IO) {
                            repo.uploadAvatar(pngBytes, "image/png", expectedRevision = profile.revision, confirmed = true)
                        }
                    }
                    profileSaving = false
                    res.onSuccess { updated ->
                        profile = updated
                        pendingCrop = null
                        profileNotice = "自定义头像已裁剪并保存。"
                        onProfileChanged?.invoke(updated)
                    }.onFailure { err ->
                        onError(err.message ?: "上传失败，请重试。")
                        if (err is AssistantConflictException) loadProfile()
                    }
                }
            },
        )
    }

    // Confirm reset profile (name + avatar only; NOT personality.md)
    if (confirmResetProfile) Dialog(onDismissRequest = { confirmResetProfile = false }) {
        SettingsSheetDialog(
            title = "恢复默认名字和头像？",
            subtitle = "将把助手名称恢复为「叶芃」，头像恢复为默认品牌 Logo；不会修改 personality.md 人格文档。",
            icon = "refresh",
            tone = RailTone.WARNING,
        ) {
            RailButton(
                label = "确认恢复",
                onClick = {
                    confirmResetProfile = false
                    scope.launch {
                        profileSaving = true
                        profileError = null
                        val res = runCatching {
                            withContext(Dispatchers.IO) { repo.resetProfile(expectedRevision = profile.revision, confirmed = true) }
                        }
                        profileSaving = false
                        res.onSuccess { updated ->
                            profile = updated
                            nameDraft = updated.name
                            nameDirty = false
                            profileNotice = "已恢复默认名字「叶芃」与默认 Logo。"
                            onProfileChanged?.invoke(updated)
                        }.onFailure { err ->
                            profileError = err.message ?: "恢复失败，请重试。"
                            if (err is AssistantConflictException) loadProfile()
                        }
                    }
                },
                modifier = Modifier.fillMaxWidth(),
                style = RailButtonStyle.DANGER,
                icon = "refresh",
            )
            RailButton("取消", { confirmResetProfile = false }, Modifier.fillMaxWidth(), style = RailButtonStyle.GHOST)
        }
    }
}

/**
 * Full-screen Markdown editor & safe preview for `personality.md`.
 * Strictly follows `docs/personality-frontend-handoff.md`:
 * - Independent personality revision domain
 * - Live UTF-8 byte counter against `max_bytes` (16384)
 * - Edit / Preview toggle preserving draft
 * - Unsaved leave guard ("继续编辑" / "放弃更改")
 * - 409 conflict resolution (no silent overwrite) & timeout GET verification
 * - Explicit reset confirmation dialog
 */
@Composable
internal fun PersonalityEditorScreen(
    baseUrl: String,
    onBack: () -> Unit,
    modifier: Modifier = Modifier,
) {
    val repo = remember(baseUrl) { AssistantProfileRepository(baseUrl) }
    val scope = rememberCoroutineScope()

    var filename by remember { mutableStateOf("personality.md") }
    var baselineContent by remember { mutableStateOf("") }
    var draftContent by remember { mutableStateOf("") }
    var revision by remember { mutableStateOf(0) }
    var isDefault by remember { mutableStateOf(true) }
    var sha256 by remember { mutableStateOf("") }
    var maxBytes by remember { mutableStateOf(16384) }

    var loaded by remember { mutableStateOf(false) }
    var loading by remember { mutableStateOf(false) }
    var saving by remember { mutableStateOf(false) }
    var previewMode by remember { mutableStateOf(false) }
    var notice by remember { mutableStateOf<String?>(null) }
    var error by remember { mutableStateOf<String?>(null) }
    var conflictDoc by remember { mutableStateOf<AssistantPersonalityDoc?>(null) }
    var confirmLeave by remember { mutableStateOf(false) }
    var confirmReset by remember { mutableStateOf(false) }

    val dirty = loaded && draftContent != baselineContent
    val utf8Bytes = remember(draftContent) { draftContent.toByteArray(Charsets.UTF_8).size }
    val overLimit = utf8Bytes > maxBytes
    val blankContent = draftContent.trim().isEmpty()

    fun applyDoc(doc: AssistantPersonalityDoc, replaceDraft: Boolean) {
        filename = doc.filename
        baselineContent = doc.content
        if (replaceDraft) draftContent = doc.content
        revision = doc.revision
        isDefault = doc.isDefault
        sha256 = doc.sha256
        maxBytes = doc.maxBytes
        loaded = true
    }

    fun loadLatest(replaceDraft: Boolean) {
        scope.launch {
            loading = true
            error = null
            val res = runCatching { withContext(Dispatchers.IO) { repo.getPersonality() } }
            loading = false
            res.onSuccess { doc ->
                applyDoc(doc, replaceDraft = replaceDraft)
                conflictDoc = null
            }.onFailure { err ->
                error = err.message ?: "无法读取 personality.md，请重试。"
            }
        }
    }

    LaunchedEffect(baseUrl) {
        loadLatest(replaceDraft = true)
    }

    fun attemptBack() {
        if (dirty) confirmLeave = true else onBack()
    }

    BackHandler { attemptBack() }

    Column(
        modifier = modifier
            .fillMaxSize()
            .background(RailTheme.canvas)
            .windowInsetsPadding(WindowInsets.safeDrawing)
            .imePadding()
            .testTag("personality-editor-screen"),
    ) {
        RailTopBar(
            title = filename,
            subtitle = "你希望助手怎样与你交流 · rev $revision${if (isDefault) " · 默认" else " · 已自定义"}",
            modifier = Modifier.padding(horizontal = 12.dp),
            onBack = { attemptBack() },
            backTag = "personality-back",
            actions = {
                RailButton(
                    label = if (saving) "保存中…" else "保存",
                    onClick = {
                        if (!loaded || saving || overLimit || blankContent) return@RailButton
                        scope.launch {
                            saving = true
                            error = null
                            notice = null
                            conflictDoc = null
                            val expectedRev = revision
                            val submitting = draftContent
                            val res = runCatching {
                                withContext(Dispatchers.IO) {
                                    repo.savePersonality(submitting, expectedRevision = expectedRev, confirmed = true)
                                }
                            }
                            saving = false
                            res.onSuccess { doc ->
                                applyDoc(doc, replaceDraft = true)
                                notice = "已保存，下次回复生效（rev ${doc.revision}）。"
                            }.onFailure { err ->
                                when (err) {
                                    is AssistantConflictException -> {
                                        error = "人格已在别处更新，请核对最新内容后再决定载入或重新提交。"
                                        runCatching { withContext(Dispatchers.IO) { repo.getPersonality() } }
                                            .onSuccess { latest -> conflictDoc = latest }
                                    }
                                    is AssistantValidationException, is AssistantForbiddenException -> {
                                        error = err.message ?: "保存失败，请检查内容。"
                                    }
                                    else -> {
                                        // Network/timeout: probe GET first to verify whether the write landed.
                                        val check = runCatching { withContext(Dispatchers.IO) { repo.getPersonality() } }.getOrNull()
                                        if (check != null && check.content.trim() == submitting.trim() && check.revision > expectedRev) {
                                            applyDoc(check, replaceDraft = true)
                                            notice = "已确认保存成功，下次回复生效（rev ${check.revision}）。"
                                        } else {
                                            if (check != null && check.revision != expectedRev) conflictDoc = check
                                            error = err.message ?: "网络异常，未确认是否保存；已保留草稿，请核对后重试。"
                                        }
                                    }
                                }
                            }
                        }
                    },
                    style = RailButtonStyle.PRIMARY,
                    icon = if (saving) "loader" else "check",
                    enabled = loaded && !loading && !saving && !overLimit && !blankContent,
                    compact = true,
                    tag = "personality-save",
                )
            },
        )

        Column(
            Modifier.weight(1f)
                .fillMaxWidth()
                .padding(horizontal = 16.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            Row(
                Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                RailChip("编辑", selected = !previewMode, onClick = { previewMode = false }, icon = "edit", tag = "personality-tab-edit")
                RailChip("预览", selected = previewMode, onClick = { previewMode = true }, icon = "eye", tag = "personality-tab-preview")
                Spacer(Modifier.weight(1f))
                BasicText(
                    "$utf8Bytes / $maxBytes B",
                    style = RailTheme.tabularStyle(
                        if (overLimit || blankContent) RailTheme.danger else RailTheme.inkSecondary,
                        sizeSp = 12f,
                        weight = FontWeight.Medium,
                    ),
                    modifier = Modifier.testTag("personality-byte-count"),
                )
            }

            if (overLimit) {
                RailStatusPill("内容超出 $maxBytes 字节（UTF-8）上限，请精简后再保存。", tone = RailTone.DANGER, icon = "circle-x")
            } else if (loaded && blankContent) {
                RailStatusPill("人格内容不能为空。", tone = RailTone.WARNING, icon = "warning")
            }

            notice?.let { RailStatusPill(it, tone = RailTone.POSITIVE, icon = "check") }
            error?.let {
                Row(
                    Modifier.fillMaxWidth(),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    Box(Modifier.weight(1f)) { RailStatusPill(it, tone = RailTone.DANGER, icon = "circle-x") }
                    if (!loaded) {
                        RailButton("重试", { loadLatest(replaceDraft = true) }, style = RailButtonStyle.TONAL, compact = true)
                    }
                }
            }

            conflictDoc?.let { latest ->
                RailCard(
                    color = RailTheme.warningContainer,
                    elevation = 0,
                    contentPadding = PaddingValues(12.dp),
                ) {
                    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                        BasicText(
                            "服务端最新为 rev ${latest.revision}（你的草稿仍完整保留）",
                            style = RailTheme.labelStyle(RailTheme.warning).copy(fontWeight = FontWeight.SemiBold),
                        )
                        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            RailButton(
                                label = "载入最新内容",
                                onClick = {
                                    applyDoc(latest, replaceDraft = true)
                                    conflictDoc = null
                                    error = null
                                    notice = "已载入服务端最新人格（rev ${latest.revision}）。"
                                },
                                modifier = Modifier.weight(1f),
                                style = RailButtonStyle.TONAL,
                                compact = true,
                            )
                            RailButton(
                                label = "用新 rev 提交草稿",
                                onClick = {
                                    revision = latest.revision
                                    baselineContent = latest.content
                                    conflictDoc = null
                                    error = null
                                    notice = "已同步版本到 rev ${latest.revision}，请再次点击右上角“保存”。"
                                },
                                modifier = Modifier.weight(1f),
                                style = RailButtonStyle.PRIMARY,
                                compact = true,
                            )
                        }
                    }
                }
            }

            if (loading && !loaded) {
                RailEmptyState(icon = "loader", title = "正在读取 personality.md…", body = "从本机服务载入当前人格文档。")
            } else {
                RailCard(
                    modifier = Modifier.weight(1f).fillMaxWidth(),
                    contentPadding = PaddingValues(14.dp),
                ) {
                    if (previewMode) {
                        Column(
                            Modifier.fillMaxSize().verticalScroll(rememberScrollState()),
                            verticalArrangement = Arrangement.spacedBy(8.dp),
                        ) {
                            BasicText(
                                "纯显示预览（不执行脚本，不自动拉取远程图片）",
                                style = RailTheme.captionStyle(RailTheme.inkTertiary),
                            )
                            RailDivider()
                            if (draftContent.isBlank()) {
                                BasicText("（空内容）", style = RailTheme.bodyStyle(RailTheme.inkTertiary))
                            } else {
                                MarkdownAnswer(draftContent, Modifier.fillMaxWidth())
                            }
                        }
                    } else {
                        Box(Modifier.fillMaxSize().verticalScroll(rememberScrollState())) {
                            BasicTextField(
                                value = draftContent,
                                onValueChange = { draftContent = it; notice = null },
                                textStyle = RailTheme.bodyStyle(RailTheme.inkPrimary),
                                cursorBrush = SolidColor(RailTheme.accent),
                                modifier = Modifier.fillMaxWidth().heightIn(min = 320.dp).testTag("personality-editor-input"),
                                decorationBox = { inner ->
                                    if (draftContent.isEmpty()) {
                                        BasicText("输入 Markdown 人格说明…", style = RailTheme.bodyStyle(RailTheme.inkTertiary))
                                    }
                                    inner()
                                },
                            )
                        }
                    }
                }
            }

            Row(
                Modifier.fillMaxWidth().padding(bottom = 12.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                BasicText(
                    "保存后对本机所有聊天在下一轮生效，独立于跨对话记忆开关；名字仍由助手资料接口控制。",
                    Modifier.weight(1f),
                    style = RailTheme.captionStyle(RailTheme.inkTertiary),
                )
                RailButton(
                    label = "恢复默认",
                    onClick = { confirmReset = true },
                    style = RailButtonStyle.DANGER,
                    icon = "refresh",
                    enabled = loaded && !saving,
                    compact = true,
                    tag = "personality-reset",
                )
            }
        }
    }

    if (confirmLeave) Dialog(onDismissRequest = { confirmLeave = false }) {
        SettingsSheetDialog(
            title = "有未保存的更改",
            subtitle = "离开页面将丢弃当前对 personality.md 的编辑草稿。",
            icon = "warning",
            tone = RailTone.WARNING,
        ) {
            RailButton("继续编辑", { confirmLeave = false }, Modifier.fillMaxWidth(), style = RailButtonStyle.PRIMARY)
            RailButton("放弃更改", { confirmLeave = false; onBack() }, Modifier.fillMaxWidth(), style = RailButtonStyle.DANGER)
        }
    }

    if (confirmReset) Dialog(onDismissRequest = { confirmReset = false }) {
        SettingsSheetDialog(
            title = "恢复默认人格？",
            subtitle = if (dirty) {
                "将把 personality.md 替换为内置默认内容，并丢弃你当前尚未保存的编辑草稿；不会改变名字和头像。"
            } else {
                "将把 personality.md 替换为内置默认内容，下一轮回复生效；不会改变名字和头像。"
            },
            icon = "refresh",
            tone = RailTone.WARNING,
        ) {
            RailButton(
                label = "确认恢复默认人格",
                onClick = {
                    confirmReset = false
                    scope.launch {
                        saving = true
                        error = null
                        notice = null
                        val res = runCatching {
                            withContext(Dispatchers.IO) {
                                repo.resetPersonality(expectedRevision = revision, confirmed = true)
                            }
                        }
                        saving = false
                        res.onSuccess { doc ->
                            applyDoc(doc, replaceDraft = true)
                            notice = "已恢复内置默认人格（rev ${doc.revision}）。"
                        }.onFailure { err ->
                            error = err.message ?: "恢复默认人格失败。"
                            if (err is AssistantConflictException) loadLatest(replaceDraft = false)
                        }
                    }
                },
                modifier = Modifier.fillMaxWidth(),
                style = RailButtonStyle.DANGER,
                icon = "refresh",
            )
            RailButton("取消", { confirmReset = false }, Modifier.fillMaxWidth(), style = RailButtonStyle.GHOST)
        }
    }
}

/**
 * In-app interactive circular avatar cropper (pinch-to-zoom + drag-to-pan + quick zoom controls).
 * Renders the exact visible circle to a clean 512x512 PNG before uploading.
 */
@Composable
private fun AvatarCropDialog(
    source: Bitmap,
    saving: Boolean,
    onDismiss: () -> Unit,
    onConfirmUpload: (pngBytes: ByteArray, onError: (String) -> Unit) -> Unit,
) {
    val scope = rememberCoroutineScope()
    var scale by remember(source) { mutableStateOf(1f) }
    var offset by remember(source) { mutableStateOf(Offset.Zero) }
    var viewportPx by remember { mutableStateOf(0) }
    var cropping by remember { mutableStateOf(false) }
    var dialogError by remember(source) { mutableStateOf<String?>(null) }

    fun clampOffset(raw: Offset, currentScale: Float, vp: Int): Offset {
        if (vp <= 0) return Offset.Zero
        val vpf = vp.toFloat()
        val base = max(vpf / source.width.toFloat(), vpf / source.height.toFloat())
        val maxX = max(0f, (source.width * base * currentScale - vpf) / 2f)
        val maxY = max(0f, (source.height * base * currentScale - vpf) / 2f)
        return Offset(raw.x.coerceIn(-maxX, maxX), raw.y.coerceIn(-maxY, maxY))
    }

    Dialog(onDismissRequest = { if (!saving && !cropping) onDismiss() }) {
        SettingsSheetDialog(
            title = "裁剪头像",
            subtitle = "单指拖动位置，双指缩放大小；仅本机展示，不上传至模型。",
            icon = "image",
            tone = RailTone.ACCENT,
        ) {
            Box(Modifier.fillMaxWidth(), contentAlignment = Alignment.Center) {
                Box(
                    Modifier
                        .size(256.dp)
                        .clip(RoundedCornerShape(18.dp))
                        .background(Color(0xFF0B0E14))
                        .onSizeChanged { sz: IntSize ->
                            viewportPx = min(sz.width, sz.height)
                            offset = clampOffset(offset, scale, viewportPx)
                        }
                        .pointerInput(source, viewportPx) {
                            detectTransformGestures { _, pan, zoom, _ ->
                                val nextScale = (scale * zoom).coerceIn(1f, 5f)
                                val nextOffset = clampOffset(offset + pan, nextScale, viewportPx)
                                scale = nextScale
                                offset = nextOffset
                            }
                        }
                        .testTag("avatar-crop-viewport"),
                    contentAlignment = Alignment.Center,
                ) {
                    Image(
                        bitmap = source.asImageBitmap(),
                        contentDescription = "待裁剪头像",
                        contentScale = ContentScale.Crop,
                        modifier = Modifier
                            .fillMaxSize()
                            .graphicsLayer {
                                scaleX = scale
                                scaleY = scale
                                translationX = offset.x
                                translationY = offset.y
                            },
                    )
                    // Circular viewfinder mask
                    Canvas(Modifier.fillMaxSize()) {
                        val path = Path().apply {
                            fillType = PathFillType.EvenOdd
                            addRect(Rect(0f, 0f, size.width, size.height))
                            addOval(Rect(0f, 0f, size.width, size.height))
                        }
                        drawPath(path, color = Color(0x99000000))
                        drawCircle(
                            color = Color.White.copy(alpha = 0.85f),
                            radius = size.minDimension / 2f - 1.dp.toPx(),
                            style = Stroke(width = 1.5.dp.toPx()),
                        )
                    }
                }
            }

            // One-hand quick zoom controls (>=44dp touch targets)
            Row(
                Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(8.dp, Alignment.CenterHorizontally),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                RailButton(
                    label = "缩小",
                    onClick = {
                        val next = (scale - 0.35f).coerceIn(1f, 5f)
                        scale = next
                        offset = clampOffset(offset, next, viewportPx)
                    },
                    style = RailButtonStyle.GHOST,
                    enabled = scale > 1.01f && !saving && !cropping,
                    compact = true,
                )
                RailButton(
                    label = "${(scale * 100).roundToInt()}%",
                    onClick = { scale = 1f; offset = Offset.Zero },
                    style = RailButtonStyle.TONAL,
                    enabled = !saving && !cropping,
                    compact = true,
                )
                RailButton(
                    label = "放大",
                    onClick = {
                        val next = (scale + 0.35f).coerceIn(1f, 5f)
                        scale = next
                        offset = clampOffset(offset, next, viewportPx)
                    },
                    style = RailButtonStyle.GHOST,
                    enabled = scale < 4.95f && !saving && !cropping,
                    compact = true,
                )
            }

            dialogError?.let { RailStatusPill(it, tone = RailTone.DANGER, icon = "circle-x") }

            RailButton(
                label = if (cropping || saving) "正在裁剪上传…" else "裁剪并保存头像",
                onClick = {
                    if (cropping || saving || viewportPx <= 0) return@RailButton
                    cropping = true
                    dialogError = null
                    val snapScale = scale
                    val snapOffset = offset
                    val snapVp = viewportPx
                    scope.launch {
                        val encoded = withContext(Dispatchers.Default) {
                            runCatching {
                                renderCroppedAvatarPng(
                                    source = source,
                                    viewportPx = snapVp,
                                    scale = snapScale,
                                    offsetX = snapOffset.x,
                                    offsetY = snapOffset.y,
                                    outputSize = 512,
                                )
                            }
                        }
                        cropping = false
                        encoded.onSuccess { pngBytes ->
                            onConfirmUpload(pngBytes) { errMsg -> dialogError = errMsg }
                        }.onFailure { err ->
                            dialogError = err.message ?: "裁剪失败，请重试。"
                        }
                    }
                },
                modifier = Modifier.fillMaxWidth(),
                style = RailButtonStyle.PRIMARY,
                icon = if (cropping || saving) "loader" else "check",
                enabled = !cropping && !saving,
                tag = "avatar-crop-confirm",
            )
            RailButton("取消", onDismiss, Modifier.fillMaxWidth(), style = RailButtonStyle.GHOST, enabled = !cropping && !saving)
        }
    }
}
