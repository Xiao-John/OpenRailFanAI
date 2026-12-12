package org.openrailfanai.app

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.assertTextContains
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.test.performTextReplacement
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test

class ComposeUserMessageEditTest {
    @get:Rule val compose = createComposeRule()

    @Test fun editUsesOpenSnapshotAndKeepsDraftUntilExplicitRetry() {
        val dir = createTempDir(prefix = "compose-edit-")
        try {
            val store = ConversationStore(dir, true)
            val other = ConversationStore(dir, true)
            val id = store.create().id
            val question = PendingQuestion("G1", "original", "original-request")
            store.addUser(id, question.query, question.userMeta())
            var messages by mutableStateOf(store.current()!!.messages)
            val submitted = mutableListOf<Int>()
            compose.setContent {
                MainChatScreen("", true, ChatUiState(), messages, "", {}, {}, null, {}, {}, {}, {},
                    { _, _, _ -> }, {}, {}, applySystemInsets = false, autoScrollToLatest = false,
                    onEditUserMessage = { index, text, snapshot ->
                        submitted.add(snapshot.size)
                        store.commitUserTurn(id, text, question.copy(requestRef = "edited").userMeta(), index, snapshot)
                    })
            }
            compose.onNodeWithTag("user-edit-0-action").performClick()
            compose.onNodeWithTag("edit-user-message-input").performTextReplacement("G2")
            // A race before the next UI refresh must fail at the transaction boundary.
            other.addUser(id, "另一端的新消息")
            compose.onNodeWithTag("edit-user-send").performScrollTo().performClick()
            assertEquals(listOf(1), submitted)
            assertEquals(2, other.current()!!.messages.size)
            compose.onNodeWithTag("edit-user-message-input").assertTextContains("G2")
            compose.runOnIdle { messages = other.current()!!.messages }
            // A refresh must not silently upgrade the edit's optimistic concurrency check.
            compose.onNodeWithTag("edit-user-send").assertDoesNotExist()
            compose.onNodeWithTag("edit-user-message-conflict").assertExists()
            compose.onNodeWithTag("edit-user-reload").performScrollTo().performClick()
            compose.onNodeWithTag("edit-user-message-input").assertTextContains("G2")
            compose.onNodeWithTag("edit-user-send").performScrollTo().performClick()
            compose.onNodeWithTag("edit-user-message-inline").assertDoesNotExist()
            assertEquals(listOf(1, 2), submitted)
            assertEquals("G2", store.current()!!.messages.single().content)
        } finally { dir.deleteRecursively() }
    }

    @Test fun replacingOrRemovingTargetRetainsDraftWithoutBorrowingNewRequest() {
        val original = StoredMessage("user", "原问题", JSONObject().put("request_ref", "old"), "source")
        var messages by mutableStateOf(listOf(original))
        var copied = ""
        compose.setContent {
            MainChatScreen("", true, ChatUiState(), messages, "", {}, {}, null, {}, {}, {}, {},
                { _, _, _ -> }, {}, {}, applySystemInsets = false, autoScrollToLatest = false,
                onEditUserMessage = { _, _, _ -> error("A replaced question must not be submitted") },
                onCopy = { copied = it })
        }
        compose.onNodeWithTag("user-edit-0-action").performClick()
        compose.onNodeWithTag("edit-user-message-input").performTextReplacement("保留修改")
        compose.runOnIdle { messages = listOf(original.copy(meta = JSONObject().put("request_ref", "new"))) }
        compose.onNodeWithTag("edit-user-send").assertDoesNotExist()
        compose.onNodeWithTag("edit-user-reload").assertDoesNotExist()
        compose.onNodeWithTag("edit-user-message-input").assertTextContains("保留修改")
        compose.runOnIdle { messages = emptyList() }
        compose.onNodeWithTag("edit-user-copy").performScrollTo().performClick()
        assertEquals("保留修改", copied)
    }

    @Test fun liveReplyIsHiddenWhenAnotherTurnOccupiesTheTail() {
        val question = PendingQuestion("G1", "source", "current-request")
        val original = StoredMessage("user", question.query, question.userMeta(), question.messageId)
        var latest by mutableStateOf(original)
        compose.setContent {
            MainChatScreen("", true, ChatUiState(phase = ChatPhase.STREAMING, answer = "原请求的回答"),
                listOf(latest), "", {}, {}, null, {}, {}, {}, {}, { _, _, _ -> }, {}, {},
                applySystemInsets = false, showLiveReply = question.matches(latest))
        }
        compose.onNodeWithText("原请求的回答").assertExists()
        compose.runOnIdle { latest = original.copy(meta = question.copy(requestRef = "replacement").userMeta()) }
        compose.onNodeWithText("原请求的回答").assertDoesNotExist()
    }
}
