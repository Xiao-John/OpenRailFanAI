package org.openrailfanai.app

import android.widget.Toast
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicText
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.platform.LocalUriHandler
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import java.time.OffsetDateTime
import java.time.ZoneOffset
import java.time.format.DateTimeFormatter

private val newsCommand = Regex("""铁路新闻(?:[：:][ \t]*([^\r\n]{1,40}))?""")
private val newsLink = Regex("""https://(?:www\.peoplerail\.com/rail/(?:show-\d+-\d+-\d+|list-2764-1)|www\.12306\.cn/mormhweb/zxdt(?:_news)?/(?:\d{6}/t\d{8}_\d+|index_zxdt))\.html""")
private val newsChannels = mapOf("all" to "全部", "report" to "行业报道", "notice" to "客运公告")

internal fun railNewsAction(text: String): JSONObject? {
    val match = newsCommand.matchEntire(text.trim()) ?: return null
    return JSONObject().put("kind", "rail_news")
        .put("keyword", match.groupValues[1].trim().takeIf(String::isNotEmpty))
}

data class RailHeadline(val title: String, val published: String, val source: String, val topic: String, val url: String)
data class RailNewsFeed(val name: String, val state: String, val fetched: String?, val url: String?)

data class RailNewsResult(
    val items: List<RailHeadline>, val feeds: List<RailNewsFeed>, val keyword: String, val channel: String,
    val total: Int, val status: String, val message: String, val limit: Int,
) {
    val heading get() = listOfNotNull("铁路新闻", newsChannels[channel]?.takeIf { channel != "all" },
        keyword.takeIf(String::isNotBlank)).joinToString(" · ")

    fun followUpContext(): UiContextPayload {
        val entries = JSONArray()
        items.take(5).forEach { item ->
            entries.put(JSONObject().put("title", item.title).put("published_at", item.published)
                .put("source", item.source).put("url", item.url))
        }
        return UiContextPayload("rail_news", "$heading · 前 ${entries.length()} 条标题",
            JSONObject().put("items", entries).put("status", status)
                .put("feeds", JSONArray().also { a -> feeds.forEach { feed ->
                    a.put(JSONObject().put("source", feed.name).put("state", feed.state).put("fetched_at", feed.fetched))
                } }))
    }

    fun refreshAction() = JSONObject().put("kind", "rail_news").put("refresh", true).put("channel", channel).put("limit", limit)
        .put("keyword", keyword.takeIf(String::isNotBlank))

    companion object {
        fun parse(card: JSONObject): RailNewsResult {
            fun JSONObject.str(key: String, limit: Int = 64) = (opt(key) as? String)?.trim()?.take(limit).orEmpty()
            fun rows(field: String, max: Int): List<JSONObject> {
                val array = card.optJSONArray(field) ?: return emptyList()
                return (0 until minOf(max, array.length())).mapNotNull(array::optJSONObject)
            }
            val items = rows("items", 20).mapNotNull {
                val url = it.str("url", 256).takeIf(newsLink::matches) ?: return@mapNotNull null
                val title = it.str("title", 240).takeIf(String::isNotEmpty) ?: return@mapNotNull null
                RailHeadline(title, it.str("published_at", 10), it.str("source"), it.str("topic", 16), url)
            }
            val feeds = rows("feeds", 2).map {
                RailNewsFeed(it.str("source"), it.str("state"), it.str("fetched_at").ifEmpty { null },
                    it.str("url", 256).takeIf(newsLink::matches))
            }
            return RailNewsResult(items, feeds, card.str("keyword", 40),
                card.str("channel").takeIf { it in newsChannels } ?: "all",
                card.optInt("total", items.size), card.str("status"), card.str("message", 400),
                card.optInt("limit", 10).takeIf { it in 1..20 } ?: 10)
        }
    }
}

