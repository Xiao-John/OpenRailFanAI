package org.openrailfanai.app

import androidx.test.platform.app.InstrumentationRegistry
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test
import java.io.File
import java.util.concurrent.ConcurrentLinkedQueue
import java.util.concurrent.CyclicBarrier
import kotlin.concurrent.thread

class SharedStateConcurrencyTest {
    @Test fun simultaneousReplyRetryAndNewTurnKeepExactlyOneMatchedAnswer() {
        val dir = createTempDir(prefix = "parallel-answers-")
        try {
            val writer = ConversationStore(dir, true)
            val other = ConversationStore(File(dir, "."), true)
            val id = writer.create().id
            val question = PendingQuestion("上海", "source-a", "request-a")
            writer.addUser(id, question.query, question.userMeta())
            val placements = ConcurrentLinkedQueue<ReplyPlacement>()
            fun reply(store: ConversationStore) {
                placements.add(store.commitReply(id, question, "上海站",
                    JSONObject().put("usage", JSONObject().put("total_tokens", 5))))
            }
            workers({ reply(writer) }, { reply(other) }, { other.addUser(id, "下一站") })
            assertEquals(1, placements.count { it == ReplyPlacement.STALE })
            val current = writer.current()!!
            assertEquals(listOf("上海", "上海站", "下一站"), current.messages.map { it.content })
            assertEquals(5L, current.totalTokens)
        } finally { dir.deleteRecursively() }
    }

    private fun workers(vararg actions: () -> Unit) {
        val start = CyclicBarrier(actions.size)
        val failures = ConcurrentLinkedQueue<Throwable>()
        val threads = actions.map { action -> thread {
            try { start.await(); action() } catch (error: Throwable) { failures.add(error) }
        } }
        threads.forEach { it.join(15_000); assertFalse("Storage worker did not finish", it.isAlive) }
        assertTrue("Storage failures: ${failures.map { it.javaClass.simpleName }}", failures.isEmpty())
    }

    @Test fun canonicalAliasesShareSessionCredentials() {
        val root = File(InstrumentationRegistry.getInstrumentation().targetContext.cacheDir, "state-alias-${System.nanoTime()}").apply { mkdirs() }
        try {
            MainSettingsRepository(root, true).save(listOf(ProviderConfig("fixture", "Fixture", "https://example.invalid", "model", key = "fixture-session-key")), "fixture", false)
            assertEquals("fixture-session-key", MainSettingsRepository(File(root, "."), true).entries().single().key)
            assertFalse(File(root, "state.json").readText().contains("fixture-session-key"))
        } finally { root.deleteRecursively() }
    }

    @Test fun failedAtomicReplacementPreservesTheCommittedTarget() {
        val root = File(InstrumentationRegistry.getInstrumentation().targetContext.cacheDir, "state-replace-${System.nanoTime()}").apply { mkdirs() }
        try {
            val blocked = File(root, "committed.json").apply { mkdirs() }
            File(blocked, "original").writeText("committed content")
            val result = runCatching { LocalStateFiles.writeAtomically(blocked, "replacement") }
            assertTrue("Replacing a nonempty directory must fail", result.isFailure)
            assertEquals("committed content", File(blocked, "original").readText())
            assertFalse(root.listFiles().orEmpty().any { it.name.endsWith(".tmp") })

            val state = File(root, "state.json").apply { writeText("{\"committed\":true}") }
            assertTrue(runCatching { LocalStateFiles.replace(state, "invalid JSON") }.isFailure)
            assertEquals("{\"committed\":true}", state.readText())
        } finally { root.deleteRecursively() }
    }

    @Test fun multipleConversationInstancesAndSettingsPreserveAllWrites() {
        val root = File(InstrumentationRegistry.getInstrumentation().targetContext.cacheDir, "state-concurrent-${System.nanoTime()}").apply { mkdirs() }
        try {
            val first = ConversationStore(root, true)
            val id = first.create().id
            val second = ConversationStore(File(root, "."), true)
            val settings = MainSettingsRepository(root, true)
            workers(
                { repeat(30) { first.addUser(id, "first-$it") } },
                { repeat(30) { second.addUser(id, "second-$it") } },
                { repeat(40) { settings.setTheme(if (it % 2 == 0) "light" else "dark") } },
                { repeat(40) {
                    LocalStateFiles.applyPatch(File(root, "state.json"), JSONObject().put("bridge_marker", it).toString())
                } },
            )
            val messages = ConversationStore(root, true).all().single().messages
            assertEquals(60, messages.size)
            assertEquals((0 until 30).map { "first-$it" }.toSet() + (0 until 30).map { "second-$it" }, messages.map { it.content }.toSet())
            assertEquals("dark", MainSettingsRepository(root, true).theme())
            assertEquals(39, JSONObject(File(root, "state.json").readText()).getInt("bridge_marker"))
            LocalStateFiles.applyPatch(File(root, "state.json"), "{\"bridge_marker\":null}")
            assertFalse(JSONObject(File(root, "state.json").readText()).has("bridge_marker"))
            assertFalse(root.listFiles().orEmpty().any { it.name.endsWith(".tmp") })
        } finally { root.deleteRecursively() }
    }

