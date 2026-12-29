import { Link } from "react-router-dom";
import { Button, Select } from "../../components/ds";
import type { BusinessDetails, BusinessPlan, ReadKind } from "../../api/schedules";
import { usePersonalStores } from "./usePersonalStores";

export const reportOptions: { value: ReadKind; label: string }[] = [
  { value: "overview", label: "经营概览" },
  { value: "profit", label: "店铺毛利" },
  { value: "inventory", label: "库存预警" },
  { value: "ads", label: "广告巡检" },
  { value: "promotions", label: "促销提醒" },
];

export function windowLabel(kind: BusinessPlan["kind"], days: number) {
  switch (kind) {
    case "inventory": return "当前快照";
    case "promotions": return `未来 ${days} 天`;
    default: return `最近 ${days} 个完整业务日`;
  }
}

export function describePlan(plan: BusinessDetails) {
  return [plan.label, plan.store, plan.market, "SID " + plan.sid, windowLabel(plan.kind, plan.days),
    plan.kind === "overview" || plan.kind === "sync" ? plan.currency : ""].filter(Boolean).join(" · ");
}

export function StoreScope({ plan, onChange }: {
  plan: BusinessPlan; onChange: (v: BusinessPlan) => void;
}) {
  const { busy, configured, stores, error, verify, status } = usePersonalStores();
  const chosen = stores.find(s => s.sid === plan.sid);
  const bi = plan.kind === "sync" || plan.kind === "overview";
  return <div className="schx-field">
    <div className="schx-row">
      {stores.length > 0 && <div className="schx-field">
        <span>店铺与站点</span>
        <Select<number> value={chosen?.sid || 0} onChange={sid => onChange({ ...plan, sid })}
          options={[{ value: 0, label: "请选择已核验店铺", disabled: true },
            ...stores.map(s => ({ value: s.sid, label: s.name + " · " + s.country, sub: "SID " + s.sid }))]} />
      </div>}
      {plan.kind !== "inventory" && <div className="schx-field">
        <span>日期范围</span>
        <Select<number> value={plan.days} onChange={days => onChange({ ...plan, days })}
          options={Array.from({ length: 7 }, (_, i) => ({ value: i + 1, label: windowLabel(plan.kind, i + 1) }))} />
      </div>}
      {busy ? <span>核对店铺中…</span> : configured ?
        <Button onClick={() => { onChange({ ...plan, sid: 0 }); void verify(); }}>重新核验</Button> :
        <Link className="dsx-btn secondary sm" to="/bi">个人领星连接</Link>}
    </div>
    {!busy && (error ? <span>{error}</span> : chosen && <span>
      {chosen.tz}{bi && ` · ${status?.currency}`}
      {plan.kind === "sync" && " · 每次重新读取所选日期，核对成功后更新本账号数据仓，失败保留原记录。"}
      {plan.kind === "overview" && " · 只汇总已完整同步的经营数据。"}
      {plan.kind === "inventory" && " · 核对 FBA 断货和低库存，预警线为 21 天。"}
    </span>)}
  </div>;
}
