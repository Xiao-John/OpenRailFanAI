package org.openrailfanai.app

import org.json.JSONObject
import org.json.JSONArray
import org.junit.Assert.*
import org.junit.Test
import java.io.File
import java.io.IOException
import java.util.UUID
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import kotlin.concurrent.thread

class MemorySourceEditsTest {
    private fun queued(dir: File): List<JSONObject> {
        val state = JSONObject(File(dir, "state.json").readText())
        return state.keys().asSequence().filter { it.startsWith(MEMORY_RETRACTION_PREFIX) }.map { key ->
            val item = JSONObject(state.getString(key))
            assertEquals(key, MEMORY_RETRACTION_PREFIX + UUID.fromString(item.getString("operation_id")))
            item
        }.toList()
    }

    @Test fun editQueuesRevocationAtomicallyAndRetryAfterRestartReusesTheOperationId() {
        val dir = createTempDir(prefix = "memory-edit-")
        try {
            val store = ConversationStore(dir, true)
            val id = store.create().id
            val first = PendingQuestion("原问题", "first", "request-a")
            store.addUser(id, first.query, first.userMeta())
            val stale = store.current()!!.messages
            store.addUser(id, "后续问题", JSONObject().put("message_id", "later"))
            assertFalse(store.commitUserTurn(id, "修改", first.userMeta(), 0, stale))
            assertTrue(queued(dir).isEmpty())
            val before = store.current()!!.messages
            val revision = store.fileRevision.value
            assertTrue(store.commitUserTurn(id, "修改", first.copy(requestRef = "request-b").userMeta(), 0, before))
            assertEquals(revision + 1, store.fileRevision.value)
            assertFalse(store.isAwaitingReply(id, first))
            assertEquals("修改", store.current()!!.messages.single().content)
            val body = queued(dir).single()
            assertEquals(id, body.getString("session_id"))
            assertEquals("""["first","later"]""", body.getJSONArray("source_ids").toString())
            val attempts = mutableListOf<String>()
            assertFalse(store.memoryRetractions.deliver {
                attempts.add(it.getString("operation_id"))
                throw IOException("response lost")
            })
            assertEquals(revision + 1, store.fileRevision.value)
            val restored = ConversationStore(dir, true)
            assertTrue(restored.memoryRetractions.deliver {
                attempts.add(it.getString("operation_id"))
                "unchanged"
            })
            assertEquals(List(2) { body.getString("operation_id") }, attempts)
            assertTrue(queued(dir).isEmpty())
            assertEquals("修改", restored.current()!!.messages.single().content)
        } finally { dir.deleteRecursively() }
    }

    @Test fun explicitTrimBatchesLargeImportsAndDeleteRevokesEvenOlderSources() {
        val dir = createTempDir(prefix = "memory-history-")
        try {
            val messages = JSONArray()
            repeat(123) { item ->
                messages.put(JSONObject().put("role", "user").put("content", "提问$item")
                    .put("meta", JSONObject().put("message_id", "source-$item")))
            }
            val row = JSONObject().put("id", "legacy").put("messages", messages)
            File(dir, "state.json").writeText(JSONObject().put(ConversationStore.CURRENT_KEY, "legacy")
                .put(ConversationStore.CONVERSATIONS_KEY, JSONArray().put(row).toString()).toString())
            val store = ConversationStore(dir, true)
            store.truncateFrom("legacy", 1)
            assertEquals(listOf(2, 120), queued(dir).map { it.getJSONArray("source_ids").length() }.sorted())
            assertTrue(queued(dir).all { !it.has("all_sources") })
            assertTrue(store.memoryRetractions.deliver { "retracted" })
            val revision = store.fileRevision.value
            store.delete("legacy")
            store.delete("legacy")
            assertEquals(revision + 1, store.fileRevision.value)
            assertNull(store.find("legacy"))
            val deletion = queued(dir).single()
            assertTrue(deletion.getBoolean("all_sources"))
            assertFalse(deletion.has("source_ids"))
            assertEquals("legacy", deletion.getString("session_id"))
        } finally { dir.deleteRecursively() }
    }

