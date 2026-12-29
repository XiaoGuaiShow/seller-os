import { useState } from "react";
import { readMemory, saveMemory } from "../../api/personalChat";
import AppDialog from "../../components/AppDialog";
import { Button, Notice } from "../../components/ds";
import { useConfirm } from "../../components/ConfirmDialog";
import { errText } from "../../lib/errText";

export default function PersonalMemory({ disabled }: { disabled?: boolean }) {
  const [open, setOpen] = useState(false);
  const [current, setCurrent] = useState<Awaited<ReturnType<typeof readMemory>>>();
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const confirm = useConfirm();

  function close() {
    setCurrent(undefined);
    setDraft("");
    setError("");
    setOpen(false);
  }

  async function load() {
    setOpen(true);
    setBusy(true);
    try {
      const data = await readMemory();
      setCurrent(data);
      setDraft(data.text);
    } catch (e) {
      setError(errText(e, "读取个人记忆失败"));
    } finally { setBusy(false); }
  }

  async function save(text: string) {
    if (!current || busy) return;
    if (!text && !await confirm({ title: "清除个人记忆", message: "后续提问不再附带这些内容。已保存的历史对话会保留。", danger: true, confirmText: "清除" })) return;
    setBusy(true);
    setError("");
    try {
      await saveMemory(text, current.revision);
      close();
    } catch (e) {
      setError(errText(e, "保存个人记忆失败"));
    } finally { setBusy(false); }
  }

  return <>
    <Button disabled={disabled} onClick={() => void load()}>个人记忆</Button>
    {open && <AppDialog title="个人记忆" width={520} onClose={close} dismissible={!busy}>
      <div className="schx-form" style={{ padding: 20 }}>
        <label className="schx-field">
          <span>保存后，每次在任务台的个人会话中提问都会将这些内容提供给模型。只记录手动填写的内容，请勿写入密钥或密码。</span>
          <textarea className="dsx-input" aria-label="个人偏好" rows={7} style={{ height: "auto" }}
            maxLength={2000} disabled={!current || busy} placeholder="例如，先给结论，再按站点列出依据。"
            value={draft} onChange={e => setDraft(e.target.value)} />
        </label>
        {error && <Notice tone="bad">{error}</Notice>}
        <div className="schx-form-foot">
          {current?.text && <Button disabled={busy} onClick={() => void save("")}>清除</Button>}
          <Button kind="primary" disabled={!current || busy || !draft.trim() || draft.trim() === current.text}
            onClick={() => void save(draft.trim())}>保存</Button>
        </div>
      </div>
    </AppDialog>}
  </>;
}
