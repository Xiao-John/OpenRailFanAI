package org.openrailfanai.app

import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.io.IOException
import java.security.MessageDigest
import java.util.UUID

private fun JSONObject?.sourceId(key: String): String? =
    (this?.opt(key) as? String)?.takeIf { it.isNotBlank() && it.length <= 128 && it.none { ch -> ch.code < 32 } }

/** Stable identity survives edit/regenerate; older backend fallback uses the same digest. */
internal fun memorySourceIdentity(sessionId: String, message: StoredMessage, snapshot: JSONObject? = null): String =
    message.meta.sourceId("message_id")
        ?: snapshot.sourceId("memory_source_id")
        ?: MessageDigest.getInstance("SHA-256").digest((sessionId + "\n" + message.content).toByteArray(Charsets.UTF_8))
            .joinToString("") { "%02x".format(it.toInt() and 0xff) }

private fun retainedSources(sessionId: String, messages: List<StoredMessage>, keep: Int) =
    messages.asSequence().take(keep.coerceAtLeast(0)).filter { it.role == "user" }
        .map { memorySourceIdentity(sessionId, it) }.toSet()

/** Older clients gave repeated identical questions the same digest. Editing one must not rewrite its sibling. */
internal fun editedMemorySource(
    sessionId: String, messages: List<StoredMessage>, index: Int, newText: String, snapshot: JSONObject?,
): String {
    val target = messages[index]
    val source = memorySourceIdentity(sessionId, target, snapshot)
    val legacy = target.meta.sourceId("message_id") == null && snapshot.sourceId("memory_source_id") == null
    return if (newText != target.content && (legacy || source in retainedSources(sessionId, messages, index))) {
        UUID.randomUUID().toString()
    } else source
}

internal fun retractedMemorySources(
    sessionId: String, messages: List<StoredMessage>, truncateAt: Int?, reusedId: String? = null, newText: String? = null,
): List<String> {
    if (truncateAt == null) return emptyList()
    val kept = retainedSources(sessionId, messages, truncateAt)
    return messages.drop(truncateAt.coerceAtLeast(0)).filter { it.role == "user" }
        .mapNotNull { message ->
            memorySourceIdentity(sessionId, message).takeUnless { it in kept || (it == reusedId && message.content == newText) }
        }.distinct()
}

internal const val MEMORY_RETRACTION_PREFIX = "railfan_memory_retraction_v1_"

/** Called on the same state object and in the same file transaction as the visible edit or deletion. */
internal fun JSONObject.queueMemoryRetraction(sessionId: String, sources: List<String> = emptyList(), allSources: Boolean = false) {
    val batches = if (allSources) listOf(emptyList<String>()) else sources.distinct().chunked(120)
    for (batch in batches) {
        val operation = UUID.randomUUID().toString()
        val body = JSONObject().put("session_id", sessionId).put("operation_id", operation)
        if (allSources) body.put("all_sources", true) else body.put("source_ids", JSONArray(batch))
        put(MEMORY_RETRACTION_PREFIX + operation, body.toString())
    }
}

internal class MemoryRetractionPendingException : IllegalStateException(
    "旧消息的自动记忆尚未撤回，已保留修改。请稍后点击重试。"
)

/**
 * Shares one top-level string per operation with the retained WebUI. The file lock protects only
 * snapshots and acknowledgements. Replays after an interrupted acknowledgement reuse the same ID.
 */
internal class MemoryRetractionQueue(private val file: File) {
    private val deliveryLock = LocalStateFiles.retractionLockFor(file)

    private fun operation(key: String, raw: String): JSONObject {
        val body = JSONObject(raw)
        val operation = requireNotNull(body.sourceId("operation_id"))
        require(key == MEMORY_RETRACTION_PREFIX + operation)
        val clean = JSONObject().put("operation_id", operation).put("session_id", requireNotNull(body.sourceId("session_id")))
        if (body.opt("all_sources") == true) {
            require(!body.has("source_ids") || body.optJSONArray("source_ids")?.length() == 0)
            return clean.put("all_sources", true)
        }
        val sources = body.getJSONArray("source_ids")
        require(sources.length() in 1..120 && (0 until sources.length()).all { i ->
            val value = sources.opt(i)
            value is String && value.isNotBlank() && value.length <= 128 && value.none { ch -> ch.code < 32 }
        })
        return clean.put("source_ids", sources)
    }

    fun deliver(post: (JSONObject) -> String): Boolean = synchronized(deliveryLock) {
        runCatching {
            val snapshot = LocalStateFiles.read(file)
            if (!snapshot.contains(MEMORY_RETRACTION_PREFIX)) return@synchronized true
            val state = JSONObject(snapshot)
            val acknowledged = mutableMapOf<String, String>()
            for (key in state.keys()) {
                if (!key.startsWith(MEMORY_RETRACTION_PREFIX)) continue
                if (Thread.currentThread().isInterrupted) break
                val raw = state.opt(key) as? String ?: continue
                val sent = runCatching {
                    when (post(operation(key, raw))) {
                        "retracted", "unchanged" -> true
                        else -> false
                    }
                }
                if (sent.getOrDefault(false)) acknowledged[key] = raw
                if (sent.exceptionOrNull() is IOException) break
            }
            synchronized(LocalStateFiles.lockFor(file)) {
                val current = JSONObject(LocalStateFiles.read(file))
                var changed = false
                for ((key, raw) in acknowledged) {
                    if (current.opt(key) == raw) {
                        current.remove(key)
                        changed = true
                    }
                }
                if (changed) LocalStateFiles.writeAtomically(file, current.toString())
                current.keys().asSequence().none { it.startsWith(MEMORY_RETRACTION_PREFIX) }
            }
        }.getOrDefault(false)
    }

    /** Memory-off requests proceed immediately. Only a successful sync may expose prior memory. */
    fun modeForTurn(
        settings: MemorySettings?, post: (JSONObject) -> String,
        retryInBackground: () -> Unit, onMemorySkipped: () -> Unit,
    ): String {
        if (settings?.enabled != true) {
            retryInBackground()
            return "off"
        }
        if (deliver(post)) return "local"
        if (settings.advancedEnabled) throw MemoryRetractionPendingException()
        onMemorySkipped()
        return "off"
    }
}
