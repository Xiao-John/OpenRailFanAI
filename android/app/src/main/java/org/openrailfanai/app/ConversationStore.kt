package org.openrailfanai.app

import android.content.Context
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.nio.charset.StandardCharsets
import java.util.UUID

data class StoredMessage(val role: String, val content: String, val meta: JSONObject?, val id: String = "")

internal fun StoredMessage.sameMessage(other: StoredMessage?): Boolean =
    this === other || (other != null && role == other.role && id == other.id && content == other.content &&
        meta?.toString() == other.meta?.toString())

/** Editing can reuse a memory source ID. A fresh request reference distinguishes each generation. */
internal data class PendingQuestion(
    val query: String,
    val messageId: String = UUID.randomUUID().toString(),
    val requestRef: String? = null,
) {
    fun userMeta(): JSONObject = JSONObject().put("message_id", messageId).put("request_ref", requestRef)

    fun matches(message: StoredMessage?): Boolean {
        val meta = message?.meta ?: return false
        return message.role == "user" && messageId.isNotBlank() && message.id == messageId &&
            message.content == query && meta.optString("message_id") == messageId &&
            meta.optString("request_ref") == requestRef.orEmpty()
    }
}

internal enum class ReplyPlacement { LATEST, EARLIER, STALE }

data class StoredConversation(
    val id: String,
    val title: String,
    val titleAuto: Boolean,
    val createdAt: Long,
    val updatedAt: Long,
    val messages: List<StoredMessage>,
    val totalTokens: Long = 0L,
) {
    internal fun requestReferences(): Set<String> = messages
        .mapNotNull { it.meta?.optString("request_ref")?.takeIf(String::isNotBlank) }.toSet()
}

/** The drawer keeps searchable text only. Large cards, attachments and model traces stay out of this snapshot. */
internal data class HistoryConversation(val id: String, val title: String, val updatedAt: Long, val texts: List<String>)

/** Uses the existing WebUI session fields and retains all unknown JSON fields for old clients. */
class ConversationStore private constructor(private val directory: File) {
    constructor(context: Context) : this(context.applicationContext.filesDir)
    internal constructor(directory: File, isolated: Boolean) : this(directory)

    internal val fileRevision = LocalStateFiles.revisionFor(File(directory, STATE_FILE))
    internal val memoryRetractions = MemoryRetractionQueue(File(directory, STATE_FILE))
    fun all(): List<StoredConversation> = synchronized(lock) { readState().optString(CONVERSATIONS_KEY).toJSONArray().mapConversations() }
    fun currentId(): String = synchronized(lock) { readState().optString(CURRENT_KEY) }
    fun current(): StoredConversation? = synchronized(lock) {
        val state = readState()
        state.row(state.optString(CURRENT_KEY))?.toConversation()
    }

    internal fun find(id: String): StoredConversation? = synchronized(lock) { readState().row(id)?.toConversation() }

    private fun JSONObject.row(id: String): JSONObject? {
        return optString(CONVERSATIONS_KEY).toJSONArray().row(id)
    }

    private fun JSONArray.row(id: String): JSONObject? {
        for (index in 0 until length()) {
            val row = optJSONObject(index) ?: continue
            if (row.optString("id") == id) return row
        }
        return null
    }

    internal fun history(): List<HistoryConversation> {
        val snapshot = synchronized(lock) { readState().optString(CONVERSATIONS_KEY) }
        val rows = snapshot.toJSONArray()
        return (0 until rows.length()).mapNotNull { index ->
            val row = rows.optJSONObject(index) ?: return@mapNotNull null
            val id = row.optString("id").takeIf(String::isNotBlank) ?: return@mapNotNull null
            val messages = row.optJSONArray("messages") ?: JSONArray()
            val texts = (0 until messages.length()).mapNotNull { messages.optJSONObject(it)?.optString("content") }
            val title = row.optString("title", "新对话")
            val displayTitle = if (title == "未命名对话" && row.optBoolean("titleAuto", true) && !row.optBoolean("titleGenerated")) {
                firstQuestion(messages)?.let(::shortTitle) ?: title
            } else title
            HistoryConversation(id, displayTitle, row.optLong("updatedAt"), texts)
        }.distinctBy { it.id }.sortedByDescending { it.updatedAt }
    }

