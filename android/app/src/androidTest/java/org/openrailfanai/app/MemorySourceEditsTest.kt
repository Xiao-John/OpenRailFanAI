package org.openrailfanai.app

import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

class MemorySourceEditsTest {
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
        assertNotEquals(digest, memorySourceIdentity("other-chat", legacy))
    }
}