    @Test fun conversationPatchRejectsStaleRowsAndSelectionButAllowsUnrelatedSettings() {
        val root = File(InstrumentationRegistry.getInstrumentation().targetContext.cacheDir, "state-check-${System.nanoTime()}").apply { mkdirs() }
        try {
            val store = ConversationStore(root, true)
            val other = ConversationStore(File(root, "."), true)
            val first = store.create().id
            val second = store.create().id
            val file = File(root, "state.json")
            val originalRows = JSONObject(file.readText()).getString(ConversationStore.CONVERSATIONS_KEY)
            val marker = JSONObject().put("bridge_marker", "applied").toString()
            other.select(first)
            val selected = store.fileRevision.value
            assertFalse(LocalStateFiles.applyConversationPatch(file, marker, originalRows, second))
            assertEquals(selected, store.fileRevision.value)
            other.addUser(first, "原生新增")
            assertFalse(LocalStateFiles.applyConversationPatch(file, marker, originalRows, first))
            val saved = JSONObject(file.readText())
            assertFalse(saved.has("bridge_marker"))
            val latestRows = saved.getString(ConversationStore.CONVERSATIONS_KEY)
            MainSettingsRepository(root, true).setTheme("dark")
            val revision = store.fileRevision.value
            assertTrue(LocalStateFiles.applyConversationPatch(file, marker, latestRows, first))
            assertEquals(revision + 1, other.fileRevision.value)
            assertEquals("applied", JSONObject(file.readText()).getString("bridge_marker"))
            assertEquals("dark", MainSettingsRepository(root, true).theme())
            assertEquals("原生新增", store.current()!!.messages.single().content)
        } finally { root.deleteRecursively() }
    }

    @Test fun bridgeReadModifyRetryAndComposeAppendsCommitExactlyOnce() {
        val root = File(InstrumentationRegistry.getInstrumentation().targetContext.cacheDir, "state-bridge-${System.nanoTime()}").apply { mkdirs() }
        try {
            val store = ConversationStore(root, true)
            val id = store.create().id
            val file = File(root, "state.json")
            workers(
                { repeat(24) { store.addUser(id, "native-$it") } },
                { repeat(24) { sequence ->
                    while (true) {
                        val before = JSONObject(LocalStateFiles.read(file))
                        val value = before.getString(ConversationStore.CONVERSATIONS_KEY)
                        val rows = JSONArray(value)
                        rows.getJSONObject(0).getJSONArray("messages").put(
                            JSONObject().put("id", "web-$sequence").put("role", "user").put("content", "web-$sequence"),
                        )
                        val patch = JSONObject().put(ConversationStore.CONVERSATIONS_KEY, rows.toString())
                        if (LocalStateFiles.applyConversationPatch(file, patch.toString(), value, id)) break
                    }
                } },
            )
            val messages = store.find(id)!!.messages
            assertEquals(48, messages.size)
            assertEquals((0 until 24).flatMap { listOf("web-$it", "native-$it") }.toSet(), messages.map { it.content }.toSet())
        } finally { root.deleteRecursively() }
    }

    @Test fun legacyProviderMigrationAndMessageWritesShareTheTransaction() {
        val root = File(InstrumentationRegistry.getInstrumentation().targetContext.cacheDir, "state-migrate-${System.nanoTime()}").apply { mkdirs() }
        try {
            val conversations = ConversationStore(root, true)
            val id = conversations.create().id
            val stateFile = File(root, "state.json")
            val saved = JSONObject(stateFile.readText()).put("unknown_field", "keep")
                .put("railfan_llm_v1", JSONObject().put("provider", "deepseek").put("model", "fixture-model")
                    .put("base_url", "https://api.deepseek.com").put("rememberKey", false).put("keys", JSONObject()).toString())
            stateFile.writeText(saved.toString())
            val settings = MainSettingsRepository(root, true)
            workers(
                { repeat(60) { conversations.addUser(id, "message-$it") } },
                { repeat(40) {
                    assertEquals("deepseek", settings.entries().single().id)
                    assertEquals("fixture-model", settings.requestLlmSpec()?.getString("model"))
                } },
            )
            val current = JSONObject(stateFile.readText())
            val provider = JSONObject(current.getString("railfan_llm_v1"))
            assertEquals("fixture-model", provider.getJSONArray("entries").getJSONObject(0).getString("model"))
            assertEquals("keep", current.getString("unknown_field"))
            assertEquals(60, JSONArray(current.getString("railfan_conversations_v1")).getJSONObject(0).getJSONArray("messages").length())
        } finally { root.deleteRecursively() }
    }
}
