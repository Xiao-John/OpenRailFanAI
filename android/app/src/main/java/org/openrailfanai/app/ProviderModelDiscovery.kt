package org.openrailfanai.app

import java.net.URI
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.delay
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.withContext
import org.json.JSONObject

internal class ModelChoices(
    val chat: List<String> = emptyList(),
    val all: List<String> = chat,
    val message: String = "",
    val loading: Boolean = false,
    val manualInput: Boolean = false,
)

internal fun modelChoices(response: JSONObject, key: String): ModelChoices {
    if (response.has("ok") && !response.optBoolean("ok")) {
        return ModelChoices(message = providerFailureCopy(response.optString("error")), manualInput = true)
    }
    fun ids(name: String): List<String> {
        val values = response.optJSONArray(name) ?: return emptyList()
        return (0 until values.length()).mapNotNull { i ->
            (values.opt(i) as? String)?.trim()?.takeIf {
                it.isNotEmpty() && it.none(Char::isISOControl) && it != key && (key.length < 6 || !it.contains(key))
            }
        }.distinct()
    }
    val full = ids("models")
    val chat = if (response.has("chat_models")) ids("chat_models") else full
    val all = (chat + full).distinct()
    val message = when {
        all.isEmpty() -> "服务未返回模型，可直接填写模型名称。"
        chat.isEmpty() -> "未识别出对话模型，可查看全部模型或手动填写。"
        else -> "检测到 ${chat.size} 个候选对话模型，点模型行选择。"
    }
    return ModelChoices(chat, all, message, manualInput = chat.isEmpty())
}

/** One settings session. Never carry an existing key automatically to a different origin. */
internal class ProviderModelDiscovery(initial: List<ProviderConfig>) {
    private val origins = mutableMapOf<String, String>()

    init { initial.forEach(::keyChanged) }

    private fun origin(url: String): String? {
        val uri = runCatching { URI(url) }.getOrNull() ?: return null
        val host = uri.host?.lowercase() ?: return null
        val scheme = uri.scheme?.lowercase() ?: return null
        if (scheme !in setOf("https", "http") || uri.userInfo != null || uri.query != null ||
            uri.fragment != null || uri.port !in -1..65535 || uri.port == 0) return null
        val port = if (uri.port > 0) uri.port else if (scheme == "https") 443 else 80
        return "$scheme://$host:$port"
    }

    fun keyChanged(config: ProviderConfig) {
        val current = origin(config.baseUrl)
        if (config.key.isBlank() || current == null) origins.remove(config.id)
        else origins[config.id] = current
    }

    suspend fun discover(
        client: SettingsClient,
        config: ProviderConfig,
        manual: Boolean,
        onLoading: () -> Unit = {},
    ): ModelChoices {
        if (config.key.isBlank() || config.baseUrl.isBlank()) {
            return ModelChoices(message = if (manual) "请先填写接口地址和 API Key。" else "")
        }
        if (!manual) delay(750)
        val current = origin(config.baseUrl)
            ?: return ModelChoices(message = "请检查接口地址。", manualInput = true)
        if (!manual && origins[config.id]?.let { it != current } == true) {
            return ModelChoices(message = "服务地址已更换。请重新填写密钥，或确认新地址后点刷新。")
        }
        if (!manual && !current.startsWith("https://")) {
            return ModelChoices(message = "HTTP 接口请确认地址后点刷新。", manualInput = true)
        }
        origins[config.id] = current
        onLoading()
        return try {
            withContext(Dispatchers.IO) { modelChoices(client.models(config), config.key) }
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            currentCoroutineContext().ensureActive()
            ModelChoices(message = providerFailureCopy(e.message.orEmpty()), manualInput = true)
        }
    }
}