    private fun emptyConversation(): JSONObject {
        val now = System.currentTimeMillis()
        return JSONObject().put("id", UUID.randomUUID().toString()).put("title", "新对话").put("titleAuto", true)
            .put("createdAt", now).put("updatedAt", now).put("messages", JSONArray())
    }

    fun create(): StoredConversation {
        return synchronized(lock) {
            val raw = emptyConversation()
            val state = readState()
            val existing = state.optString(CONVERSATIONS_KEY).toJSONArray()
            val list = JSONArray().put(raw)
            for (index in 0 until existing.length()) list.put(existing.opt(index))
            state.put(CONVERSATIONS_KEY, list.toString()).put(CURRENT_KEY, raw.getString("id"))
            persist(state)
            return raw.toConversation()
        }
    }

    fun pendingOrCreate(): StoredConversation {
        return synchronized(lock) {
            val pending = all().firstOrNull { it.messages.isEmpty() }
            if (pending != null) {
                select(pending.id)
                return pending
            }
            return create()
        }
    }

    fun draft(id: String): String = synchronized(lock) { readState().row(id)?.optString("draft", "").orEmpty() }

    fun saveDraft(id: String, text: String) {
        return synchronized(lock) {
            if (draft(id) != text) mutate(id) { it.put("draft", text) }
        }
    }

    fun draftAttachments(): Map<String, JSONObject> {
        return synchronized(lock) {
            val rows = readState().optString(CONVERSATIONS_KEY).toJSONArray()
            return buildMap {
                for (index in 0 until rows.length()) {
                    val row = rows.optJSONObject(index) ?: continue
                    row.optJSONObject("draftAttachment")?.let { put(row.getString("id"), JSONObject(it.toString())) }
                }
            }
        }
    }

    fun saveDraftAttachment(id: String, ref: JSONObject?) {
        return synchronized(lock) {
            mutate(id) { if (ref == null) it.remove("draftAttachment") else it.put("draftAttachment", JSONObject(ref.toString())) }
        }
    }

    fun requestReferences(id: String): Set<String> = find(id)?.requestReferences().orEmpty()

    fun select(id: String) {
        return synchronized(lock) {
            val state = readState()
            if (state.optString(CURRENT_KEY) == id || state.row(id) == null) return
            persist(state.put(CURRENT_KEY, id))
        }
    }

    fun rename(id: String, title: String) {
        return synchronized(lock) {
            mutate(id) { conversation ->
                val clean = title.trim()
                conversation.put("title", clean.ifBlank { "新对话" }).put("titleAuto", clean.isBlank()).put("titleGenerated", false)
                    .put("updatedAt", System.currentTimeMillis())
            }
        }
    }

    fun delete(id: String) {
        return synchronized(lock) {
            val state = readState()
            val list = state.optString(CONVERSATIONS_KEY).toJSONArray()
            if (list.row(id) == null) return@synchronized
            val next = JSONArray()
            for (index in 0 until list.length()) {
                val item = list.optJSONObject(index) ?: continue
                if (item.optString("id") != id) next.put(item)
            }
            if (next.length() == 0) next.put(emptyConversation())
            state.put(CONVERSATIONS_KEY, next.toString())
            if (next.row(state.optString(CURRENT_KEY)) == null) {
                state.put(CURRENT_KEY, next.getJSONObject(0).getString("id"))
            }
            // An explicit deletion also revokes sources which aged out of the local message window.
            state.queueMemoryRetraction(id, allSources = true)
            persist(state)
        }
    }

    fun addUser(id: String, text: String, meta: JSONObject? = null) {
        commitUserTurn(id, text, meta)
    }

