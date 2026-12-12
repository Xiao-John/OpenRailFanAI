package org.openrailfanai.app

import android.content.Context
import android.content.ContextWrapper
import androidx.test.platform.app.InstrumentationRegistry
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

class ConversationStoreTest {
    @Test fun replyConsumesOnlyTheDraftAttachmentUsedByTheMatchingQuestion() {
        val dir = createTempDir(prefix = "reply-attachment-")
        try {
            val store = ConversationStore(dir, true)
            val other = ConversationStore(dir, true)
            val id = store.create().id
            val first = PendingQuestion("第一份附件", "first", "first-request")
            val second = PendingQuestion("第二份附件", "second", "second-request")
            store.addUser(id, first.query, first.userMeta())
            other.saveDraftAttachment(id, JSONObject().put("id", "new-file"))
            assertEquals(ReplyPlacement.LATEST, store.commitReply(id, first, "结果", JSONObject(), "old-file"))
            assertEquals("new-file", store.draftAttachments()[id]?.optString("id"))
            store.addUser(id, second.query, second.userMeta())
            val revision = store.fileRevision.value
            assertEquals(ReplyPlacement.LATEST, store.commitReply(id, second, "结果", JSONObject(), "new-file"))
            assertEquals(revision + 1, store.fileRevision.value)
            assertTrue(other.draftAttachments().isEmpty())
        } finally { dir.deleteRecursively() }
    }

    @Test fun delayedAnswersStayWithTheirQuestionEvenWhenAnotherClientRepliesFirst() {
        val dir = createTempDir(prefix = "pending-answers-")
        try {
            val store = ConversationStore(dir, true)
            val other = ConversationStore(File(dir, "."), true)
            val id = store.create().id
            fun usage(tokens: Long) = JSONObject().put("usage", JSONObject().put("total_tokens", tokens))
            val first = PendingQuestion("G1", "first-source", "first-request")
            val second = PendingQuestion("G1", "second-source", "second-request")
            val action = PendingQuestion("记住：我在上海")
            store.addUser(id, first.query, first.userMeta())
            other.addUser(id, action.query, action.userMeta())
            other.addUser(id, second.query, second.userMeta())
            other.rename(id, "我的行程")
            other.saveDraft(id, "未发送的文字")
            assertEquals(ReplyPlacement.LATEST, other.commitReply(id, second, "第二次回答", usage(7)))
            assertEquals(ReplyPlacement.EARLIER, store.commitReply(id, first, "第一次回答", usage(9)))
            assertEquals(ReplyPlacement.EARLIER, store.commitReply(id, action, "已记住", JSONObject()))
            val revision = store.fileRevision.value
            assertEquals(ReplyPlacement.STALE, other.commitReply(id, first, "重复回答", usage(99)))
            assertEquals(ReplyPlacement.STALE, other.commitReply(id, action, "重复操作", JSONObject()))
            assertEquals(revision, store.fileRevision.value)
            val saved = store.current()!!
            assertEquals(listOf("G1", "第一次回答", action.query, "已记住", "G1", "第二次回答"),
                saved.messages.map { it.content })
            assertEquals("first-request", saved.messages[1].meta?.optString("request_ref"))
            assertEquals("second-request", saved.messages[5].meta?.optString("request_ref"))
            assertEquals(16L, saved.totalTokens)
            assertEquals("我的行程", saved.title)
            assertEquals("未发送的文字", store.draft(id))
        } finally { dir.deleteRecursively() }
    }

