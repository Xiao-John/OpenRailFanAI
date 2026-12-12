package org.openrailfanai.app

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicText
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.runtime.Composable
import androidx.compose.runtime.remember
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.*
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.font.FontStyle
import androidx.compose.ui.text.style.TextDecoration
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import org.commonmark.node.*
import org.commonmark.ext.gfm.tables.*
import org.commonmark.ext.gfm.strikethrough.Strikethrough

@Composable
internal fun MarkdownAnswer(source: String, modifier: Modifier = Modifier, firstTextTag: String? = null) {
    val document = remember(source) { MarkdownDocument.parse(source) }
    SelectionContainer(modifier) {
        Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(12.dp)) {
            document.children().forEachIndexed { index, block ->
                if (index == 0 && block is org.commonmark.node.Paragraph && firstTextTag != null &&
                    FareReceiptParser.parse(inlineText(block).text) == null)
                    BasicText(inlineText(block), Modifier.testTag(firstTextTag), style = bodyStyle())
                else MarkdownBlock(block)
            }
        }
    }
}

@Composable
private fun MarkdownBlock(node: Node, depth: Int = 0) {
    if (depth > 16) { MarkdownText(node); return }
    when (node) {
        is org.commonmark.node.Paragraph -> {
            val fare = FareReceiptParser.parse(inlineText(node).text)
            if (fare != null) FareReceiptCard(fare) else MarkdownText(node)
        }
        is Heading -> {
            val headingStyle = when (node.level) {
                1 -> RailTheme.headlineStyle(RailTheme.inkPrimary).copy(fontWeight = FontWeight.Bold)
                2 -> RailTheme.titleStyle(RailTheme.inkPrimary).copy(fontWeight = FontWeight.Bold)
                else -> RailTheme.bodyStyle(RailTheme.inkPrimary).copy(fontWeight = FontWeight.SemiBold)
            }
            MarkdownText(node, headingStyle, Modifier.padding(top = if (node.level <= 2) 4.dp else 2.dp))
        }
        is FencedCodeBlock -> CodeBlock(node.literal, node.info)
        is IndentedCodeBlock -> CodeBlock(node.literal, null)
        is ThematicBreak -> RailDivider(Modifier.padding(vertical = 4.dp))
        is BlockQuote -> Row(
            Modifier.fillMaxWidth().height(IntrinsicSize.Min).padding(vertical = 2.dp),
        ) {
            Box(
                Modifier.width(3.dp).fillMaxHeight().heightIn(min = 24.dp)
                    .clip(RoundedCornerShape(2.dp))
                    .background(RailTheme.accent.copy(alpha = 0.45f)),
            )
            Column(Modifier.weight(1f).padding(start = 12.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                node.children().forEach { MarkdownBlock(it, depth + 1) }
            }
        }
        is BulletList, is OrderedList -> Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
            node.children().forEachIndexed { index, item ->
                Row(Modifier.fillMaxWidth()) {
                    BasicText(
                        if (node is OrderedList) "${(node.markerStartNumber ?: 1) + index}." else "•",
                        Modifier.widthIn(min = 22.dp).padding(end = 6.dp),
                        style = bodyStyle().copy(
                            color = RailTheme.inkTertiary,
                            fontFeatureSettings = "tnum",
                        ),
                    )
                    Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                        item.children().forEach { MarkdownBlock(it, depth + 1) }
                    }
                }
            }
        }
        is TableBlock -> {
            val labels = node.children().firstOrNull()?.children()?.firstOrNull()
                ?.children()?.map { inlineText(it).text.trim() }.orEmpty()
            if (labels == listOf("席别", "票价")) FareCardFrame { MarkdownTable(node) }
            else MarkdownTable(node)
        }
        is HtmlBlock -> BasicText(node.literal, style = bodyStyle())
        else -> if (node.firstChild != null) node.children().forEach { MarkdownBlock(it, depth + 1) }
    }
}

private fun bodyStyle() = RailTheme.bodyStyle(RailTheme.inkPrimary)

@Composable
private fun MarkdownText(node: Node, style: TextStyle = bodyStyle(), modifier: Modifier = Modifier) {
    BasicText(inlineText(node), modifier = modifier, style = style)
}