    /** An edit and its replacement must be visible together or not committed at all. */
    internal fun commitUserTurn(
        id: String,
        text: String,
        meta: JSONObject?,
        truncateAt: Int? = null,
        expected: List<StoredMessage>? = null,
        clearDraft: Boolean = false,
    ): Boolean = synchronized(lock) {
        val state = readState()
        val rows = state.optString(CONVERSATIONS_KEY).toJSONArray()
        val conversation = rows.row(id) ?: return@synchronized false
        if (truncateAt != null) {
            val current = conversation.optJSONArray("messages") ?: JSONArray()
            if (expected == null || truncateAt !in 0..expected.size || current.length() != expected.size) return@synchronized false
            for (i in expected.indices) {
                val stored = current.optJSONObject(i) ?: return@synchronized false
                if (!expected[i].sameMessage(stored.toMessage())) return@synchronized false
            }
            val replacementId = memorySourceIdentity(id, StoredMessage("user", text, meta))
            state.queueMemoryRetraction(id, retractedMemorySources(id, expected, truncateAt, replacementId, text))
            conversation.truncate(truncateAt)
        }
        val now = System.currentTimeMillis()
        conversation.put("totalTokens", conversation.recordedTokenTotal())
        val messages = conversation.optJSONArray("messages") ?: JSONArray()
        messages.put(JSONObject().put("role", "user").put("content", text)
            .put("id", meta?.optString("message_id")?.takeIf(String::isNotBlank) ?: UUID.randomUUID().toString())
            .put("createdAt", now).also { if (meta != null) it.put("meta", meta) })
        conversation.put("messages", trimMessages(messages)).put("updatedAt", now)
        if (clearDraft) conversation.remove("draft")
        if (conversation.optBoolean("titleAuto", true) && !conversation.optBoolean("titleGenerated", false)) {
            firstQuestion(messages)?.let { conversation.put("title", shortTitle(it)) }
        }
        persist(state.put(CONVERSATIONS_KEY, rows.toString()))
        true
    }

    /** Check again after potentially slow memory synchronization and attachment reads. */
    internal fun isAwaitingReply(id: String, question: PendingQuestion): Boolean = synchronized(lock) {
        readState().row(id)?.optJSONArray("messages")?.replyPosition(question) != null
    }

    private fun JSONArray.replyPosition(question: PendingQuestion): Int? {
        var target = -1
        for (index in 0 until length()) {
            val message = optJSONObject(index)?.toMessage() ?: return null
            if (message.id == question.messageId ||
                (question.requestRef != null && message.meta?.optString("request_ref") == question.requestRef)) {
                // An ambiguous ID, a replacement or an already answered request must never match.
                if (target >= 0 || !question.matches(message)) return null
                target = index
            }
        }
        val next = target + 1
        if (target < 0 || (next < length() && optJSONObject(next)?.optString("role") != "user")) return null
        // The oldest question would be evicted by trimming the inserted reply.
        if (length() - target >= MAX_MESSAGES) return null
        return next
    }

    /** Validate and place the reply in one transaction, even if a different client has since appended turns. */
    internal fun commitReply(
        id: String, question: PendingQuestion, content: String, meta: JSONObject, consumedAttachmentId: String? = null,
    ): ReplyPlacement =
        synchronized(lock) {
            val state = readState()
            val rows = state.optString(CONVERSATIONS_KEY).toJSONArray()
            val conversation = rows.row(id) ?: return@synchronized ReplyPlacement.STALE
            val messages = conversation.optJSONArray("messages") ?: return@synchronized ReplyPlacement.STALE
            val insertAt = messages.replyPosition(question) ?: return@synchronized ReplyPlacement.STALE
            val reply = JSONObject().also { copy -> meta.keys().forEach { key -> copy.put(key, meta.get(key)) } }
                .put("query", question.query).put("request_ref", question.requestRef)
            conversation.insertAssistant(messages, insertAt, content, reply)
            if (insertAt == messages.length() && !consumedAttachmentId.isNullOrBlank() &&
                conversation.optJSONObject("draftAttachment")?.optString("id") == consumedAttachmentId) {
                conversation.remove("draftAttachment")
            }
            persist(state.put(CONVERSATIONS_KEY, rows.toString()))
            if (insertAt == messages.length()) ReplyPlacement.LATEST else ReplyPlacement.EARLIER
        }

    /** For standalone historical records without an associated in-flight question. */
    internal fun addAssistant(id: String, content: String, meta: JSONObject) = synchronized(lock) {
        mutate(id) { conversation ->
            val messages = conversation.optJSONArray("messages") ?: JSONArray()
            conversation.insertAssistant(messages, messages.length(), content, meta)
        }
    }