    @Test fun replacedQuestionRejectsOldSuccessFailureAndStopEvenWhenIdentityOrTextIsReused() {
        val dir = createTempDir(prefix = "obsolete-answers-")
        try {
            val store = ConversationStore(dir, true)
            val other = ConversationStore(File(dir, "."), true)
            val id = store.create().id
            val old = PendingQuestion("G1", "source", "request-old")
            store.addUser(id, old.query, old.userMeta())
            val regenerated = old.copy(requestRef = "request-new")
            assertTrue(other.commitUserTurn(id, regenerated.query, regenerated.userMeta(), 0, other.current()!!.messages))
            val revision = store.fileRevision.value
            for (stale in listOf(old, regenerated.copy(query = "G2"), regenerated.copy(messageId = "other-source"))) {
                assertEquals(ReplyPlacement.STALE, store.commitReply(id, stale, "旧回复", JSONObject()))
                assertEquals(ReplyPlacement.STALE, store.commitReply(id, stale, "", JSONObject().put("error", "旧失败")))
                assertEquals(ReplyPlacement.STALE, store.commitReply(id, stale, "已停止", JSONObject().put("stopped", true)))
            }
            assertEquals(revision, store.fileRevision.value)
            assertEquals(listOf("G1"), store.current()!!.messages.map { it.content })
            assertEquals(ReplyPlacement.LATEST, store.commitReply(id, regenerated, "新回复", JSONObject()))
            assertEquals("新回复", store.current()!!.messages.last().content)
            val pending = PendingQuestion("G3", "another-source", "another-request")
            store.addUser(id, pending.query, pending.userMeta())
            other.addAssistant(id, "另一端已回答", JSONObject())
            assertEquals(ReplyPlacement.STALE, store.commitReply(id, pending, "重复回答", JSONObject()))
            other.delete(id)
            assertEquals(ReplyPlacement.STALE, store.commitReply(id, pending, "已删除", JSONObject()))
            assertTrue(store.find(id) == null)
        } finally { dir.deleteRecursively() }
    }

    @Test fun tokenTotalsRemainIsolatedAndSurviveMessageTrimming() {
        val dir = createTempDir(prefix = "usage-")
        try {
            val store = ConversationStore(dir, isolated = true)
            val first = store.create().id
            fun usage(tokens: Long) = JSONObject().put("usage", JSONObject().put("total_tokens", tokens))
            store.addAssistant(first, "回复", usage(100))
            val second = store.create().id
            assertEquals(0L, store.current()?.totalTokens)
            store.addAssistant(second, "另一回复", usage(7))
            repeat(125) { store.addAssistant(first, "回复$it", usage(1)) }
            assertTrue(!File(dir, "state.json").readText().contains(MEMORY_RETRACTION_PREFIX))
            store.select(first)
            assertEquals(225L, store.current()?.totalTokens)
            assertEquals(120, store.current()?.messages?.size)
            val restored = ConversationStore(dir, isolated = true)
            assertEquals(225L, restored.current()?.totalTokens)
            restored.select(second)
            assertEquals(7L, restored.current()?.totalTokens)
            assertEquals(null, replyTokenUsage(JSONObject()))
        } finally { dir.deleteRecursively() }
    }

    @Test fun oldSessionFormatSurvivesAndManagementKeepsUnknownFields() {
        val dir = createTempDir(prefix = "sessions-")
        try {
            val original = """{"other":"keep","railfan_current_conv_v1":"legacy","railfan_conversations_v1":"[{\"id\":\"legacy\",\"title\":\"旧会话\",\"titleAuto\":false,\"createdAt\":10,\"updatedAt\":11,\"extra\":\"preserve\",\"messages\":[{\"role\":\"assistant\",\"content\":\"历史回答\",\"meta\":{\"displayResults\":[{\"kind\":\"train_schedule\",\"train_code\":\"G8932\"}]}}]}]"}"""
            File(dir, "state.json").writeText(original)
            val store = ConversationStore(dir, isolated = true)
            assertEquals("旧会话", store.current()?.title)
            store.addUser("legacy", "查询 G8932 经停站")
            store.addAssistant("legacy", "结果", JSONObject().put("intent", "列车时刻查询"))
            store.rename("legacy", "保留的名称")
            val saved = JSONObject(File(dir, "state.json").readText())
            val updated = JSONArrayHelper.first(saved.getString("railfan_conversations_v1"))
            assertEquals("keep", saved.getString("other"))
            assertEquals("preserve", updated.getString("extra"))
            assertEquals("G8932", updated.getJSONArray("messages").getJSONObject(0).getJSONObject("meta").getJSONArray("displayResults").getJSONObject(0).getString("train_code"))
            assertEquals("保留的名称", updated.getString("title"))
            assertTrue(File(dir, "state.json.pre-compose-sessions.bak").isFile)
        } finally { dir.deleteRecursively() }
    }

