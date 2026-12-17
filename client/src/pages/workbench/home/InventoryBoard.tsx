import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { fetchInventory, type InventoryResult, type InventoryRow, type InventoryStatus } from "../../../api/insights";
import { errText } from "../../../lib/errText";
import { FailedStores, fmtMoney, fmtNum, fmtWhen } from "../../../components/insights/ui";
import Icon from "../../../components/Icon";
import { Button, Card, EmptyState, FilterTiles, Meter, Notice, Pill, ProductCell, Select, Skeleton } from "../../../components/ds";

/**
 * 我的店铺 · 库存。
 *
 * 一句话：**哪些 SKU 快断了、该补多少、哪些压着在交仓储费。**
 * FBA 覆盖缺口是估算（日均 = 可售 ÷ 亚马逊给的可售天数），表头悬浮提示里写明算法；
 * 推不出日均的 SKU 不给建议，宁缺毋滥。
 */

type Filter = "all" | InventoryStatus | "restock";

const STATUS_ZH: Record<InventoryStatus, string> = { out: "当前无可售库存", low: "快断货", excess: "冗余", ok: "正常", unknown: "待核" };
const TARGET_KEY = "seller-os.inventory.target-days";
const WARN_KEY = "seller-os.inventory.warn-days";

function readInt(key: string, dflt: number): number {
  const v = Number(localStorage.getItem(key));
  return Number.isFinite(v) && v > 0 ? v : dflt;
}

