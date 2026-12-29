package org.openrailfanai.app

import java.net.InetAddress
import java.net.ServerSocket
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import kotlin.concurrent.thread
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.cancelAndJoin
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withContext
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** Exercise the actual settings HTTP client. No external provider or stored credentials. */
class ProviderModelDiscoveryTest {
    private val config = ProviderConfig("fixture", "Fixture", "https://first.invalid/v1", "user-entered",
        key = "fixture-only", custom = true)

    @Test fun stableInputsListModelsOnlyAndKeepExistingChoice() = runBlocking {
        ModelServer().use { server ->
            val discovery = ProviderModelDiscovery(emptyList())
            val typing = launch {
                discovery.discover(server.client, config.copy(key = "unfinished"), manual = false)
            }
            delay(80)
            typing.cancelAndJoin()
            val found = discovery.discover(server.client, config, manual = false)
            assertEquals(listOf("chat-a", "chat-b"), found.chat)
            assertEquals(listOf("chat-a", "chat-b", "embedding"), found.all)
            assertEquals("user-entered", config.model)
            assertEquals(1, server.paths.size)
            val refresh = discovery.discover(server.client, config, manual = true)
            assertEquals(found.all, refresh.all)
            assertEquals(listOf(MODELS, MODELS), server.paths.toList())
            assertTrue(server.bodies.all { it.optString("base_url") == config.baseUrl && it.optString("api_key") == config.key })
        }
    }

    @Test fun incompleteCredentialsAndDifferentHostNeverTriggerBackgroundRequests() = runBlocking {
        ModelServer().use { server ->
            val discovery = ProviderModelDiscovery(listOf(config))
            val other = config.withBaseUrl("https://other.invalid/v1")
            for (target in listOf(config.copy(key = ""), config.withBaseUrl(""), other,
                config.withBaseUrl("https://first.invalid/v1?token=private"))) {
                assertTrue(discovery.discover(server.client, target, manual = false).all.isEmpty())
            }
            assertTrue(server.paths.isEmpty())
            val edited = other.copy(key = "second-fixture")
            discovery.keyChanged(edited)
            assertTrue(discovery.discover(server.client, edited, manual = false).chat.isNotEmpty())
            assertEquals(MODELS, server.paths.single())
        }
    }

    @Test fun cancelledSlowResponseCannotReplaceCurrentModels() = runBlocking {
        ModelServer().use { server ->
            val discovery = ProviderModelDiscovery(emptyList())
            var shown: List<String> = emptyList()
            val slow = launch {
                shown = discovery.discover(server.client, config.copy(api = "responses"), manual = true).chat
            }
            assertTrue(withContext(Dispatchers.IO) { server.started.await(5, TimeUnit.SECONDS) })
            slow.cancel()
            shown = discovery.discover(server.client, config.copy(id = "new"), manual = true).chat
            server.release.countDown()
            slow.join()
            assertEquals(listOf("chat-a", "chat-b"), shown)
            assertEquals(listOf(MODELS, MODELS), server.paths.toList())
        }
    }

    @Test fun emptyResponsesAndFailuresRemainDistinctAndHideSecrets() = runBlocking {
        ModelServer().use { server ->
            val discovery = ProviderModelDiscovery(emptyList())
            server.payload = """{"ok":true,"models":[]}"""
            val empty = discovery.discover(server.client, config, manual = true)
            assertTrue(empty.manualInput && empty.message.contains("未返回模型"))
            server.payload = """{"ok":false,"error":"HTTP 401 fixture-only"}"""
            val denied = discovery.discover(server.client, config, manual = true)
            assertTrue(denied.manualInput && denied.message.contains("认证失败"))
            assertFalse(denied.message.contains(config.key))
            server.payload = """{"ok":true,"models":["embedding"],"chat_models":[]}"""
            val nonChat = discovery.discover(server.client, config, manual = true)
            assertTrue(nonChat.chat.isEmpty() && nonChat.manualInput)
            assertEquals(listOf("embedding"), nonChat.all)
            server.payload = "invalid response fixture-only"
            val failed = discovery.discover(server.client, config, manual = true)
            assertTrue(failed.manualInput)
            assertFalse(failed.message.contains(config.key))
        }
    }
}

private const val MODELS = "POST /api/providers/models HTTP/1.1"

internal class ModelServer : AutoCloseable {
    private val server = ServerSocket(0, 10, InetAddress.getByName("127.0.0.1"))
    val client = SettingsClient("http://127.0.0.1:${server.localPort}")
    val paths = CopyOnWriteArrayList<String>()
    val bodies = CopyOnWriteArrayList<JSONObject>()
    val started = CountDownLatch(1)
    val release = CountDownLatch(1)
    @Volatile var payload = """{"ok":true,"chat_models":["chat-a","chat-a","chat-b",null," ","fixture-only"],"models":["embedding","chat-b"]}"""
    private val worker = thread(isDaemon = true) {
        while (!server.isClosed) {
            val peer = runCatching { server.accept() }.getOrNull() ?: break
            thread(isDaemon = true) {
                peer.use {
                    it.soTimeout = 5_000
                    val input = it.getInputStream().bufferedReader(Charsets.ISO_8859_1)
                    val path = input.readLine()
                    paths.add(path)
                    var length = 0
                    while (true) {
                        val line = input.readLine().orEmpty()
                        if (line.isEmpty()) break
                        if (line.startsWith("Content-Length:", ignoreCase = true)) length = line.substringAfter(':').trim().toInt()
                    }
                    val bytes = ByteArray(length) { input.read().toByte() }
                    val request = if (bytes.isEmpty()) JSONObject() else JSONObject(String(bytes, Charsets.UTF_8))
                    bodies.add(request)
                    val response = if (path.startsWith("GET /api/providers ")) {
                        """{"providers":[]}"""
                    } else if (request.optString("api") == "responses") {
                        started.countDown()
                        release.await(5, TimeUnit.SECONDS)
                        """{"ok":true,"models":["stale"]}"""
                    } else payload
                    val data = response.toByteArray()
                    val head = "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: ${data.size}\r\nConnection: close\r\n\r\n"
                    it.getOutputStream().apply { write(head.toByteArray()); write(data); flush() }
                }
            }
        }
    }
    override fun close() {
        release.countDown()
        server.close()
        worker.join(1_000)
    }
}