@Composable
private fun CodeBlock(literal: String, info: String? = null) {
    val shape = RoundedCornerShape(12.dp)
    val lang = info?.trim()?.substringBefore(' ')?.takeIf(String::isNotBlank)
    Column(
        Modifier.fillMaxWidth()
            .clip(shape)
            .background(RailTheme.surfaceVariant)
            .padding(horizontal = 14.dp, vertical = 10.dp),
        verticalArrangement = Arrangement.spacedBy(6.dp),
    ) {
        if (lang != null) {
            BasicText(
                lang.lowercase(),
                style = TextStyle(
                    color = RailTheme.inkTertiary,
                    fontFamily = FontFamily.Monospace,
                    fontSize = 11.sp,
                    fontWeight = FontWeight.Medium,
                ),
            )
        }
        BasicText(
            literal.removeSuffix("\n"),
            Modifier.horizontalScroll(rememberScrollState()),
            style = TextStyle(
                color = RailTheme.inkPrimary,
                fontFamily = FontFamily.Monospace,
                fontSize = 13.5.sp,
                lineHeight = 20.sp,
            ),
        )
    }
}

@Composable
private fun MarkdownTable(node: TableBlock) {
    val rows = node.children().flatMap { it.children() }
    val count = rows.maxOfOrNull { it.children().size } ?: return
    if (count == 0) return
    val tableShape = RoundedCornerShape(12.dp)
    BoxWithConstraints(Modifier.fillMaxWidth().testTag("markdown-table")) {
        // Small fare tables fit the message width; wide tables scroll rather than squeeze text.
        val cellWidth = maxOf(maxWidth / count, 108.dp)
        Column(
            Modifier.horizontalScroll(rememberScrollState())
                .width(cellWidth * count)
                .clip(tableShape)
                .background(RailTheme.surface)
                .border(0.75.dp, RailTheme.outlineSubtle, tableShape),
        ) {
            rows.forEachIndexed { rowIndex, row ->
                val header = row.parent is TableHead
                if (rowIndex > 0) RailDivider()
                Row(
                    Modifier.fillMaxWidth()
                        .height(IntrinsicSize.Min)
                        .background(if (header) RailTheme.surfaceVariant else RailTheme.surface),
                ) {
                    row.children().forEach { cell ->
                        Box(
                            Modifier.width(cellWidth)
                                .fillMaxHeight()
                                .heightIn(min = 42.dp)
                                .padding(horizontal = 12.dp, vertical = 10.dp),
                        ) {
                            val align = when ((cell as? TableCell)?.alignment) {
                                TableCell.Alignment.RIGHT -> TextAlign.End
                                TableCell.Alignment.CENTER -> TextAlign.Center
                                else -> TextAlign.Start
                            }
                            BasicText(
                                inlineText(cell),
                                Modifier.fillMaxWidth(),
                                style = if (header) {
                                    RailTheme.labelStyle(RailTheme.inkSecondary).copy(
                                        fontWeight = FontWeight.SemiBold,
                                        textAlign = align,
                                        fontFeatureSettings = "tnum",
                                    )
                                } else {
                                    RailTheme.cardBodyStyle(RailTheme.inkPrimary).copy(
                                        textAlign = align,
                                        fontFeatureSettings = "tnum",
                                    )
                                },
                            )
                        }
                    }
                }
            }
        }
    }
}

private fun inlineText(node: Node): AnnotatedString = buildAnnotatedString {
    fun visit(n: Node) {
        fun children() { n.children().forEach { visit(it) } }
        when (n) {
            is Text -> append(n.literal)
            is SoftLineBreak, is HardLineBreak -> append("\n")
            is StrongEmphasis -> withStyle(SpanStyle(fontWeight = FontWeight.Bold)) { children() }
            is Emphasis -> withStyle(SpanStyle(fontStyle = FontStyle.Italic)) { children() }
            is Strikethrough -> withStyle(SpanStyle(textDecoration = TextDecoration.LineThrough)) { children() }
            is Code -> withStyle(
                SpanStyle(
                    fontFamily = FontFamily.Monospace,
                    fontSize = 14.sp,
                    color = RailTheme.inkPrimary,
                    background = RailTheme.surfaceVariant,
                ),
            ) { append(" ${n.literal} ") }
            is Link -> {
                val safe = MarkdownDocument.safeLink(n.destination)
                if (safe != null) withLink(
                    LinkAnnotation.Url(
                        safe,
                        TextLinkStyles(
                            style = SpanStyle(color = RailTheme.accent, textDecoration = TextDecoration.Underline),
                        ),
                    ),
                ) { children() }
                else children()
            }
            is Image -> {
                append("图片：")
                val safe = MarkdownDocument.safeLink(n.destination)
                if (safe != null) withLink(LinkAnnotation.Url(safe)) { children() } else children()
            }
            is HtmlInline -> append(n.literal)
            else -> children()
        }
    }
    visit(node)
}