    @Test fun draftsSurviveSwitchingAndStoreRecreation() {
        val dir = createTempDir(prefix = "drafts-")
        try {
            val store = ConversationStore(dir, isolated = true)
            val first = store.create().id
            store.saveDraft(first, "明天 G1 南京南到上海虹桥")
            val second = store.create().id
            store.saveDraft(second, "另一个未发送问题")
            store.select(first)
            assertEquals("明天 G1 南京南到上海虹桥", store.draft(first))
            assertEquals("另一个未发送问题", ConversationStore(dir, true).draft(second))
            store.saveDraft(first, "")
            assertEquals("", store.draft(first))
            assertEquals("另一个未发送问题", store.draft(second))
        } finally { dir.deleteRecursively() }
    }

    @Test fun newConversationReusesOnlyPendingSessionAndPreservesDraft() {
        val dir = createTempDir(prefix = "pending-")
        try {
            val store = ConversationStore(dir, true)
            val first = store.pendingOrCreate()
            store.saveDraft(first.id, "未发送草稿")
            repeat(5) { assertEquals(first.id, store.pendingOrCreate().id) }
            assertEquals(1, store.all().size)
            assertEquals("未发送草稿", store.draft(first.id))
            store.addUser(first.id, "第一个问题")
            val pending = store.pendingOrCreate()
            store.select(first.id)
            assertEquals(pending.id, store.pendingOrCreate().id)
            assertEquals(2, store.all().size)
        } finally { dir.deleteRecursively() }
    }

    @Test fun errorCategoriesRequireSpecificEvidence() {
        assertEquals("configuration", mainErrorCategory("未配置 API Key"))
        assertEquals("configuration", mainErrorCategory("拒绝该 base_url：非公网地址"))
        assertEquals("network", mainErrorCategory("连接失败，请检查网络、密钥及接口地址"))
        assertEquals("auth", mainErrorCategory("鉴权失败(HTTP 401)：API Key 无效"))
        assertEquals("service", mainErrorCategory("请检查 API Key 与模型配置"))
    }

    @Test fun titleSearchGroupingAndDeleteFlowAreDeterministic() {
        val dir = createTempDir(prefix = "sessions-")
        try {
            val store = ConversationStore(dir, isolated = true)
            val created = store.create()
            store.addUser(created.id, "查询 CR400BF-5033 今日交路")
            assertTrue(store.search("5033").isNotEmpty())
            assertTrue(store.current()?.title?.endsWith("…") == true)
            val other = store.create()
            store.select(created.id)
            assertEquals(created.id, store.currentId())
            store.delete(created.id)
            assertTrue(store.all().any { it.id == other.id })
            assertTrue(store.currentId().isNotBlank())
        } finally { dir.deleteRecursively() }
    }

    @Test fun firstQuestionTitleSurvivesFollowupsAndRespectsManualAndGeneratedTitles() {
        val dir = createTempDir(prefix = "session-titles-")
        try {
            val store = ConversationStore(dir, true)
            val id = store.create().id
            val prefix = "12345678901234567🚄"
            store.addUser(id, prefix + "下一站")
            store.addUser(id, "另一个问题")
            assertEquals(prefix + "…", store.history().single().title)
            assertTrue(store.needsGeneratedTitle(id))
            store.applyGeneratedTitle(id, "京沪高铁")
            store.addUser(id, "再查一下今晚的余票")
            assertEquals("京沪高铁", store.current()?.title)
            store.rename(id, "上海行程")
            store.applyGeneratedTitle(id, "迟到的标题")
            assertEquals("上海行程", store.history().single().title)
            assertEquals("上海行程", store.search("余票").single().title)
        } finally { dir.deleteRecursively() }
    }

