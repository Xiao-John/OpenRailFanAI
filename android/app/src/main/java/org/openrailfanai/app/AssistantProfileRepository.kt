package org.openrailfanai.app

import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.util.Base64
import org.json.JSONArray
import org.json.JSONObject
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URL

data class AssistantAvatar(
    val kind: String, // "logo" | "preset" | "custom"
    val id: String? = null,
    val url: String = "/assets/brand/new-logo-original.png",
) {
    fun toJson(): JSONObject = JSONObject()
        .put("kind", kind)
        .put("url", url)
        .also { obj -> id?.let { obj.put("id", it) } }
}

data class AssistantProfile(
    val id: String = "default",
    val name: String = "叶芃",
    val revision: Int = 0,
    val avatar: AssistantAvatar = AssistantAvatar(kind = "logo"),
) {
    fun toJson(): JSONObject = JSONObject()
        .put("id", id)
        .put("name", name)
        .put("revision", revision)
        .put("avatar", avatar.toJson())
}

internal data class AvatarPreset(
    val id: String,
    val label: String,
    val url: String,
)

internal data class AssistantPersonalityDoc(
    val filename: String = "personality.md",
    val content: String = "",
    val revision: Int = 0,
    val isDefault: Boolean = true,
    val sha256: String = "",
    val maxBytes: Int = 16384,
)

internal data class AssistantPersonalityMeta(
    val revision: Int,
    val sha256: String,
    val isDefault: Boolean,
) {
    fun toJson(): JSONObject = JSONObject()
        .put("revision", revision)
        .put("sha256", sha256)
        .put("is_default", isDefault)
}

internal class AssistantConflictException(message: String) : IllegalStateException(message)
internal class AssistantForbiddenException(message: String) : IllegalStateException(message)
internal class AssistantValidationException(message: String) : IllegalArgumentException(message)

/**
 * Loopback HTTP client for `/api/assistant` (profile/name/avatar) and `/api/assistant/personality`.
 * Profile revision and personality revision are strictly independent domains.
 */
internal class AssistantProfileRepository(private val baseUrl: String) {
    private val base = baseUrl.trim().trimEnd('/')

    fun getProfile(): AssistantProfile = parseProfile(requestJson("GET", "/api/assistant"))

    fun rename(name: String, expectedRevision: Int, confirmed: Boolean = true): AssistantProfile {
        val body = JSONObject()
            .put("name", name)
            .put("expected_revision", expectedRevision)
            .put("confirmed", confirmed)
        return parseProfile(requestJson("PATCH", "/api/assistant/name", body))
    }

    fun listAvatarPresets(): List<AvatarPreset> {
        val json = requestJson("GET", "/api/assistant/avatar/presets")
        val arr = json.optJSONArray("presets") ?: return emptyList()
        return buildList {
            for (i in 0 until arr.length()) {
                val item = arr.optJSONObject(i) ?: continue
                val id = item.optString("id").takeIf(String::isNotBlank) ?: continue
                add(
                    AvatarPreset(
                        id = id,
                        label = item.optString("label").ifBlank { id },
                        url = item.optString("url"),
                    )
                )
            }
        }
    }

    fun selectAvatarPreset(presetId: String, expectedRevision: Int, confirmed: Boolean = true): AssistantProfile {
        val body = JSONObject()
            .put("preset_id", presetId)
            .put("expected_revision", expectedRevision)
            .put("confirmed", confirmed)
        return parseProfile(requestJson("PUT", "/api/assistant/avatar/preset", body))
    }

    fun uploadAvatar(bytes: ByteArray, mime: String, expectedRevision: Int, confirmed: Boolean = true): AssistantProfile {
        val b64 = Base64.encodeToString(bytes, Base64.NO_WRAP)
        val body = JSONObject()
            .put("image_base64", b64)
            .put("mime", mime)
            .put("expected_revision", expectedRevision)
            .put("confirmed", confirmed)
        return parseProfile(requestJson("PUT", "/api/assistant/avatar", body))
    }

    fun resetAvatarToLogo(expectedRevision: Int, confirmed: Boolean = true): AssistantProfile {
        val body = JSONObject()
            .put("expected_revision", expectedRevision)
            .put("confirmed", confirmed)
        return parseProfile(requestJson("DELETE", "/api/assistant/avatar", body))
    }

    fun resetProfile(expectedRevision: Int, confirmed: Boolean = true): AssistantProfile {
        val body = JSONObject()
            .put("expected_revision", expectedRevision)
            .put("confirmed", confirmed)
        return parseProfile(requestJson("POST", "/api/assistant/reset", body))
    }

    fun getPersonality(): AssistantPersonalityDoc = parsePersonalityDoc(requestJson("GET", "/api/assistant/personality"))

    fun savePersonality(content: String, expectedRevision: Int, confirmed: Boolean = true): AssistantPersonalityDoc {
        val body = JSONObject()
            .put("content", content)
            .put("expected_revision", expectedRevision)
            .put("confirmed", confirmed)
        return parsePersonalityDoc(requestJson("PUT", "/api/assistant/personality", body))
    }

