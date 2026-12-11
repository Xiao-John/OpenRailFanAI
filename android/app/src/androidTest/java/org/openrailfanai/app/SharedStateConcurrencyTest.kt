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
