import { useId, useRef, useState } from "react";
import { X } from "lucide-react";
import { fetchProcurementTrace, type TraceReply, type Supply } from "../../../api/inventorySupply";
import { Button, Card, Notice, Select } from "../../../components/ds";
import { fmtNum, fmtWhen } from "../../../components/insights/ui";
import { errText } from "../../../lib/errText";
import "./procurementTrace.css";

export default function ProcurementTrace({ supply, store, close }: {
  supply: Supply; store: string; close: () => void;
}) {
  const [sid, setSid] = useState(store in supply.stores ? store : "");
  const [number, setNumber] = useState("");
  const [result, setResult] = useState<TraceReply>();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const seq = useRef(0);
  const choices = useId();
  const orders = supply.sources.orders;
  const rows = orders.rows.filter(row => String(row.sid) === sid);
  const lines = rows.filter(row => row.order === result?.procurement_order_no);
  const valid = /^[A-Za-z0-9][A-Za-z0-9._/-]{1,99}$/.test(number.trim());

  function clear() {
    seq.current++;
    setBusy(false);
    setResult(undefined);
    setError("");
  }

  async function query() {
    if (!sid || !valid || busy) return;
    clear();
    const id = seq.current;
    setBusy(true);
    try {
      const trace = await fetchProcurementTrace(Number(sid), number.trim(), supply.scope);
      if (id === seq.current) setResult(trace);
    } catch (e) {
      if (id === seq.current) setError(errText(e, "查询失败，请核对 Suite 连接与店铺授权"));
    } finally {
      if (id === seq.current) setBusy(false);
    }
  }

  return <Card title="采购单发货追踪" className="inv-trace"
    actions={<Button kind="ghost" onClick={close} aria-label="关闭发货追踪"><X size={16} /></Button>}>
    <form onSubmit={e => { e.preventDefault(); void query(); }}>
      <Select<string> icon="store" value={sid} onChange={value => { clear(); setSid(value); setNumber(""); }}
        options={[{ value: "", label: "选择店铺" },
          ...Object.entries(supply.stores).map(([value, label]) => ({ value, label }))]} />
      <input className="dsx-input" aria-label="完整采购单号" placeholder="选择或输入完整采购单号"
        list={choices} value={number} disabled={!sid} maxLength={100}
        onChange={e => { clear(); setNumber(e.target.value); }} />
      <datalist id={choices}>{[...new Set(rows.map(row => row.order))].map(no => <option key={no} value={no} />)}</datalist>
      <Button type="submit" kind="primary" disabled={!sid || !valid || busy}>{busy ? "查询中…" : "查发货与物流"}</Button>
    </form>
    {number && !valid && <Notice tone="warn">请输入一张完整的采购单号。</Notice>}
    {error && <Notice tone="bad">{error}</Notice>}
    {result && <div aria-live="polite" className="inv-trace-result">
      <strong>{supply.stores[sid]} · {result.procurement_order_no}</strong>
      {lines.length > 0 && <div>
        <small>领星待到货明细 · {orders.stale ? "缓存待核" : "更新于"} {fmtWhen(orders.synced_at)}</small>
        {lines.map(row => <div key={row.line}>{row.sku} · 订购 {fmtNum(row.ordered)} · 已入库 {fmtNum(row.received)} · 未交 {fmtNum(row.pending)}</div>)}
      </div>}
      <Notice tone={result.status === "review_required" ? "warn" : undefined}>
        {result.status === "review_required" && "待核 · "}{result.summary} {result.warnings.join(" ")}
      </Notice>
      <div className="inv-trace-grid">{result.sections.map((item, index) =>
        <article key={index}><strong>{item.title}</strong>
          {item.lines.map((line, n) => <div key={n}>{line}</div>)}
        </article>)}</div>
      <small>Suite 查询于 {fmtWhen(result.queried_at)} · 请求编号 {result.request_id}</small>
    </div>}
  </Card>;
}
