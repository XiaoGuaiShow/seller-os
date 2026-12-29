import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { accountLocal } from "../../../lib/accountStorage";
import { fetchProfit, type ProfitResult } from "../../../api/insights";
import { errText } from "../../../lib/errText";
import { FailedStores, fmtWhen, fmtMoney, fmtPct } from "../../../components/insights/ui";
import { Button, Card, EmptyState, Notice, Pill, ProductCell, Segmented, Skeleton, TableScroll } from "../../../components/ds";
import Flag from "../../../components/Flag";

/**
 * 我的店铺 · 利润。
 *
 * 毛利用领星利润报表的口径（它那边按配好的成本、佣金、FBA 费算），这里不重算。
 * **金额永远按店铺自己的币种显示，不跨币种相加** —— 所以顶部是逐店的小卡片，
 * 而不是一个「总利润」。
 */

type Days = "1" | "3" | "7";
type Filter = "all" | "losing";

function period(start?: string, end?: string) {
  return start && end ? (start === end ? start : start + " 至 " + end) : "";
}

export default function ProfitBoard() {
  const [days, setDays] = useState<Days>(() => (accountLocal.getItem("seller-os.profit.days") as Days) || "7");
  const [data, setData] = useState<ProfitResult | null>(null);
  const [loading, setLoading] = useState(true);
  const [err, setErr] = useState("");
  const [filter, setFilter] = useState<Filter>("all");
  const [store, setStore] = useState("");
  const seq = useRef(0);

  const load = useCallback(async (force = false) => {
    const my = ++seq.current;
    setLoading(true);
    setData(null);
    setFilter("all");
    setErr("");
    try {
      const d = await fetchProfit({ days: Number(days), force });
      if (my === seq.current) {
        setData(d);
        setStore((prev) => d.stores.some((s) => !s.error && String(s.sid) === prev) ? prev : "");
      }
    } catch (e) {
      if (my === seq.current) setErr(errText(e, "读取利润失败"));
    } finally {
      if (my === seq.current) setLoading(false);
    }
  }, [days]);

  useEffect(() => { accountLocal.setItem("seller-os.profit.days", days); void load(false); }, [days, load]);

  const incomplete = data?.summary.losing === null;
  const rows = useMemo(() => (data?.rows || []).filter((r) =>
    (incomplete || filter === "all" || (r.profit ?? 0) < 0) && (!store || String(r.sid) === store)), [data, filter, store, incomplete]);
  const stores = (data?.stores || []).filter((x) => !x.error);
  const failed = (data?.stores || []).filter((x) => x.error);
  const conflict = rows.some((r) => r.margin_conflict) || stores.some((s) => s.margin_conflict);

  const selStore = stores.find((x) => String(x.sid) === store);
  return (
    <div className="dsx-stack">
      <div className="ads-toolbar">
        <div className="dsx-toolbar-start">
          <Segmented<Days> value={days} onChange={setDays} options={[
            { value: "1", label: "昨天" }, { value: "3", label: "近 3 天" }, { value: "7", label: "近 7 天" },
          ]} />
          {data?.window && <span className="ads-asof">{data.window}</span>}
        </div>
        <div className="dsx-toolbar-end">
          <Button icon="regenerate" onClick={() => void load(true)} disabled={loading}>{loading ? "读取中…" : "刷新"}</Button>
        </div>
      </div>

      {data?.stale && <Notice tone="warn">{data.stale}</Notice>}
      {conflict && <Notice tone="warn">部分毛利率与报表金额不符，已标为待核。</Notice>}
      {err && <Notice tone="bad">{err}</Notice>}

      {loading && !data ? <Card><Skeleton rows={4} height={20} /></Card> : data && (
        <>
          {stores.length > 0 && (
            <div className="pf-stores">
              {stores.map((x) => {
                const on = store === String(x.sid);
                const source = x.source === "products" ? "商品汇总" : x.source === "missing" ? "暂无合计" : "店铺报表";
                return (
                  <button key={x.sid} className={"dsx-card pf-store" + (on ? " on" : "")}
                          onClick={() => setStore(on ? "" : String(x.sid))}
                          aria-pressed={on} title={on ? "再点一次看全部店铺" : "只看这家店"}>
                    <span className="pf-store-hd">
                      <Flag code={[x.country as string | undefined, x.marketplace as string | undefined, x.store]} />
                      <span className="pf-store-name">{x.store}</span>
                      {(x.losing || 0) > 0 && <Pill tone="bad">{x.losing} 个亏钱</Pill>}
                    </span>
                    <span className="pf-store-cap">{source} · 毛利（{x.currency}）</span>
                    <span className={"pf-store-v dsx-num" + ((x.profit ?? 0) < 0 ? " neg" : "")}>{fmtMoney(x.profit, x.currency)}</span>
                    <span className="pf-store-sub">
                      <span>销售 <b className="dsx-num">{fmtMoney(x.sales, x.currency)}</b></span>
                      <span>毛利率 <b className="dsx-num">{x.margin_conflict ? "待核" : fmtPct(x.margin, x.currency === "USD" ? 2 : 1)}</b></span>
                    </span>
                    <span className="pf-store-cap">{period(x.start, x.end)}</span>
                    {x.store_gap && <span className="pf-store-cap">店铺报表 · {x.store_gap}</span>}
                    {x.detail_gap && <span className="pf-store-cap">商品明细 · {x.detail_gap}{x.detail_synced_at ? " · " + fmtWhen(x.detail_synced_at) : ""}</span>}
                  </button>
                );
              })}
            </div>
          )}

          <Card flush title={selStore ? `${selStore.store} 的 ASIN` : "ASIN 毛利"}
                desc="来自领星 ASIN 利润报表。广告费保留原符号，未从毛利中再次扣除。"
                actions={
                  <>
                    {store && <Button size="sm" kind="ghost" onClick={() => setStore("")}>看全部店铺</Button>}
                    {!incomplete && <Segmented<Filter> size="sm" value={filter} onChange={setFilter} options={[
                      { value: "all", label: "全部", count: data.summary.asins },
                      { value: "losing", label: "在亏钱的", count: data.summary.losing ?? undefined },
                    ]} />}
                  </>
                }>
            {incomplete && <Notice tone="warn">商品明细不完整，仅展示已核实的记录，暂停整体排名和亏损计数。</Notice>}
            {rows.length === 0 ? (
              incomplete ? <EmptyState compact icon="wallet" title="所选范围暂无可核实的商品记录" /> :
              data.summary.asins === 0
                ? <EmptyState icon="wallet" title="这个期间没有商品利润记录" />
                : <EmptyState compact icon="step-ok" title={filter === "losing" ? "没有亏钱的 ASIN" : "没有符合条件的 ASIN"} />
            ) : (
              <TableScroll>
                <table className="dsx-table">
                  <thead>
                    <tr>
                      <th>ASIN</th><th>店铺</th>
                      <th className="num">销售额</th><th className="num">广告费原值</th>
                      <th className="num">报表毛利</th><th className="num">毛利率</th>
                    </tr>
                  </thead>
                  <tbody>
                    {rows.slice(0, 500).map((r) => (
                      <tr key={`${r.sid}:${r.asin}`}>
                        <td><ProductCell title={r.asin} to={`/asin/${encodeURIComponent(r.asin)}`} size={32} /></td>
                        <td className="muted">{r.store} · {r.currency}{r.partial && "（部分）"}</td>
                        <td className="num">{fmtMoney(r.sales, r.currency)}</td>
                        <td className="num">{fmtMoney(r.ads_cost, r.currency)}</td>
                        <td className={"num" + ((r.profit ?? 0) < 0 ? " neg" : "")}><b>{fmtMoney(r.profit, r.currency)}</b></td>
                        <td className={"num" + ((r.margin ?? 0) < 0 ? " neg" : "")}>{r.margin_conflict ? "待核" : fmtPct(r.margin, r.currency === "USD" ? 2 : 1)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
                {rows.length > 500 && <div className="dsx-table-foot"><span>只显示前 500 条</span></div>}
              </TableScroll>
            )}
          </Card>
          <FailedStores stores={failed} />
        </>
      )}
    </div>
  );
}