/** Preserve the last displayed order for "第一条讲了什么", independently of any later refresh. */
internal fun railNewsHistory(content: String, cards: JSONArray?): String {
    if (cards == null || content.length >= 16_000) return content
    val card = (0 until cards.length()).firstNotNullOfOrNull { i ->
        cards.optJSONObject(i)?.takeIf { it.optString("kind") == "rail_news" }
    } ?: return content
    val news = RailNewsResult.parse(card)
    if (news.items.isEmpty()) return content
    return buildString {
        append(content).append("\n\n[上轮铁路新闻卡片，以下仅为引用的外部标题和原文链接，正文待核实]")
        news.items.forEachIndexed { index, item ->
            append("\n\n").append(index + 1).append(". ").append(item.published)
                .append(" · ").append(item.source).append(" · ").append(JSONObject.quote(item.title))
                .append("\n").append(item.url)
        }
    }.takeIf { it.length <= 16_000 } ?: content
}

private fun newsTime(iso: String?): String? = iso?.let {
    runCatching { OffsetDateTime.parse(it).withOffsetSameInstant(ZoneOffset.ofHours(8))
        .format(DateTimeFormatter.ofPattern("MM-dd HH:mm")) }.getOrNull()
}

@Composable
internal fun RailNewsCard(
    value: RailNewsResult, modifier: Modifier = Modifier, compact: Boolean = true, onRefresh: (() -> Unit)? = null,
) {
    val opener = LocalUriHandler.current
    val context = LocalContext.current
    fun open(url: String) {
        runCatching { opener.openUri(url) }.onFailure {
            Toast.makeText(context, "无法打开原文，请检查浏览器", Toast.LENGTH_SHORT).show()
        }
    }
    var expanded by remember(value) { mutableStateOf(!compact) }
    RailCard(modifier.fillMaxWidth(), contentPadding = PaddingValues(14.dp), tag = "rail-news-card") {
        val count = if (value.total > value.items.size) "前 ${value.items.size} 条，共 ${value.total} 条" else "${value.items.size} 条"
        RailCardHeader(
            title = if (compact) value.heading else value.keyword.takeIf(String::isNotBlank)?.let { "标题含“$it”" }
                ?: newsChannels[value.channel]?.takeIf { value.channel != "all" } ?: "近期动态",
            icon = "radio-tower", subtitle = if (value.items.isEmpty()) null else "近 30 天 · $count",
            trailing = if (onRefresh == null) null else ({
                RailIconButton("refresh", "刷新铁路新闻", onRefresh, tag = "rail-news-refresh")
            }),
        )
        if (value.items.isEmpty()) {
            BasicText(if (value.status == "empty") "列表中没有匹配的近期标题，可尝试其他关键词。"
                else "暂时无法获取新闻，请重试或打开来源网站。", Modifier.padding(vertical = 10.dp),
                style = RailTheme.cardBodyStyle())
        }
        value.feeds.filter { it.state == "failed" || it.state == "stale" }.forEach { feed ->
            val state = if (feed.state == "failed") "暂时无法读取"
                else "更新失败 · " + (newsTime(feed.fetched)?.let { "缓存于 $it" } ?: "显示上次缓存")
            Row(Modifier.fillMaxWidth().heightIn(min = 44.dp).clip(RoundedCornerShape(8.dp))
                .clickable(enabled = feed.url != null) { feed.url?.let(::open) },
                verticalAlignment = Alignment.CenterVertically) {
                BasicText("${feed.name} · $state", Modifier.weight(1f), style = RailTheme.captionStyle(RailTheme.warning))
                if (feed.url != null) RailIcon("external-link", Modifier.size(16.dp), tint = RailTheme.warning)
            }
        }
        val visible = if (expanded) value.items else value.items.take(4)
        visible.forEachIndexed { index, item ->
            if (index > 0) RailDivider()
            Row(Modifier.fillMaxWidth().heightIn(min = 44.dp).clip(RoundedCornerShape(8.dp))
                .clickable(onClickLabel = "打开原文") { open(item.url) }.testTag("rail-news-headline-$index")
                .padding(vertical = 11.dp, horizontal = 2.dp),
                verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    BasicText(item.title, style = RailTheme.cardBodyStyle().copy(fontWeight = FontWeight.Medium))
                    BasicText(listOf(item.published, item.source, item.topic).filter(String::isNotBlank).joinToString("  ·  "),
                        style = RailTheme.captionStyle())
                }
                RailIcon("external-link", Modifier.size(16.dp), tint = RailTheme.accent)
            }
        }
        if (compact && value.items.size > 4) {
            RailButton(if (expanded) "收起" else "展开其余 ${value.items.size - 4} 条", { expanded = !expanded },
                Modifier.fillMaxWidth(), style = RailButtonStyle.TONAL, tag = "rail-news-toggle")
        }
        val lastRead = value.feeds.mapNotNull { newsTime(it.fetched) }.distinct()
        if (lastRead.isNotEmpty()) BasicText("读取于 ${lastRead.joinToString(" / ")}（北京时间）",
            Modifier.padding(top = 8.dp), style = RailTheme.captionStyle())
    }
}