    @Test fun staleEditPreservesInterleavedMessagesAndValidEditCommitsOnce() {
        val dir = createTempDir(prefix = "session-edit-")
        try {
            val store = ConversationStore(dir, true)
            val other = ConversationStore(File(dir, "."), true)
            val id = store.create().id
            val source = JSONObject().put("message_id", "original-id")
            store.addUser(id, "北京", source)
            store.addAssistant(id, "北京站", JSONObject().put("usage", JSONObject().put("total_tokens", 4)))
            store.addUser(id, "上海")
            store.addAssistant(id, "上海站", JSONObject().put("usage", JSONObject().put("total_tokens", 6)))
            store.saveDraft(id, "保留的草稿")
            val before = store.current()!!.messages
            other.addUser(id, "并发追加")
            val revision = store.fileRevision.value
            assertTrue(!store.commitUserTurn(id, "成都", null, truncateAt = 2, expected = before))
            assertEquals(revision, store.fileRevision.value)
            assertEquals("并发追加", store.current()!!.messages.last().content)
            assertEquals(10L, store.current()!!.totalTokens)
            val expected = store.current()!!.messages
            other.rename(id, "另一端改名")
            val renamed = store.fileRevision.value
            assertTrue(store.commitUserTurn(id, "成都", source, truncateAt = 0, expected = expected))
            assertEquals(renamed + 1, store.fileRevision.value)
            val edited = store.current()!!
            assertEquals("另一端改名", edited.title)
            assertEquals("成都", edited.messages.single().content)
            assertEquals("original-id", edited.messages.single().id)
            assertEquals(0L, edited.totalTokens)
            assertEquals("保留的草稿", store.draft(id))
            other.commitUserTurn(id, "重庆", source, truncateAt = 0, expected = edited.messages)
            assertTrue(!store.commitUserTurn(id, "过期回复", source, truncateAt = 0, expected = edited.messages))
            assertEquals("重庆", store.current()!!.messages.single().content)
            assertTrue(store.commitUserTurn(id, "另一个问题", null, clearDraft = true))
            assertEquals("", store.draft(id))
            val beforeDelete = store.fileRevision.value
            other.delete(id)
            assertEquals(beforeDelete + 1, store.fileRevision.value)
            assertTrue(store.current()!!.id != id)
            assertTrue(!store.commitUserTurn(id, "迟到请求", null))
        } finally { dir.deleteRecursively() }
    }

    @Test fun legacyWebSessionCanSaveReplayAndCollectAttachmentsWithoutChangingItsId() {
        val dir = createTempDir(prefix = "web-session-")
        try {
            val context = object : ContextWrapper(InstrumentationRegistry.getInstrumentation().targetContext) {
                override fun getApplicationContext(): Context = this
                override fun getFilesDir(): File = dir
            }
            val id = "mj47dfr48qug0r"
            val row = JSONObject().put("id", id).put("title", "旧会话").put("messages", JSONArray())
            File(dir, "state.json").writeText(JSONObject().put(ConversationStore.CURRENT_KEY, id)
                .put(ConversationStore.CONVERSATIONS_KEY, JSONArray().put(row).toString()).toString())
            val conversations = ConversationStore(context)
            val files = AttachmentStore(context)
            val ref = files.saveAttachment(id, "notes.txt", "text/plain", "G1".toByteArray())
            val snapshot = JSONObject().put("version", 1).put("message", "时刻表").put("history", JSONArray())
                .put("thinking_enabled", false).put("input_types", JSONArray().put("text"))
                .put("attachments", JSONArray().put(ref))
            val request = files.saveRequest(id, snapshot)
            val orphan = files.saveRequest(id, snapshot)
            files.discardUncommittedRequest(id, orphan)
            assertTrue(runCatching { files.request(id, orphan) }.isFailure)
            conversations.addUser(id, "时刻表", JSONObject().put("message_id", "memory-source").put("request_ref", request))
            val session = conversations.current()!!
            assertEquals(id, session.id)
            assertEquals("memory-source", memorySourceIdentity(id, session.messages.single()))
            val directory = File(dir, "attachments-v1/web-$id")
            assertTrue(directory.isDirectory)
            directory.walkTopDown().filter { it.isFile }.forEach { assertTrue(it.setLastModified(1_000L)) }
            files.cleanup(id, session.requestReferences(), emptyList())
            assertEquals("时刻表", files.request(id, request).getString("message"))
            assertEquals("notes.txt", files.load(id, ref).getString("name"))
            assertTrue(runCatching { files.request(id, "invalid-request") }.isFailure)
            assertTrue(runCatching { files.saveRequest("../$id", snapshot) }.isFailure)
            assertTrue(runCatching { files.saveRequest("web-$id", snapshot) }.isFailure)
            files.cleanup(id, emptySet(), emptyList())
            assertTrue(runCatching { files.request(id, request) }.isFailure)
            assertTrue(runCatching { files.load(id, ref) }.isFailure)
            files.deleteConversation(id)
            assertTrue(!directory.exists())
        } finally { dir.deleteRecursively() }
    }
}

private object JSONArrayHelper {
    fun first(text: String): JSONObject = JSONObject().put("v", org.json.JSONArray(text)).getJSONArray("v").getJSONObject(0)
}
