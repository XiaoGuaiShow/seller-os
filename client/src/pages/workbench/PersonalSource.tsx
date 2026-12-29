import { useEffect, useState } from "react";
import {
  connectPersonalSif, readPersonalSource, setPersonalSource, type PersonalProvider, type PersonalSourceState,
} from "../../api/dataSources";
import { setPersonalSourceReady } from "../../lib/dataSource";
import AppDialog from "../../components/AppDialog";
import { Button, Notice } from "../../components/ds";
import { useConfirm } from "../../components/ConfirmDialog";
import { errText } from "../../lib/errText";

const providers: Record<PersonalProvider, string> = {
  sorftime: "Sorftime", sellersprite: "卖家精灵", sif: "SIF",
};
const surfaces = { home: "市场看板", market: "市场调研", playbook: "打法推荐" };

export default function PersonalSource({ embedded = false, onSaved }: {
  embedded?: boolean; onSaved?: () => void;
}) {
  const [state, setState] = useState<PersonalSourceState>();
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState<PersonalProvider>("sorftime");
  const [busy, setBusy] = useState(false);
  const [key, setKey] = useState("");
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const confirm = useConfirm();
  const configured = !!state?.configured[active];
  const name = providers[active];

  useEffect(() => {
    if (!open && !embedded) return;
    let alive = true;
    setState(undefined);
    readPersonalSource().then(data => {
      if (alive) setState(data);
    }).catch(() => { if (alive) setError("未能读取个人数据源，请刷新后重试"); });
    return () => { alive = false; };
  }, [open, embedded]);

  function reset() {
    setKey("");
    setError("");
    setMessage("");
  }

  async function update(action: "save" | "clear" | "connect") {
    if (busy || (action === "save" && !key.trim())) return;
    if (action === "clear" && !await confirm({
      title: "清除个人数据源", message: `清除本账号的 ${name} 密钥？已有报告会保留。`, confirmText: "清除", danger: true,
    })) return;
    if (action === "connect" && !await confirm({
      title: "接入个人 SIF", confirmText: "开始采样",
      message: "将向 SIF 发送美国站示例关键词和 ASIN，多次调用工具以核验可用功能，可能消耗你的 SIF 额度。",
    })) return;
    setBusy(true);
    reset();
    try {
      if (action !== "connect") await setPersonalSource(active, action === "clear" ? null : key.trim());
      const data = await (action === "connect" ? connectPersonalSif() : readPersonalSource());
      setState(data);
      setPersonalSourceReady(data);
      setMessage(action === "clear" ? "已清除" : action === "connect" ? "已接入 SIF" : "密钥已保存");
      onSaved?.();
    } catch (e) {
      setError(errText(e, "未能确认数据源状态，请刷新后核对"));
    } finally {
      setBusy(false);
    }
  }

  const fields = <div style={{ display: "grid", gap: 12, minWidth: 0 }}>
    <label className="schx-field">
      <span>市场数据源</span>
      <select className="dsx-input" value={active} disabled={busy || !state}
              onChange={e => { reset(); setActive(e.target.value as PersonalProvider); }}>
        {(Object.keys(providers) as PersonalProvider[]).map(id => (
          <option key={id} value={id}>{providers[id]}{state?.configured[id] ? " · 已保存" : ""}</option>
        ))}
      </select>
    </label>
    <label className="schx-field">
      <span>{name} {active === "sorftime" ? "Key" : "MCP 密钥（secret-key）"}</span>
      <input className="dsx-input" type="password" autoComplete="new-password" maxLength={512}
             value={key} placeholder={configured ? "已保存，输入新密钥可替换" : "填写本人的密钥"}
             onChange={e => { setKey(e.target.value); setError(""); setMessage(""); }} disabled={busy || !state} />
    </label>
    <div className="hs-hint">
      {active === "sif"
        ? state?.sif_surfaces.length
          ? "已接入" + state.sif_surfaces.map(s => surfaces[s]).join("、") + "。更换密钥后需重新接入。"
          : "保存后点击「接入 SIF」核验可用功能，采样可能消耗你的额度。"
        : active === "sellersprite"
          ? "使用卖家精灵 MCP V2，可在市场看板、市场调研和打法推荐中选择。"
          : "选品和深度分析等专属报告需要本人的 Sorftime Key。"}
    </div>
    {error && <Notice tone="bad">{error}</Notice>}
    {message && <small role="status">{message}</small>}
    <div className="dsx-head-actions" style={{ flexWrap: "wrap" }}>
      {configured && <Button disabled={busy} onClick={() => void update("clear")}>清除</Button>}
      {active === "sif" && configured && <Button disabled={busy || !!key} onClick={() => void update("connect")}>
        {state?.sif_surfaces.length ? "重新接入 SIF" : "接入 SIF"}
      </Button>}
      <Button kind="primary" disabled={busy || !key.trim()} onClick={() => void update("save")}>
        {busy ? "处理中…" : "保存密钥"}
      </Button>
    </div>
  </div>;

  if (embedded) return fields;
  return <>
    <Button onClick={() => setOpen(true)}>个人数据源</Button>
    {open && <AppDialog title="个人数据源" width={470} onClose={() => { reset(); setOpen(false); }} dismissible={!busy}>
      <div style={{ padding: 20 }}>{fields}</div>
    </AppDialog>}
  </>;
}
