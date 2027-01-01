import { useEffect, useState } from "react";
import { getSettings, patchSettings, type HubSettings } from "../../../api/settings";
import { getStatus, listSellers } from "../../../api/lingxing";
import { useConfirm } from "../../../components/ConfirmDialog";
import { Button, Notice, Skeleton } from "../../../components/ds";
import { useToast } from "../../../components/toast";
import { errText } from "../../../lib/errText";
import { storeParts, type StoreLike } from "../../../lib/storeGroups";
import type { LingXingStatus } from "../lingxingTypes";

const ids = (csv?: string) => (csv || "").split(/[,，]/).map(x => x.trim()).filter(Boolean);
function label(s: StoreLike) {
  const { erp, site } = storeParts(s);
  return [erp, site, s.country, "SID " + s.sid].filter(Boolean).join(" · ");
}

async function readPolicy() {
  const [{ settings: s }, st] = await Promise.all([getSettings(), getStatus<LingXingStatus>()]);
  return {
    scope: ids(st.scope_stores),
    trial: s.lingxing_profit_trial ?? false,
    trialUntil: s.lingxing_profit_trial_until ?? 0,
    floor: s.lingxing_profit_floor ?? 0,
    target: s.lingxing_target_acos_override,
    parents: s.lingxing_parent_acos ?? "",
    human: st.require_human,
    fast: s.lingxing_fast_lane_enabled,
    writable: st.operate_active,
    enabled: st.master_enabled,
    scan: ids(s.lingxing_auto_stores),
    days: s.lingxing_auto_report_days,
    wait: s.lingxing_opt_exclude_recent_days,
  };
}