    private fun JSONObject.insertAssistant(messages: JSONArray, index: Int, content: String, meta: JSONObject) {
        val now = System.currentTimeMillis()
        val reply = JSONObject().put("role", "assistant").put("content", content).put("meta", meta)
            .put("id", UUID.randomUUID().toString()).put("createdAt", now)
        val updated = JSONArray()
        for (i in 0..messages.length()) {
            if (i == index) updated.put(reply)
            if (i < messages.length()) updated.put(messages.get(i))
        }
        put("totalTokens", recordedTokenTotal() + (replyTokenUsage(meta) ?: 0L))
        put("messages", trimMessages(updated)).put("updatedAt", now)
    }

    /** Explicit standalone trim. Edit and regenerate callers use commitUserTurn. */
    fun truncateFrom(id: String, keepCount: Int) = synchronized(lock) {
        val state = readState()
        val rows = state.optString(CONVERSATIONS_KEY).toJSONArray()
        val row = rows.row(id) ?: return@synchronized
        val before = row.toConversation().messages
        val keep = keepCount.coerceIn(0, before.size)
        if (keep == before.size) return@synchronized
        state.queueMemoryRetraction(id, retractedMemorySources(id, before, keep))
        row.truncate(keep)
        row.put("updatedAt", System.currentTimeMillis())
        persist(state.put(CONVERSATIONS_KEY, rows.toString()))
    }

    private fun JSONObject.truncate(keepCount: Int) {
        val messages = optJSONArray("messages") ?: JSONArray()
        val kept = JSONArray()
        var tokenSum = optLong("titleTokens", 0L).coerceAtLeast(0L)
        for (i in 0 until keepCount) {
            val item = messages.getJSONObject(i)
            kept.put(item)
            if (item.optString("role") == "assistant") {
                tokenSum += replyTokenUsage(item.optJSONObject("meta")) ?: 0L
            }
        }
        put("messages", kept)
        put("totalTokens", tokenSum)
    }

    fun needsGeneratedTitle(id: String): Boolean {
        return synchronized(lock) {
            return readState().row(id)
                ?.let { it.optBoolean("titleAuto", true) && !it.optBoolean("titleGenerated", false) } ?: false
        }
    }

    fun applyGeneratedTitle(id: String, title: String, tokens: Long = 0L) {
        return synchronized(lock) {
            mutate(id) { item ->
                item.put("totalTokens", item.recordedTokenTotal() + tokens.coerceAtLeast(0L))
                item.put("titleTokens", item.optLong("titleTokens") + tokens.coerceAtLeast(0L))
                if (item.optBoolean("titleAuto", true) && !item.optBoolean("titleGenerated", false)) {
                    item.put("title", title.take(24)).put("titleGenerated", true)
                }
            }
        }
    }

    fun search(query: String): List<StoredConversation> {
        val normalized = query.trim()
        return all().filter { item -> normalized.isBlank() || item.title.contains(normalized, ignoreCase = true) ||
            item.messages.any { it.content.contains(normalized, ignoreCase = true) } }
            .sortedByDescending { it.updatedAt }
    }

    private fun firstQuestion(messages: JSONArray): String? =
        (0 until messages.length()).firstNotNullOfOrNull { i ->
            messages.optJSONObject(i)?.takeIf { it.optString("role") == "user" }
                ?.optString("content")?.takeIf(String::isNotBlank)
        }

    private fun shortTitle(text: String): String {
        val line = text.trim().replace(Regex("\\s+"), " ")
        return if (line.codePointCount(0, line.length) > 18) line.substring(0, line.offsetByCodePoints(0, 18)) + "…" else line
    }

