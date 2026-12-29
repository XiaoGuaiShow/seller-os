/**
 * 把一张附图换成 `ivyea-ref://` 短句柄。
 *
 * 任务台在发送前调它：图片本体留在服务器上，只有句柄跟着这一轮进模型，agent 拿
 * 句柄填 image_generate 的 image_urls 就是图生图。data URL 有几百 KB，让它穿过
 * 工具调用参数是不可能的。
 */
export async function imageRef(dataUrl: string, signal?: AbortSignal): Promise<{ ref: string; bytes: number }> {
  const r = await fetch("/api/host/assistant/image/ref", {
    method: "POST", signal,
    headers: { "Content-Type": "application/json" },
    credentials: "include",
    body: JSON.stringify({ data_url: dataUrl }),
  });
  if (!r.ok) {
    const d = await r.json().catch(() => ({} as any));
    throw new Error(d.detail || `HTTP ${r.status}`);
  }
  return r.json();
}

/**
 * `ivyea-ref://<id>` → 能直接放进 `<img src>` 的地址。
 *
 * 历史会话是从 agent 的存档里恢复的，而存档里只有文字（图片从来不进模型），
 * 用户发过的那张图只剩这串句柄 —— 会话记录里的缩略图靠它取回原图。
 * 不是句柄（http 地址、data URL）就原样返回。
 */
export function imageRefUrl(ref: string, scope: "host" | "personal"): string {
  const id = String(ref || "").trim();
  if (!id.startsWith("ivyea-ref://")) return id;
  return (scope === "host" ? "/api/host" : "/api") + "/assistant/image/ref/" + encodeURIComponent(id.slice("ivyea-ref://".length));
}

/** 只替换主机会话中站内的历史资源地址。保留外站链接、用户输入和已迁移的地址。 */
export function hostAssistantLinks(text: string): string {
  return text.replace(/(^|[\s("'=])\/api\/assistant\/(?=(?:session-(?:image|file)\/|image\/(?:ref\/|status\b)))/g,
    "$1/api/host/assistant/");
}
