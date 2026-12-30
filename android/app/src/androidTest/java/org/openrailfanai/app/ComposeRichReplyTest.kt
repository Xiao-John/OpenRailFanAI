package org.openrailfanai.app

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.createComposeRule
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test

class ComposeRichReplyTest {
    @get:Rule val compose = createComposeRule()

    @Test fun restoredPhotoBlockIsBetweenParagraphsAndCopiedInOrder() {
        val before = "🚄先说结论。\n"
        val card = JSONObject("""{"kind":"photo_spots","schema_version":2,"status":"success","card_id":"tc_1:0",
            "clean_spots":[{"spot_id":"p1","city":"北京","name":"通州运河公园","status":"active"}]}""")
            .put("answer_offset_utf16", before.length)
        val meta = JSONObject().put("displayResults", JSONArray().put(card))
        val message = StoredMessage("assistant", before + "\n然后聊聊光线。", meta)
        var copied = ""
        compose.setContent {
            UsabilityCaptureRoot {
                MainChatScreen(status = "完成", connected = true, chatState = ChatUiState(),
                    messages = listOf(message), input = "", onInputChange = {},
                    onOpenHistory = {}, onNewConversation = {}, onSubmit = {}, onStop = {}, onReadingChange = {},
                    onAction = { _, _, _ -> }, onRetry = {}, onSettings = {}, onCopy = { copied = it },
                    applySystemInsets = false, autoScrollToLatest = false)
            }
        }
        fun top(text: String) = compose.onNodeWithText(text, substring = true).fetchSemanticsNode().boundsInRoot.top
        assertTrue(top("先说结论") < top("通州运河公园"))
        assertTrue(top("通州运河公园") < top("然后聊聊光线"))
        compose.onAllNodesWithTag("main-assistant-avatar").assertCountEquals(1)
        compose.onNodeWithTag("result-copy-action").performScrollTo().performClick()
        compose.runOnIdle {
            assertTrue(copied, copied.contains("北京 · 通州运河公园"))
            assertTrue(copied, copied.indexOf("先说结论") in 0 until copied.indexOf("通州运河公园"))
            assertTrue(copied, copied.indexOf("通州运河公园") < copied.indexOf("然后聊聊光线"))
        }
    }
}
