import { useState } from "react";
import { useDialogs } from "../../../components/ConfirmDialog";
import { Button, Notice } from "../../../components/ds";
import { saveImageConnection, removeImageConnection } from "../../../api/imageTranslate";
import { errText } from "../../../lib/errText";

export type Connection = { image_endpoint: string; image_model: string; image_ready: boolean };

export default function PersonalImageSettings({ connection, saved, busy, embedded = false }: {
  embedded?: boolean;
  connection: Connection;
  saved: (next: Connection) => void;
  busy: boolean;
}) {
  const { confirm } = useDialogs();
  const [open, setOpen] = useState(false);
  const [key, setKey] = useState("");
  const [model, setModel] = useState(connection.image_model);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");

  async function update(remove = false) {
    if (saving || busy) return;
    if (remove && !await confirm({ title: "移除我的生图密钥", message: "图片翻译和 Listing 生图都会停用，已保存的图片仍可查看。", confirmText: "移除", danger: true })) return;
    setError("");
    setSaving(true);
    try {
      const next: Connection = remove ? await removeImageConnection() : await saveImageConnection(key.trim(), model.trim());
      saved(next);
      window.dispatchEvent(new CustomEvent("seller-os:image-connection", { detail: next }));
      setModel(next.image_model);
      setOpen(false);
    } catch (e) {
      setError(errText(e, "未能保存生图设置"));
    } finally {
      setKey("");
      setSaving(false);
    }
  }

  return <div className="schx-form">
    {!embedded && <Button size="sm" disabled={saving || busy} onClick={() => { setKey(""); setError(""); setOpen(!open); setModel(connection.image_model); }}>
      {open ? "取消" : connection.image_ready ? "管理我的生图接口" : "配置我的生图接口"}
    </Button>}
    {(embedded || open) && <>
      {embedded && <div role="status">{connection.image_ready ? "已配置 · " + connection.image_model : "尚未配置"}</div>}
      <small>图片翻译和 Listing 生图共用本账号的 APIMart 密钥。实际生成会向 {connection.image_endpoint} 发送提示词和图片，并使用你的额度。保存时不会试生成。</small>
      <label className="schx-field">
        <span>模型名称</span>
        <input className="dsx-input" maxLength={120} value={model} onChange={e => setModel(e.target.value)} placeholder="填写服务商提供的生图模型名称" />
      </label>
      <label className="schx-field">
        <span>APIMart 密钥</span>
        <input className="dsx-input" type="password" autoComplete="new-password" maxLength={512}
          value={key} onChange={e => setKey(e.target.value)} placeholder="只保存到我的账号" />
      </label>
      {error && <Notice tone="bad">{error}</Notice>}
      <div className="schx-form-foot">
        {connection.image_ready && <Button kind="ghost" disabled={saving || busy} onClick={() => void update(true)}>移除密钥</Button>}
        <Button kind="primary" disabled={saving || busy || !model.trim() || !key.trim()} onClick={() => void update()}>保存接口</Button>
      </div>
    </>}
  </div>;
}
