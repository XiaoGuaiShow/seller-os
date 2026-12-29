import { useEffect, useState } from "react";
import { readPersonalSource, setPersonalSource } from "../../api/dataSources";
import { setPersonalSourceReady } from "../../lib/dataSource";
import AppDialog from "../../components/AppDialog";
import { Button, Notice } from "../../components/ds";
import { useConfirm } from "../../components/ConfirmDialog";
import { errText } from "../../lib/errText";

export default function PersonalSource({ onSaved }: { onSaved: () => void }) {
  const [configured, setConfigured] = useState<boolean>();
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [key, setKey] = useState("");
  const [error, setError] = useState("");
  const confirm = useConfirm();

  useEffect(() => {
    let alive = true;
    readPersonalSource().then(data => {
      if (alive) setConfigured(data.configured);
    }).catch(() => { if (alive) setError("未能读取配置，请稍后重试"); });
    return () => { alive = false; };
  }, []);

  function close() {
    setKey("");
    setError("");
    setOpen(false);
  }

  async function save(clear = false) {
    if (busy || (!clear && !key.trim())) return;
    if (clear && !await confirm({ title: "清除个人数据源", message: "清除本账号的 Sorftime Key？已有报告会保留。", confirmText: "清除", danger: true })) return;
    setBusy(true);
    setError("");
    try {
      const data = await setPersonalSource(clear ? null : key.trim());
      setConfigured(data.configured);
      setPersonalSourceReady(data.configured);
      onSaved();
      close();
    } catch (e) {
      setError(errText(e, "更新个人数据源失败"));
    } finally {
      setBusy(false);
    }
  }

  return <>
    <Button onClick={() => setOpen(true)}>{configured === false ? "配置 Sorftime" : "个人数据源"}</Button>
    {open && <AppDialog title="个人数据源" width={470} onClose={close} dismissible={!busy}>
      <form className="tlx-form" style={{ padding: 20 }} onSubmit={e => { e.preventDefault(); void save(); }}>
        <label className="tlx-f" style={{ flex: "1 1 100%" }}>
          <span>Sorftime Key</span>
          <input className="dsx-input" type="password" autoComplete="new-password" maxLength={512}
            value={key} placeholder={configured ? "已配置，填写新 Key 可替换" : "填写本人的 Key"}
            onChange={e => setKey(e.target.value)} disabled={busy} />
        </label>
        <small>只用于当前账号。取数会消耗本人的 Sorftime 额度。更换设置后请重新核验领星目录。</small>
        {error && <Notice tone="bad">{error}</Notice>}
        <div className="dsx-head-actions">
          {configured && <Button disabled={busy} onClick={() => void save(true)}>清除</Button>}
          <Button kind="primary" disabled={busy || !key.trim()} onClick={() => void save()}>保存</Button>
        </div>
      </form>
    </AppDialog>}
  </>;
}