export default function InventoryBoard() {
  const [data, setData] = useState<InventoryResult | null>(null);
  const [loading, setLoading] = useState(true);
  const [err, setErr] = useState("");
  const [filter, setFilter] = useState<Filter>("all");
  const [store, setStore] = useState<string>("");
  const [q, setQ] = useState(() => new URLSearchParams(window.location.search).get("q") || "");
  const [showDormant, setShowDormant] = useState(false);
  const [targetDays, setTargetDays] = useState(() => readInt(TARGET_KEY, 60));
  const [warnDays, setWarnDays] = useState(() => readInt(WARN_KEY, 21));
  const seq = useRef(0);

  // 事件驱动 + 序号防串：参数连改几次时，只认最后一次请求的结果。
  const load = useCallback(async (force = false) => {
    const my = ++seq.current;
    setLoading(true);
    setData(null);
    setErr("");
    try {
      const d = await fetchInventory({ targetDays, warnDays, force });
      if (my === seq.current) setData(d);
    } catch (e) {
      if (my === seq.current) setErr(errText(e, "读取库存失败"));
    } finally {
      if (my === seq.current) setLoading(false);
    }
  }, [targetDays, warnDays]);

  useEffect(() => { void load(false); }, [load]);

  const commitDays = (kind: "target" | "warn", raw: string) => {
    const n = Math.round(Number(raw));
    if (!Number.isFinite(n) || n <= 0) return;
    if (kind === "target") { setTargetDays(n); localStorage.setItem(TARGET_KEY, String(n)); }
    else { setWarnDays(n); localStorage.setItem(WARN_KEY, String(n)); }
  };

  const rows = useMemo(() => {
    const all = data?.rows || [];
    const needle = q.trim().toLowerCase();
    return all.filter((r) => {
      if (r.dormant && !showDormant) return false;
      if (store && String(r.sid) !== store) return false;
      if (filter === "restock" ? !r.restock : filter !== "all" && r.status !== filter) return false;
      if (needle && !`${r.asin} ${r.msku} ${r.name}`.toLowerCase().includes(needle)) return false;
      return true;
    });
  }, [data, filter, store, q, showDormant]);

  const s = data?.summary;
  const stores = (data?.stores || []).filter((x) => !x.error);
  const failedStores = (data?.stores || []).filter((x) => x.error);

  const pending = data?.rows.some(r => !r.dormant && r.restock == null) || !!data?.stale || failedStores.length > 0;
  const storage = stores.filter((x) => x.storage_next_month != null);
  return (
    <div className="dsx-stack">
      <div className="ads-toolbar">
        <div className="dsx-toolbar-start inv-params">
          <label title="从今天起的估算缺口，未加头程天数">
            从今天起覆盖
            <input className="dsx-input" type="number" min={7} max={365} defaultValue={targetDays}
                   onBlur={(e) => commitDays("target", e.target.value)}
                   onKeyDown={(e) => e.key === "Enter" && commitDays("target", (e.target as HTMLInputElement).value)} />
            天
          </label>
          <span className="dsx-vsep" />
          <label title="可撑天数低于这个值标为「快断货」">
            低于
            <input className="dsx-input" type="number" min={1} max={180} defaultValue={warnDays}
                   onBlur={(e) => commitDays("warn", e.target.value)}
                   onKeyDown={(e) => e.key === "Enter" && commitDays("warn", (e.target as HTMLInputElement).value)} />
            天预警
          </label>
        </div>
        <div className="dsx-toolbar-end">
          {data?.synced_at && !data.stale && <span className="ads-asof">更新于 {fmtWhen(data.synced_at)}</span>}
          <Button icon="regenerate" onClick={() => void load(true)} disabled={loading}>{loading ? "读取中…" : "刷新"}</Button>
        </div>
      </div>

      {data?.stale && (
        <Notice tone="warn">
          库存不完整或使用了缓存，相关店铺暂停估算。{data.synced_at && <>数据时间 {fmtWhen(data.synced_at)}。</>}
          {data.stale}
        </Notice>
      )}
      {err && <Notice tone="bad">{err}</Notice>}

      {loading && !data ? <Card><Skeleton rows={4} height={20} /></Card> : data && (
        <>
          <FilterTiles<Filter> value={filter} onChange={(v) => setFilter(v === filter ? "all" : v)} items={[
            { key: "all", label: "库存 SKU", value: fmtNum(s?.skus) },
            { key: "out", label: "无可售库存", value: fmtNum(s?.out), tone: s?.out ? "bad" : undefined },
            { key: "low", label: "快断货", value: fmtNum(s?.low), tone: s?.low ? "warn" : undefined, hint: `可撑天数低于 ${data.params.warn_days} 天` },
            { key: "excess", label: "冗余 / 长库龄", value: fmtNum(s?.excess), tone: s?.excess ? "warn" : undefined },
            { key: "restock", label: "FBA 覆盖不足", value: pending && !s?.restock_skus ? "—" : fmtNum(s?.restock_skus), hint: `从今天起 ${data.params.target_days} 天${pending ? "，不含待核" : ""}`, tone: s?.restock_skus ? "brand" : undefined },
          ]} />

          <Card flush title={FILTER_TITLE[filter]}
                desc={<>
                  缺口只看 FBA 当前可售量，未计预留和在途。采购和发货请看「补货建议」。
                  {storage.length > 0 && <>下月预估仓储费 {storage.map((x, i) => <span key={x.sid}>{i > 0 && "，"}{x.store} <b className="dsx-num">{fmtMoney(x.storage_next_month as number, x.currency)}</b></span>)}</>}
                </>}
                actions={
                  <>
                    {stores.length > 1 && (
                      <Select<string> icon="store" value={store} onChange={setStore}
                        options={[{ value: "", label: "全部店铺" }, ...stores.map((x) => ({ value: String(x.sid), label: x.store }))]} />
                    )}
                    <span className="dsx-search">
                      <Icon name="search" size={14} />
                      <input className="dsx-input" placeholder="ASIN / SKU / 品名" value={q} onChange={(e) => setQ(e.target.value)} />
                    </span>
                  </>
                }>
            {rows.length === 0 ? (
              (s?.skus || 0) === 0 || (pending && filter === "restock")
                ? <EmptyState icon="package" title={pending ? "库存信息待核" : "暂无非零库存记录"}
                              desc={pending ? "现有数据不足以估算 FBA 覆盖缺口。" : "本次没有返回库存明细，或库存数量均为零。"} />
                : <EmptyState compact icon="step-ok" title={filter === "all" ? "没有符合条件的 SKU" : `没有「${FILTER_TITLE[filter]}」的 SKU`} />
            ) : (
              <div className="dsx-table-wrap">
                <table className="dsx-table inv-tbl">
                  <thead>
                    <tr>
                      <th>商品</th>
                      <th className="num">可售</th>
                      <th className="num">预留</th>
                      <th className="num" title="含处理中、已发出和接收中的货物">在途</th>
                      <th className="num">不可售</th>
                      <th className="num" title="可售量 ÷ 历史可售天数">估算日均</th>
                      <th title="只计算当前可售库存">可售预计撑</th>
                      <th className="num" title={`估算日均 × ${data.params.target_days} 天 − 可售量，最后向上取整`}>FBA 覆盖缺口</th>
                      <th>状态</th>
                    </tr>
                  </thead>
                  <tbody>
                    {rows.slice(0, 500).map((r) => <InvRow key={`${r.sid}:${r.msku}`} r={r} target={data.params.target_days} />)}
                  </tbody>
                </table>
              </div>
            )}
            {((s?.dormant || 0) > 0 || rows.length > 500) && (
              <div className="dsx-table-foot">
                <span>{rows.length > 500 ? "只显示前 500 条，用上面的筛选缩小范围。" : ""}</span>
                {(s?.dormant || 0) > 0 && (
                  <Button size="sm" kind="ghost" onClick={() => setShowDormant((v) => !v)}>
                    {showDormant ? "隐藏" : "显示"} {s?.dormant} 个库存全零的 SKU
                  </Button>
                )}
              </div>
            )}
          </Card>
          <FailedStores stores={failedStores} />
        </>
      )}
    </div>
  );
}

