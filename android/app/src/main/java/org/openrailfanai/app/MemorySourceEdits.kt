package org.openrailfanai.app

import org.json.JSONObject
import java.security.MessageDigest

/** Stable identity survives edit/regenerate; older backend fallback uses the same digest. */
internal fun memorySourceIdentity(sessionId: String, message: StoredMessage, snapshot: JSONObject? = null): String =
    message.meta?.optString("message_id")?.takeIf(String::isNotBlank)
        ?: snapshot?.optString("memory_source_id")?.takeIf(String::isNotBlank)
        ?: MessageDigest.getInstance("SHA-256").digest((sessionId + "\n" + message.content).toByteArray(Charsets.UTF_8))
            .joinToString("") { "%02x".format(it.toInt() and 0xff) }

internal fun retractedMemorySources(sessionId: String, messages: List<StoredMessage>, truncateAt: Int?, reusedId: String, newText: String): List<String> =
    if (truncateAt == null) emptyList() else messages.drop(truncateAt.coerceAtLeast(0)).filter { it.role == "user" }
        .mapNotNull { message -> memorySourceIdentity(sessionId, message).takeUnless { it == reusedId && message.content == newText } }
        .distinct()
