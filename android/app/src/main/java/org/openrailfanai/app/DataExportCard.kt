package org.openrailfanai.app

import android.app.Activity
import android.content.Intent
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.text.BasicText
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.testTag
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONObject

/** The curated export retains its complete query for a user-initiated download. */
@Composable
internal fun DataExportCard(value: JSONObject, baseUrl: String?, modifier: Modifier = Modifier) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    var downloading by remember { mutableStateOf(false) }
    var pending by remember { mutableStateOf<ExportDownloadResult?>(null) }
    var message by remember { mutableStateOf<String?>(null) }
    val save = rememberLauncherForActivityResult(ActivityResultContracts.StartActivityForResult()) { result ->
        val download = pending
        pending = null
        val uri = result.data?.data
        if (result.resultCode == Activity.RESULT_OK && download != null && uri != null) scope.launch {
            downloading = true
            try {
                withContext(Dispatchers.IO) {
                    val output = context.contentResolver.openOutputStream(uri) ?: error("无法写入文件")
                    output.use { it.write(download.bytes) }
                }
                message = "已保存 ${download.filename}（${download.exportedRows} 条）"
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                message = e.message ?: "文件保存失败"
            } finally { downloading = false }
        }
    }
    RailCard(modifier.fillMaxWidth(), contentPadding = PaddingValues(RailTheme.space4), tag = "data-export-card") {
        Column(verticalArrangement = Arrangement.spacedBy(RailTheme.space3)) {
            BasicText(value.optString("label", "本地数据导出"), style = RailTheme.titleStyle())
            BasicText("${value.optInt("exported_rows")} / 共命中 ${value.optInt("total_matched")} 条 · ${value.optString("format", "csv").uppercase()}",
                style = RailTheme.bodyStyle())
            BasicText(value.optString("filename"), style = RailTheme.captionStyle())
            if (value.optBoolean("truncated")) BasicText("已按本次导出上限截取", style = RailTheme.captionStyle())
            RailButton(
                label = if (downloading) "正在保存…" else "保存导出文件",
                enabled = baseUrl != null && value.optString("status") == "success" && value.optJSONObject("query_params") != null && !downloading && pending == null,
                modifier = Modifier.testTag("data-export-save"),
                onClick = {
                    scope.launch {
                        downloading = true
                        message = null
                        try {
                            val download = withContext(Dispatchers.IO) { WorkbenchRepository(requireNotNull(baseUrl)).downloadExport(value.getJSONObject("query_params")) }
                            pending = download
                            save.launch(Intent(Intent.ACTION_CREATE_DOCUMENT).apply {
                                addCategory(Intent.CATEGORY_OPENABLE)
                                type = download.mimeType
                                putExtra(Intent.EXTRA_TITLE, download.filename)
                            })
                        } catch (e: CancellationException) {
                            throw e
                        } catch (e: Exception) {
                            pending = null
                            message = e.message ?: "下载失败，请重试"
                        } finally { downloading = false }
                    }
                },
            )
            message?.let { BasicText(it, style = RailTheme.captionStyle()) }
        }
    }
}