const FILTER_TITLE: Record<Filter, string> = { all: "全部 SKU", out: "无可售库存", low: "快断货", excess: "冗余 / 长库龄", ok: "正常", unknown: "待核", restock: "FBA 覆盖不足" };
const STATUS_TONE: Record<InventoryStatus, "bad" | "warn" | "good" | "neutral"> = { out: "bad", low: "warn", excess: "warn", ok: "good", unknown: "warn" };

/** 亚马逊库存健康报告里的「建议操作」原样是英文；认得的翻成中文，不认得的原样给。 */
const ACTION_ZH: [RegExp, string][] = [
  [/no action/i, "无需处理"],
  [/removal/i, "建议移除"],
  [/liquidat/i, "建议清算"],
  [/(reduce|lower).*price|price.*(reduce|lower)/i, "建议降价"],
  [/promotion|deal|coupon|outlet/i, "建议做促销"],
  [/restock|replenish|send inventory/i, "建议补货"],
  [/fix.*listing|listing.*(issue|fix)/i, "修复 Listing"],
];
function actionZh(a: string): string {
  for (const [re, zh] of ACTION_ZH) if (re.test(a)) return zh;
  return a;
}

function pendingReason(r: InventoryRow): string {
  if (r.dormant) return "—";
  if (r.fulfillable == null) return "可售待核";
  if (r.inbound) return "到货时间待核";
  if (r.reserved && !r.fulfillable) return "预留释放待核";
  if (r.inbound == null || r.reserved == null || r.unsellable == null) return "库存待核";
  return r.daily_sales == null ? "日均待核" : "数据待核";
}

function InvRow({ r, target }: { r: InventoryRow; target: number }) {
  const cover = r.cover_days;
  return (
    <tr className={r.dormant ? "inv-dim" : undefined}>
      <td><ProductCell image={r.image} title={r.name || r.msku} asin={r.asin} sub={`${r.msku} · ${r.store}`} /></td>
      <td className={"num" + (r.fulfillable === 0 ? " inv-zero" : "")}>{fmtNum(r.fulfillable)}</td>
      <td className="num">{fmtNum(r.reserved)}</td>
      <td className="num">{fmtNum(r.inbound)}</td>
      <td className="num">{fmtNum(r.unsellable)}</td>
      <td className="num">{r.daily_sales == null ? "—" : r.daily_sales === 0 ? "<0.01" : r.daily_sales.toFixed(2)}</td>
      <td className="inv-cover">
        {cover != null
          ? <Meter value={cover / Math.max(target, 1)} tone={r.status === "out" ? "bad" : r.status === "low" ? "warn" : "brand"} label={`${fmtNum(cover, 2)} 天`} />
          : <span className="muted">—</span>}
      </td>
      <td className="num">{r.restock ? <b className="inv-restock">{fmtNum(r.restock)}</b> : r.restock === 0 ? <span className="muted">够用</span> : <span className="muted">{pendingReason(r)}</span>}</td>
      <td>
        <div className="inv-status">
          <Pill tone={STATUS_TONE[r.status]} dot>{STATUS_ZH[r.status]}</Pill>
          {r.restock != null && r.recommended_action && <span className="inv-action" title={"亚马逊的建议：" + r.recommended_action}>{actionZh(r.recommended_action)}</span>}
        </div>
      </td>
    </tr>
  );
}
