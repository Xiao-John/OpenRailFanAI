// Download the original structured database query, including its filters and order.
export async function downloadDataExport(card, apiBase = "", fetchImpl = fetch) {
  const query = card?.query_params;
  if (!query || typeof query !== "object" || Array.isArray(query) || !query.dataset) {
    throw new Error("导出查询条件缺失，请重新筛选数据");
  }
  const response = await fetchImpl(`${apiBase}/api/data-export/download`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(query),
  });
  if (!response.ok) {
    const detail = await response.json().catch(() => ({}));
    throw new Error(typeof detail.detail === "string" ? detail.detail : "数据下载失败，请重试");
  }
  const filename = response.headers.get("X-Export-Filename") || card.filename;
  if (!/^openrailfanai_[a-z0-9_]+\.(csv|json|jsonl)$/i.test(filename || "")) {
    throw new Error("导出文件名无效，请重新筛选数据");
  }
  const blob = await response.blob();
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 60000);
  return { filename, size_bytes: blob.size };
}

function element(tag, className, text) {
  const node = document.createElement(tag);
  node.className = className;
  if (text != null) node.textContent = text;
  return node;
}

export function renderDataExportCard(result, { apiBase = "", download = downloadDataExport } = {}) {
  const card = element("section", "schedule-card data-export-card");
  const head = element("div", "schedule-head");
  head.appendChild(element("strong", "schedule-code", result.label || result.dataset || "本地数据导出"));
  head.appendChild(element("span", "schedule-example", String(result.format || "csv").toUpperCase()));
  card.appendChild(head);
  card.appendChild(element("div", "schedule-meta",
    `命中 ${result.total_matched ?? "—"} 条 · 导出 ${result.exported_rows ?? "—"} 条`));
  if (result.filename) card.appendChild(element("div", "schedule-route", result.filename));
  if (result.truncated) {
    card.appendChild(element("div", "schedule-note", "已按本次查询的条数上限截取；下载保留相同筛选和排序。"));
  }
  const button = element("button", "station-screen-toggle data-export-download", "下载文件");
  button.type = "button";
  button.style.minHeight = "44px";
  const feedback = element("div", "schedule-note");
  feedback.setAttribute("role", "status");
  feedback.hidden = true;
  const available = ["success", "partial", "ok"].includes(result.status)
    && result.query_params && typeof result.query_params === "object" && result.query_params.dataset;
  button.disabled = !available;
  if (!available) {
    feedback.hidden = false;
    feedback.textContent = result.message || "导出查询条件缺失，请重新筛选数据";
  }
  button.addEventListener("click", async () => {
    if (button.disabled) return;
    button.disabled = true;
    button.textContent = "正在下载…";
    feedback.hidden = true;
    try {
      const file = await download(result, apiBase);
      feedback.textContent = `已下载 ${file.filename}`;
    } catch (error) {
      feedback.textContent = error?.message || "数据下载失败，请重试";
    } finally {
      feedback.hidden = false;
      button.disabled = false;
      button.textContent = "下载文件";
    }
  });
  card.append(button, feedback);
  if (result.sources?.length) {
    card.appendChild(element("div", "schedule-source", result.sources.join(" · ")));
  }
  return card;
}
