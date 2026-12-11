package org.openrailfanai.app

import org.json.JSONObject
import java.io.File
import java.io.FileOutputStream
import java.nio.charset.StandardCharsets
import java.util.concurrent.ConcurrentHashMap

/** One reentrant transaction lock per physical state file, shared across repositories. */
internal object LocalStateFiles {
    private val locks = ConcurrentHashMap<String, Any>()

    fun lockFor(file: File): Any = locks.computeIfAbsent(file.canonicalPath) { Any() }

    fun read(file: File): String = synchronized(lockFor(file)) {
        if (file.isFile) file.readText(StandardCharsets.UTF_8) else ""
    }

    fun replace(file: File, value: String) = synchronized(lockFor(file)) {
        JSONObject(value) // Reject an invalid whole-document replacement before touching the committed file.
        writeAtomically(file, value)
    }

    /** Merge only the keys changed by a retained WebView, preserving native repository updates. */
    fun applyPatch(file: File, changes: String) = synchronized(lockFor(file)) {
        val patch = JSONObject(changes)
        val current = if (file.isFile) JSONObject(file.readText(StandardCharsets.UTF_8)) else JSONObject()
        patch.keys().forEach { key ->
            if (patch.isNull(key)) current.remove(key) else current.put(key, patch.get(key))
        }
        writeAtomically(file, current.toString())
    }

    /** Call while holding the file's transaction lock through the complete read/modify/write. */
    fun writeAtomically(file: File, value: String) {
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
        } finally {
            temp.delete()
        }
    }
}
