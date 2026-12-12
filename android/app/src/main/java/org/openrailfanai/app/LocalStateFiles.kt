package org.openrailfanai.app

import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import org.json.JSONObject
import java.io.File
import java.io.FileOutputStream
import java.nio.charset.StandardCharsets
import java.util.concurrent.ConcurrentHashMap

/** One reentrant transaction lock per physical state file, shared across repositories. */
internal object LocalStateFiles {
    private class Transactions {
        val revision = MutableStateFlow(0L)
        // Delivery may wait for loopback HTTP. It must never block unrelated state edits.
        val retractionDelivery = Any()
    }

    private val locks = ConcurrentHashMap<String, Transactions>()
    private fun transactions(file: File) = locks.computeIfAbsent(file.canonicalPath) { Transactions() }

    fun lockFor(file: File): Any = transactions(file)
    fun retractionLockFor(file: File): Any = transactions(file).retractionDelivery
    fun revisionFor(file: File): StateFlow<Long> = transactions(file).revision

    fun read(file: File): String = synchronized(lockFor(file)) {
        if (file.isFile) file.readText(StandardCharsets.UTF_8) else ""
    }

    fun replace(file: File, value: String) = synchronized(lockFor(file)) {
        JSONObject(value) // Reject an invalid whole-document replacement before touching the committed file.
        writeAtomically(file, value)
    }

    /** Merge only the keys changed by a retained WebView, preserving native repository updates. */
    fun applyPatch(file: File, changes: String) = synchronized(lockFor(file)) {
        val current = if (file.isFile) JSONObject(file.readText(StandardCharsets.UTF_8)) else JSONObject()
        writePatch(file, current, JSONObject(changes))
    }

    /** Check both session fields in the same transaction as the write. Other settings can change freely. */
    fun applyConversationPatch(file: File, changes: String, expectedRows: String, expectedId: String): Boolean =
        synchronized(lockFor(file)) {
            val current = if (file.isFile) JSONObject(file.readText(StandardCharsets.UTF_8)) else JSONObject()
            if (current.optString(ConversationStore.CONVERSATIONS_KEY) != expectedRows ||
                current.optString(ConversationStore.CURRENT_KEY) != expectedId) return@synchronized false
            writePatch(file, current, JSONObject(changes))
            true
        }

    private fun writePatch(file: File, current: JSONObject, patch: JSONObject) {
        if (patch.length() == 0) return
        patch.keys().forEach { key ->
            if (patch.isNull(key)) current.remove(key) else current.put(key, patch.get(key))
        }
        writeAtomically(file, current.toString())
    }

    /** Call while holding the file's transaction lock through the complete read/modify/write. */
    fun writeAtomically(file: File, value: String) {
        val revision = transactions(file).revision
        file.parentFile?.mkdirs()
        val temp = File.createTempFile(file.name + ".", ".tmp", file.parentFile)
        try {
            FileOutputStream(temp).use { output ->
                output.write(value.toByteArray(StandardCharsets.UTF_8))
                output.fd.sync()
            }
            // Android's private filesystem supports atomic replacement by rename.
            // Preserve the old committed file if replacement fails (including ENOSPC).
            check(temp.renameTo(file)) { "Unable to atomically update ${file.name}" }
            revision.value += 1
        } finally {
            temp.delete()
        }
    }
}