    @Test fun acknowledgementsDoNotOverwriteConcurrentWebEditsOrNewOperations() {
        val dir = createTempDir(prefix = "memory-concurrent-")
        try {
            val store = ConversationStore(dir, true)
            store.delete(store.create().id)
            val id = store.currentId()
            val file = File(dir, "state.json")
            val blocked = CountDownLatch(1)
            val release = CountDownLatch(1)
            var result: Boolean? = null
            val worker = thread {
                result = store.memoryRetractions.deliver {
                    blocked.countDown()
                    if (release.await(5, TimeUnit.SECONDS)) "retracted" else "timeout"
                }
            }
            try {
                assertTrue(blocked.await(5, TimeUnit.SECONDS))
                val snapshot = JSONObject(file.readText())
                val patch = JSONObject().put("theme", "dark")
                patch.queueMemoryRetraction(id, listOf("web-source"))
                assertTrue(LocalStateFiles.applyConversationPatch(file, patch.toString(),
                    snapshot.getString(ConversationStore.CONVERSATIONS_KEY), id))
                store.rename(id, "并发改名")
            } finally {
                release.countDown()
                worker.join(10_000)
            }
            assertFalse(worker.isAlive)
            assertEquals(false, result)
            assertEquals("并发改名", store.current()!!.title)
            assertEquals("dark", JSONObject(file.readText()).getString("theme"))
            assertEquals("web-source", queued(dir).single().getJSONArray("source_ids").getString(0))
            assertTrue(store.memoryRetractions.deliver { "unchanged" })
            assertTrue(queued(dir).isEmpty())
        } finally { dir.deleteRecursively() }
    }

    @Test fun pendingMemoryNeverBlocksDisabledRequestsOrExposesObsoleteSources() {
        val dir = createTempDir(prefix = "memory-policy-")
        try {
            val store = ConversationStore(dir, true)
            store.delete(store.create().id)
            val queue = store.memoryRetractions
            val disabled = MemorySettings(false, 1, 2, advancedEnabled = true)
            val automatic = disabled.copy(enabled = true)
            var posted = 0
            var background = 0
            var skipped = 0
            fun prepare(settings: MemorySettings?) = queue.modeForTurn(
                settings, { posted++; "not_acknowledged" }, { background++ }, { skipped++ })
            assertEquals("off", prepare(null))
            assertEquals("off", prepare(disabled))
            assertEquals(2, background)
            assertEquals(0, posted)
            assertEquals("off", prepare(automatic.copy(advancedEnabled = false)))
            assertEquals(1, skipped)
            assertTrue(runCatching { prepare(automatic) }.exceptionOrNull() is MemoryRetractionPendingException)
            assertEquals(2, posted)
            assertEquals(1, queued(dir).size)
            assertEquals("local", queue.modeForTurn(automatic, { "retracted" }, {}, {}))
            assertTrue(queued(dir).isEmpty())
        } finally { dir.deleteRecursively() }
    }

    @Test fun duplicateLegacyQuestionRetainsItsEvidenceAndEditingUsesANewSource() {
        val first = StoredMessage("user", "我喜欢靠窗", null, "legacy-one")
        val second = first.copy(id = "legacy-two")
        val messages = listOf(first, second)
        val kept = memorySourceIdentity("chat", first)
        assertEquals(kept, memorySourceIdentity("chat", second))
        assertTrue(retractedMemorySources("chat", messages, 1).isEmpty())
        val editId = editedMemorySource("chat", messages, 1, "我喜欢过道", null)
        assertNotEquals(kept, editId)
        assertTrue(retractedMemorySources("chat", messages, 1, editId, "我喜欢过道").isEmpty())
        assertEquals(kept, editedMemorySource("chat", messages, 1, first.content, null))
        assertEquals(listOf(kept), retractedMemorySources("chat", messages, 0))
    }

    @Test fun editKeepsIdentityAndTruncatesLaterSourcesWhileRegenerationKeepsOriginal() {
        val first = StoredMessage("user", "我喜欢靠窗", JSONObject().put("message_id", "source-one"))
        val later = StoredMessage("user", "另一条偏好", JSONObject().put("message_id", "source-two"))
        val messages = listOf(first, StoredMessage("assistant", "回复", null), later)
        assertEquals("source-one", memorySourceIdentity("chat", first))
        assertEquals(listOf("source-one", "source-two"), retractedMemorySources("chat", messages, 0, "source-one", "我喜欢过道"))
        assertEquals(listOf("source-two"), retractedMemorySources("chat", messages, 0, "source-one", first.content))
        assertTrue(retractedMemorySources("chat", messages, null, "new", "新问题").isEmpty())
    }

    @Test fun oldRequestsReuseSavedSourceOrBackendFallbackIdentity() {
        val legacy = StoredMessage("user", "我喜欢靠窗", null)
        assertEquals("original", memorySourceIdentity("chat", legacy, JSONObject().put("memory_source_id", "original")))
        val digest = memorySourceIdentity("chat", legacy)
        assertEquals(64, digest.length)
        assertEquals(digest, memorySourceIdentity("chat", legacy))
        assertEquals(digest, memorySourceIdentity("chat", legacy.copy(meta = JSONObject().put("message_id", JSONObject.NULL))))
        assertNotEquals(digest, editedMemorySource("chat", listOf(legacy), 0, "另一个问题", null))
        assertNotEquals(digest, memorySourceIdentity("other-chat", legacy))
    }
}