private class NewsQuery(val channel: String, val keyword: String, val refresh: Boolean)

@Composable
internal fun RailNewsToolView(
    baseUrl: String?, onBack: () -> Unit, onAskWithContext: (String, UiContextPayload) -> Unit,
) {
    var keyword by rememberSaveable { mutableStateOf("") }
    var channel by rememberSaveable { mutableStateOf("all") }
    var query by remember { mutableStateOf(NewsQuery(channel, keyword, false)) }
    var result by remember(baseUrl, query) { mutableStateOf<RailNewsResult?>(null) }
    var error by remember(baseUrl, query) { mutableStateOf<String?>(null) }
    val focus = LocalFocusManager.current
    val scroll = rememberScrollState()
    fun load(refresh: Boolean = false) {
        focus.clearFocus()
        query = NewsQuery(channel, keyword.trim(), refresh)
    }
    LaunchedEffect(query, baseUrl) {
        val url = baseUrl ?: return@LaunchedEffect
        val request = query
        scroll.scrollTo(0)
        try {
            result = withContext(Dispatchers.IO) {
                WorkbenchRepository(url).railNews(request.channel, request.keyword, request.refresh)
            }
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (failure: Exception) {
            error = failure.message ?: "铁路新闻暂时无法加载"
        }
    }
    val answer = result?.takeIf { it.items.isNotEmpty() }
    Column(Modifier.fillMaxSize().testTag("tool-rail-news-view")) {
        WorkbenchToolTopBar("铁路新闻", onBack, answer != null) {
            val ctx = answer?.followUpContext() ?: return@WorkbenchToolTopBar
            onAskWithContext("根据这些标题，哪些铁路动态值得关注？请附原文链接。", ctx)
        }
        Column(Modifier.fillMaxWidth().weight(1f).verticalScroll(scroll).padding(horizontal = RailTheme.gutter, vertical = 6.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp)) {
            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                RailTextField(keyword, { keyword = it.take(40) }, "搜索标题，如成都", Modifier.weight(1f),
                    keyboardOptions = KeyboardOptions(imeAction = ImeAction.Search),
                    keyboardActions = KeyboardActions(onSearch = { load() }), tag = "rail-news-keyword")
                RailButton("搜索", { load() }, compact = true, tag = "rail-news-search")
            }
            Row(Modifier.horizontalScroll(rememberScrollState()), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                newsChannels.forEach { (key, label) ->
                    RailChip(label, key == channel, { channel = key; load() }, tag = "rail-news-$key")
                }
            }
            val current = result
            when {
                baseUrl == null -> RailEmptyState("loader", "设备内服务正在启动")
                error != null -> RailEmptyState("radio-tower", "暂时无法读取新闻", body = error,
                    actionLabel = "重试", onAction = { load(true) })
                current == null -> RailEmptyState("loader", "正在读取铁路新闻…")
                else -> RailNewsCard(current, compact = false, onRefresh = { load(true) })
            }
        }
    }
}