    fun refinePersonality(
        instruction: String,
        llmSpec: JSONObject? = null,
        expectedRevision: Int? = null,
        confirmed: Boolean = true,
    ): AssistantPersonalityDoc {
        val body = JSONObject()
            .put("instruction", instruction)
            .put("confirmed", confirmed)
        if (expectedRevision != null) body.put("expected_revision", expectedRevision)
        llmSpec?.let { spec ->
            val keys = spec.keys()
            while (keys.hasNext()) {
                val key = keys.next()
                if (key in setOf("provider", "model", "api", "base_url", "api_key", "max_tokens", "context_tokens")) {
                    body.put(key, spec.opt(key))
                }
            }
        }
        return parsePersonalityDoc(requestJson("POST", "/api/assistant/personality/refine", body, readTimeoutMs = 95_000))
    }

    fun resetPersonality(expectedRevision: Int, confirmed: Boolean = true): AssistantPersonalityDoc {
        val body = JSONObject()
            .put("expected_revision", expectedRevision)
            .put("confirmed", confirmed)
        return parsePersonalityDoc(requestJson("POST", "/api/assistant/personality/reset", body))
    }

    fun loadBitmap(relativeOrFullUrl: String): Bitmap? {
        val target = if (relativeOrFullUrl.startsWith("http://") || relativeOrFullUrl.startsWith("https://")) {
            relativeOrFullUrl
        } else {
            base + (if (relativeOrFullUrl.startsWith("/")) relativeOrFullUrl else "/$relativeOrFullUrl")
        }
        val conn = URL(target).openConnection() as HttpURLConnection
        conn.requestMethod = "GET"
        conn.connectTimeout = 8_000
        conn.readTimeout = 10_000
        return try {
            if (conn.responseCode in 200..299) {
                conn.inputStream.use { BitmapFactory.decodeStream(it) }
            } else null
        } finally {
            conn.disconnect()
        }
    }

    private fun requestJson(method: String, path: String, body: JSONObject? = null, readTimeoutMs: Int = 15_000): JSONObject {
        val conn = URL(base + path).openConnection() as HttpURLConnection
        conn.requestMethod = method
        conn.connectTimeout = 10_000
        conn.readTimeout = readTimeoutMs
        conn.setRequestProperty("Accept", "application/json")
        if (body != null) {
            conn.setRequestProperty("Content-Type", "application/json; charset=utf-8")
            conn.doOutput = true
        }
        try {
            if (body != null) {
                conn.outputStream.use { it.write(body.toString().toByteArray(Charsets.UTF_8)) }
            }
            val code = conn.responseCode
            val text = (if (code in 200..299) conn.inputStream else conn.errorStream)
                ?.bufferedReader()?.use { it.readText() }.orEmpty()
            if (code !in 200..299) {
                val detail = extractDetail(text)
                when (code) {
                    403 -> throw AssistantForbiddenException(detail.ifBlank { "仅支持在本机应用中修改助手资料。" })
                    409 -> throw AssistantConflictException(detail.ifBlank { "资料已在别处更新，请核对最新内容后再提交。" })
                    422 -> throw AssistantValidationException(detail.ifBlank { "输入内容不符合格式要求，请检查后重试。" })
                    else -> throw IOException(detail.ifBlank { "请求失败（HTTP $code）" })
                }
            }
            return if (text.isBlank()) JSONObject() else JSONObject(text)
        } finally {
            conn.disconnect()
        }
    }

    companion object {
        fun extractDetail(text: String): String = runCatching {
            val json = JSONObject(text)
            val detail = json.opt("detail")
            when (detail) {
                is String -> detail
                is JSONArray -> (0 until detail.length()).mapNotNull {
                    detail.optJSONObject(it)?.optString("msg")?.takeIf(String::isNotBlank)
                }.joinToString("；")
                else -> ""
            }
        }.getOrDefault("")

        fun parseProfile(json: JSONObject?): AssistantProfile {
            if (json == null) return AssistantProfile()
            val av = json.optJSONObject("avatar")
            val avatar = AssistantAvatar(
                kind = av?.optString("kind").orEmpty().ifBlank { "logo" },
                id = av?.optString("id")?.takeIf(String::isNotBlank),
                url = av?.optString("url").orEmpty().ifBlank { "/assets/brand/new-logo-original.png" },
            )
            return AssistantProfile(
                id = json.optString("id").ifBlank { "default" },
                name = json.optString("name").ifBlank { "叶芃" },
                revision = json.optInt("revision", 0),
                avatar = avatar,
            )
        }

        fun parsePersonalityDoc(json: JSONObject): AssistantPersonalityDoc = AssistantPersonalityDoc(
            filename = json.optString("filename").ifBlank { "personality.md" },
            content = json.optString("content"),
            revision = json.optInt("revision", 0),
            isDefault = json.optBoolean("is_default", true),
            sha256 = json.optString("sha256"),
            maxBytes = json.optInt("max_bytes", 16384),
        )

        fun parsePersonalityMeta(json: JSONObject?): AssistantPersonalityMeta? {
            if (json == null) return null
            if (!json.has("revision") && !json.has("sha256")) return null
            return AssistantPersonalityMeta(
                revision = json.optInt("revision", 0),
                sha256 = json.optString("sha256"),
                isDefault = json.optBoolean("is_default", true),
            )
        }
    }
}
