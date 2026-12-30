package org.openrailfanai.app

import org.json.JSONArray

/** One ordered reply for both live and saved messages. String indices are UTF-16. */
internal sealed interface ReplyBlock {
    data class Markdown(val text: String) : ReplyBlock
    data class Card(val result: DisplayResult) : ReplyBlock
    data class Fares(val results: List<TicketFareDisplay>) : ReplyBlock
}

internal fun cardOffsets(cards: JSONArray?): List<Int> = buildList {
    if (cards != null) for (i in 0 until cards.length()) {
        cards.optJSONObject(i)?.let { add(it.optInt("answer_offset_utf16", -1)) }
    }
}

internal fun replyBlocks(
    answer: String, results: List<DisplayResult>, offsets: List<Int>,
): List<ReplyBlock> = buildList {
    var cursor = 0
    fun markdown(end: Int) {
        val text = answer.substring(cursor, end)
        if (text.isNotBlank()) add(ReplyBlock.Markdown(text))
        cursor = end
    }
    var i = 0
    while (i < results.size) {
        val offset = offsets.getOrNull(i) ?: -1
        if (offset in cursor..answer.length && answer.getOrNull(offset)?.isLowSurrogate() != true) {
            markdown(offset)
        }
        val result = results[i]
        // Only combine adjacent fares at the same point in the conversation.
        if (result is TicketFareDisplay) {
            var end = i + 1
            while (end < results.size && results[end] is TicketFareDisplay &&
                (offsets.getOrNull(end) ?: -1) == offset) end++
            if (end > i + 1) {
                add(ReplyBlock.Fares(results.subList(i, end).filterIsInstance<TicketFareDisplay>()))
                i = end
                continue
            }
        }
        add(ReplyBlock.Card(result))
        i++
    }
    markdown(answer.length)
}

internal fun replyText(blocks: List<ReplyBlock>): String = blocks.joinToString("\n\n") {
    when (it) {
        is ReplyBlock.Markdown -> it.text.trim()
        is ReplyBlock.Card -> replyClipboardText(it.result)
        is ReplyBlock.Fares -> it.results.joinToString("\n\n", transform = ::replyClipboardText)
    }
}