export default function AdPolicy({ onSaved }: { onSaved: () => void }) {
  const confirm = useConfirm();
  const notify = useToast();
  const [before, setBefore] = useState<Awaited<ReturnType<typeof readPolicy>>>();
  const [shops, setShops] = useState<StoreLike[]>([]);
  const [scope, setScope] = useState<string[]>([]);
  const [target, setTarget] = useState("");
  const [parents, setParents] = useState("");
  const [trial, setTrial] = useState(false);
  const [floor, setFloor] = useState("");
  const [days, setDays] = useState("");
  const [wait, setWait] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let alive = true;
    void (async () => {
      try {
        const current = await readPolicy();
        const rows = current.enabled ? await listSellers<StoreLike>() : [];
        if (!alive) return;
        setBefore(current);
        setShops(rows);
        setScope(current.scope);
        setDays(String(current.days ?? ""));
        setWait(String(current.wait ?? ""));
        setParents(current.parents);
        setTrial(current.trial);
        setFloor(current.floor ? String(Number((current.floor * 100).toPrecision(12))) : "");
        setTarget(current.target ? String(Number((current.target * 100).toPrecision(12))) : "");
      } catch (e) {
        if (alive) setError(errText(e, "读取主机设置失败，请收起后重试"));
      }
    })();
    return () => { alive = false; };
  }, []);

  if (!before) return error ? <Notice tone="bad">{error}</Notice> : <Skeleton rows={3} />;
  if (before.writable) return <Notice tone="warn">请在「广告审批」关闭主机写操作，再编辑设置。</Notice>;
  if (!before.enabled || !shops.length) return <Notice tone="warn">未能核实店铺。请检查主机领星连接和数据开关。</Notice>;
  const labels = new Map(shops.map(s => [String(s.sid), label(s)]));
  if (labels.size !== shops.length || [...labels.keys()].some(x => !/^[1-9]\d*$/.test(x))) {
    return <Notice tone="warn">店铺 SID 不完整或重复，请先核对领星授权。</Notice>;
  }
  const unknown = scope.filter(id => !labels.has(id));
  const specific = new Set<string>();
  const invalidRow = parents.split(/\r?\n/).findIndex(line => {
    if (!line.trim()) return false;
    const parts = line.trim().split(/\s+/);
    const [sid, parent, pct] = parts;
    const key = sid + "/" + parent;
    if (parts.length !== 3 || !labels.has(sid) || !/^[A-Z0-9]{10}$/.test(parent)
      || !/^\d{1,3}(\.\d{1,4})?$/.test(pct) || !(Number(pct) > 0) || specific.has(key)) return true;
    specific.add(key);
    return false;
  });
  const ratio = target.trim() ? Number((Number(target) / 100).toPrecision(12)) : 0;
  const invalid = target.trim() && (!Number.isFinite(ratio) || ratio <= 0);
  const minMargin = Number((Number(floor) / 100).toPrecision(12));
  const invalidFloor = !Number.isFinite(minMargin) || minMargin < 0 || minMargin > 1;
  const invalidWindow = !/^\d+$/.test(days) || Number(days) < 1 || Number(days) > 30 || !/^\d+$/.test(wait) || Number(wait) > 30;
  const changes: Partial<HubSettings> = {};
  if (trial !== before.trial) changes.lingxing_profit_trial = trial;
  if (minMargin !== before.floor) changes.lingxing_profit_floor = minMargin;
  if (Number(days) !== before.days) changes.lingxing_auto_report_days = Number(days);
  if (Number(wait) !== before.wait) changes.lingxing_opt_exclude_recent_days = Number(wait);
  if (ratio !== before.target) changes.lingxing_target_acos_override = ratio;
  if (parents !== before.parents) changes.lingxing_parent_acos = parents;
  if (scope.join() !== before.scope.join()) changes.lingxing_scope_stores = scope.join();
  if (before.human !== true) changes.lingxing_operate_require_human = true;
  if (before.fast !== false) changes.lingxing_fast_lane_enabled = false;

  async function save() {
    if (busy || !before || invalidFloor || invalid || invalidRow >= 0 || invalidWindow || unknown.length || !Object.keys(changes).length) return;
    const scopeText = scope.map(x => labels.get(x)).join("\n") || "无可写店铺";
    setBusy(true);
    try {
      if (!await confirm({ title: "确认主机广告设置", confirmText: "确认保存", danger: true,
        message: "这些设置对主机领星广告任务生效，保存不会打开写操作。\n"
          + (trial ? "只读试用，不生成广告工单。主机已启用研判时，可能消耗模型额度。\n" : "按原流程生成候选工单。\n")
          + (minMargin ? "父体毛利率下限 " + floor + "%\n" : "未设父体毛利率下限。\n")
          + "分析 " + days + " 天，剔除最近 " + wait + " 个已结束日。\n"
          + (ratio ? "目标 ACOS " + target + "%\n" : "清除手动目标，按已有毛利率设置判断。\n")
          + "父体专属目标 " + specific.size + " 条。优先按 SID 与父 ASIN 匹配。\n"
          + "逐项人工确认，关闭免复核。\n允许写入的店铺\n" + scopeText })) return;
      if (JSON.stringify(await readPolicy()) !== JSON.stringify(before)) {
        setError("主机设置已变化，未提交。请收起后重新核对。");
        return;
      }
      const { settings } = await patchSettings(changes);
      if (Object.entries(changes).some(([k, v]) => settings[k as keyof HubSettings] !== v)) {
        setError("保存结果与提交内容不一致，请重新读取设置核对。");
        return;
      }
      notify("success", "主机广告设置已保存");
      onSaved();
    } catch (e) { setError(errText(e, "保存结果未确认，请重新核对设置")); }
    finally { setBusy(false); }
  }

  return (
    <section className="auto-set ad-policy" aria-label="主机广告设置">
      <p>分析范围为{before.scan.length ? before.scan.map(x => labels.get(x) || "SID " + x).join("、") : "主机领星授权店铺"}。
        店铺白名单只限制写入。</p>
      <label className="auto-set-row">
        <input type="checkbox" checked={trial} disabled={busy || before.trialUntil * 1000 > Date.now()} onChange={e => setTrial(e.target.checked)} />
        <span>仅试用，不生成广告工单</span>
      </label>
      {before.trialUntil > 0 && <p>试用排程截止到 {new Date(before.trialUntil * 1000).toLocaleString("zh-CN")}，届时停止自动运行，保留只读保护。结束试用后需另行启用排程。</p>}
      <p>试用时只读经营数据，已有广告目标时可对照商品推广报表。大模型研判由主机单独启用，实际调用见当期简报。旧专员工单暂停执行，仍可回滚。</p>
      <label className="auto-set-row"><span>父体毛利率下限</span>
        <input className="auto-num-input" type="number" value={floor} placeholder="未设" min="0" max="100" step="any"
               disabled={busy} onChange={e => setFloor(e.target.value)} />%
      </label>
      {invalidFloor ? <Notice tone="warn">请填写 0 至 100 之间的百分比。</Notice>
        : <p>用父体预估毛利除以销售额。低于下限时提示复核、暂停扩量。留空或 0 表示不设下限。</p>}
      <div className="ad-window">
        <label className="auto-set-row"><span>分析天数</span>
          <input className="auto-num-input" type="number" value={days} min="1" max="30" step="1"
                 disabled={busy} onChange={e => setDays(e.target.value)} />天
        </label>
        <label className="auto-set-row"><span>归因等待</span>
          <input className="auto-num-input" type="number" value={wait} min="0" max="30" step="1"
                 disabled={busy} onChange={e => setWait(e.target.value)} />天
        </label>
      </div>
      {invalidWindow ? <Notice tone="warn">分析天数请填 1 至 30，归因等待请填 0 至 30，均为整数。</Notice>
        : <p>剔除最近 {wait} 个已结束日，再分析此前 {days} 天。商品推广可按 7 天归因期留出回补时间。</p>}
      <label className="auto-set-row"><span>目标 ACOS</span>
        <input className="auto-num-input" type="number" value={target} placeholder="未填" min="0" step="any"
               disabled={busy} onChange={e => setTarget(e.target.value)} />%
      </label>
      <p>通用目标留空时沿用已有毛利率设置。两项都没有时，未单独设目标的父体只做风险诊断。</p>
      <label className="ad-parent-targets">父体专属目标（%）
        <textarea rows={3} maxLength={32000} disabled={busy} value={parents} spellCheck={false}
                  placeholder="101 B000000008 24.5" onChange={e => setParents(e.target.value)} />
      </label>
      <p>每行依次填店铺 SID、父 ASIN 和目标百分数，空格分隔。匹配后优先于通用目标，删除对应行可恢复通用设置。</p>
      {invalidRow >= 0 && <Notice tone="warn">第 {invalidRow + 1} 行请核对 SID、10 位大写父 ASIN 和正数百分比，同一店铺的父体不能重复。</Notice>}
      <fieldset disabled={busy}>
        <legend>主机可写店铺 · {scope.length} 家</legend>
        <div className="ad-shops">
          {shops.map(s => {
            const sid = String(s.sid);
            return <label key={sid}>
              <input type="checkbox" checked={scope.includes(sid)}
                onChange={e => setScope(e.target.checked ? [...scope, sid] : scope.filter(x => x !== sid))} />
              {label(s)}
            </label>;
          })}
        </div>
      </fieldset>
      {!!unknown.length && <Notice tone="warn" action={<Button onClick={() => setScope(scope.filter(x => labels.has(x)))}>移出白名单</Button>}>
        以下 SID 不在当前清单中，请核实后处理。{unknown.join("、")}
      </Notice>}
      <p>不勾选则禁止写入。保存会将主机领星广告设为逐项人工确认，并关闭免复核。</p>
      {invalid && <Notice tone="warn">请输入大于零的目标百分比，或清空手动目标。</Notice>}
      {error && <Notice tone="bad">{error}</Notice>}
      <div className="auto-set-foot">
        <Button kind="primary" size="sm" onClick={() => void save()}
                disabled={busy || invalidFloor || !!invalid || invalidRow >= 0 || invalidWindow || !!unknown.length || !Object.keys(changes).length}>保存广告设置</Button>
      </div>
    </section>
  );
}
