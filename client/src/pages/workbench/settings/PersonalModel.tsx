import { useEffect, useState } from "react";
import {
  getPersonalModel, removePersonalModel, savePersonalModel, type PersonalModelState,
} from "../../../api/personalModel";
import { useConfirm } from "../../../components/ConfirmDialog";
import { Button, Notice } from "../../../components/ds";
import { errText } from "../../../lib/errText";

export default function PersonalModel() {
  const confirm = useConfirm();
  const [state, setState] = useState<PersonalModelState>();
  const [provider, setProvider] = useState("");
  const [model, setModel] = useState("");
  const [key, setKey] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  function display(next: PersonalModelState) {
    setState(next);
    setProvider(next.provider);
    setModel(next.model);
    setKey("");
  }

  useEffect(() => {
    let active = true;
    getPersonalModel().then(data => {
      if (active) display(data);
    }).catch(e => { if (active) setError(errText(e, "读取文本模型失败")); });
    return () => { active = false; };
  }, []);

  async function update(remove: boolean) {
    if (busy) return;
    if (remove && !await confirm({
      title: "移除文本模型", message: "将删除本账号保存的文本密钥，后续对话和任务恢复使用内置文本服务。",
      confirmText: "移除", danger: true,
    })) return;
    setBusy(true);
    setError("");
    try {
      display(remove ? await removePersonalModel() : await savePersonalModel(provider, model.trim(), key.trim()));
    } catch (e) {
      setError(errText(e, "未能更新文本模型"));
    } finally {
      setKey("");
      setBusy(false);
    }
  }

  if (!state) return error ? <Notice tone="bad">{error}</Notice> : <div role="status">正在读取文本模型…</div>;
  const selected = state.providers.find(p => p.id === provider);
  const current = state.providers.find(p => p.id === state.provider);
  return <div className="schx-form">
    {state.invalid ? <Notice tone="bad">配置不完整，文本调用已暂停。请重新保存或移除。</Notice>
      : <div role="status">{state.configured ? `已配置 · ${current?.label} · ${state.model}` : "使用内置文本服务"}</div>}
    <label className="schx-field">
      <span>服务商</span>
      <select className="dsx-input" value={provider} disabled={busy}
              onChange={e => { setProvider(e.target.value); setKey(""); setModel(""); }}>
        <option value="">请选择服务商</option>
        {state.providers.map(p => <option key={p.id} value={p.id}>{p.label}</option>)}
      </select>
    </label>
    <label className="schx-field">
      <span>文本模型名称</span>
      <input className="dsx-input" maxLength={120} disabled={busy} value={model} autoComplete="off"
             placeholder="填写服务商提供的模型 ID" onChange={e => setModel(e.target.value)} />
    </label>
    <label className="schx-field">
      <span>文本 API 密钥</span>
      <input className="dsx-input" type="password" autoComplete="new-password" maxLength={512} disabled={busy || !selected}
             value={key} onChange={e => setKey(e.target.value)}
             placeholder={state.configured ? "变更配置时请重新输入密钥" : "填写本人的 API 密钥"} />
    </label>
    <small>保存时不调用模型。之后，本账号的对话、引用资料和任务文本会发往{selected?.endpoint ?? "所选服务商"}，使用你的额度。调用失败时不会切换服务商。</small>
    {error && <Notice tone="bad">{error}</Notice>}
    <div className="schx-form-foot">
      {(state.configured || state.invalid) && <Button kind="ghost" disabled={busy} onClick={() => void update(true)}>移除文本模型</Button>}
      <Button kind="primary" disabled={busy || !selected || !model.trim() || !key.trim()}
              onClick={() => void update(false)}>保存文本模型</Button>
    </div>
  </div>;
}