    fun subtitle(conversation: StoredConversation): String {
        val result = conversation.messages.asReversed().firstNotNullOfOrNull { message ->
            message.meta?.optJSONArray("displayResults")?.optJSONObject(0)
        }
        if (result != null) when (result.optString("kind")) {
            "emu_routing" -> return "${result.optJSONArray("records")?.length() ?: 0} 条交路记录"
            "train_schedule" -> {
                val from = result.optString("from_station"); val to = result.optString("to_station")
                if (from.isNotBlank() && to.isNotBlank()) return "$from → $to"
                return listOf(result.optString("train_code"), result.optString("date")).filter(String::isNotBlank).joinToString(" · ")
            }
        }
        val text = conversation.messages.lastOrNull { it.role == "user" }?.content.orEmpty()
        if (text == conversation.title || text.take(18) + "…" == conversation.title) return ""
        return if (text.length > 24) text.take(24) + "…" else text
    }

    private val lock = LocalStateFiles.lockFor(File(directory, STATE_FILE))

    private fun mutate(id: String, action: (JSONObject) -> Unit) {
        val state = readState()
        val list = state.optString(CONVERSATIONS_KEY).toJSONArray()
        var found = false
        for (index in 0 until list.length()) {
            val item = list.optJSONObject(index) ?: continue
            if (item.optString("id") == id) { action(item); found = true; break }
        }
        if (found) persist(state.put(CONVERSATIONS_KEY, list.toString()))
    }

    private fun trimMessages(messages: JSONArray): JSONArray {
        val first = (messages.length() - MAX_MESSAGES).coerceAtLeast(0)
        return JSONArray().also { result -> for (index in first until messages.length()) result.put(messages.opt(index)) }
    }

    private fun readState(): JSONObject = runCatching { val file = File(directory, STATE_FILE); if (file.isFile) JSONObject(file.readText(StandardCharsets.UTF_8)) else JSONObject() }.getOrDefault(JSONObject())

    private fun persist(state: JSONObject) {
        val file = File(directory, STATE_FILE)
        val backup = File(directory, BACKUP_FILE)
        if (file.isFile && !backup.exists()) file.copyTo(backup)
        LocalStateFiles.writeAtomically(file, state.toString())
    }

    private fun String.toJSONArray(): JSONArray = runCatching { JSONArray(this) }.getOrDefault(JSONArray())

    private fun JSONArray.mapConversations(): List<StoredConversation> = (0 until length()).mapNotNull { optJSONObject(it)?.toConversation() }

    private fun JSONObject.recordedTokenTotal(): Long {
        if (has("totalTokens")) return optLong("totalTokens").coerceAtLeast(0L)
        val messages = optJSONArray("messages") ?: return 0L
        return (0 until messages.length()).sumOf { index ->
            messages.optJSONObject(index)?.takeIf { it.optString("role") == "assistant" }
                ?.optJSONObject("meta")?.let { replyTokenUsage(it) } ?: 0L
        }
    }

    private fun JSONObject.toMessage(): StoredMessage =
        StoredMessage(optString("role"), optString("content"), optJSONObject("meta"), optString("id"))

    private fun JSONObject.toConversation(): StoredConversation {
        val messages = optJSONArray("messages") ?: JSONArray()
        return StoredConversation(
            id = optString("id"), title = optString("title", "新对话"), titleAuto = optBoolean("titleAuto", true),
            createdAt = optLong("createdAt"), updatedAt = optLong("updatedAt"),
            totalTokens = recordedTokenTotal(),
            messages = (0 until messages.length()).mapNotNull { index -> messages.optJSONObject(index)?.toMessage() },
        )
    }

    companion object {
        private const val STATE_FILE = "state.json"
        private const val BACKUP_FILE = "state.json.pre-compose-sessions.bak"
        internal const val CONVERSATIONS_KEY = "railfan_conversations_v1"
        internal const val CURRENT_KEY = "railfan_current_conv_v1"
        private const val MAX_MESSAGES = 120
    }
}

/** Server-reported usage only; missing values are not estimated from text. */
internal fun replyTokenUsage(meta: JSONObject?): Long? {
    val usage = meta?.optJSONObject("usage") ?: return null
    if (usage.has("total_tokens") && !usage.isNull("total_tokens")) {
        return usage.optLong("total_tokens").coerceAtLeast(0L)
    }
    if (usage.has("prompt_tokens") && usage.has("completion_tokens")) {
        return usage.optLong("prompt_tokens").coerceAtLeast(0L) + usage.optLong("completion_tokens").coerceAtLeast(0L)
    }
    return null
}
