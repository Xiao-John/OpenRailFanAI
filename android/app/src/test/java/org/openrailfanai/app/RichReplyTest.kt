package org.openrailfanai.app

import org.junit.Assert.assertEquals
import org.junit.Test

class RichReplyTest {
    private val first = UnsupportedDisplay(UnsupportedResult("one", "ok", 2))
    private val second = UnsupportedDisplay(UnsupportedResult("two", "ok", 2))

    @Test fun markdownSurroundsCardsAndEmojiSurviveTheWireOffsets() {
        val text = "🚄选车\n\n途经站\n\n总结"
        val blocks = replyBlocks(text, listOf(first, second), listOf(5, 10))
        assertEquals(listOf(
            ReplyBlock.Markdown("🚄选车\n"), ReplyBlock.Card(first),
            ReplyBlock.Markdown("\n途经站\n"), ReplyBlock.Card(second),
            ReplyBlock.Markdown("\n总结"),
        ), blocks)
    }

    @Test fun adjacentAndLegacyCardsRetainTheirOrder() {
        val cards = listOf(first, second)
        val group = cards.map { ReplyBlock.Card(it) }
        assertEquals(group + ReplyBlock.Markdown("解释"), replyBlocks("解释", cards, emptyList()))
        assertEquals(listOf(ReplyBlock.Markdown("前")) + group + ReplyBlock.Markdown("后"),
            replyBlocks("前后", cards, listOf(1, 1)))
        assertEquals(group, replyBlocks("", cards, listOf(0, 0)))
        assertEquals(group + ReplyBlock.Markdown("🚄"), replyBlocks("🚄", cards, listOf(1, 77)))
    }

    @Test fun streamedReplacementKeepsOneCardAndItsPosition() {
        val machine = ChatStateMachine()
        val id = machine.begin("回放")
        machine.onEvent(id, "display_result", displayCard = first, displayCardId = "tc_1:0")
        machine.onEvent(id, "display_result", displayCard = second, displayCardId = "tc_1:0")
        assertEquals(listOf(second), machine.state.results)
        assertEquals(1, machine.state.streamedCards.size)
    }
}
