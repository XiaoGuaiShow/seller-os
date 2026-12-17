import { useEffect, useRef, useState } from "react";
import type { InsightJobMeta } from "../../api/insight";
import type { HistoryEntry as MarketEntry } from "../../api/market";
import type { HistoryEntry as PlaybookEntry } from "../../api/playbook";
import type { ReportRequests } from "../../api/reportStream";
import Icon from "../../components/Icon";
import { dataSourceMeta, type DataSourceId } from "../../lib/dataSource";
import { currencyOf, FLAG_URL, MARKETPLACES } from "../../lib/marketplaces";
import {
  extractCsvBlock, MarkdownReport, markdownToCsv, markdownToHtmlPage, marketReportHtml, relativeTime, triggerDownload,
} from "../../lib/reportFormat";
import type { useReportStream } from "./ReportStream";

type ResultProps = { query: string; marketplace: string } & (
  | { stream: ReturnType<typeof useReportStream<"market">>; price?: never }
  | { stream: ReturnType<typeof useReportStream<"playbook">>; price: string }
);

export function ReportResult({ stream, query, marketplace, price }: ResultProps) {
  const { kind, phase, provider, actualSourceLabel, report, reportRef, elapsedS } = stream;
  const [copyLabel, setCopyLabel] = useState("复制");
  const [open, setOpen] = useState(false);
  const menu = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    const closeOutside = (e: MouseEvent) => {
      if (menu.current && !menu.current.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", closeOutside);
    return () => document.removeEventListener("mousedown", closeOutside);
  }, [open]);

  if (!report && phase !== "synthesizing") return null;
  const playbook = kind === "playbook";
  const targetPrice = playbook ? `${price} ${currencyOf(marketplace)}` : "";
  // 只有手册优先导出广告批量表。菜单打开时才扫描，正文流式更新时标签与下载保持一致。
  const ads = playbook && open ? extractCsvBlock(report) : "";
  const labels = {
    md: playbook ? "手册原文" : "Markdown 原文",
    csv: ads ? "广告批量表" : "表格数据",
    html: playbook ? "网页手册" : "网页报告",
  };

  function copy() {
    navigator.clipboard.writeText(report).then(() => {
      setCopyLabel("已复制");
      setTimeout(() => setCopyLabel("复制"), 2000);
    }).catch(() => {});
  }

  function download(ext: keyof typeof labels) {
    const stem = `${kind}-${(query.trim() || "report").replace(/\s+/g, "-")}-${marketplace}`;
    if (ext === "md") {
      triggerDownload(report, `${stem}.md`, "text/markdown");
    } else if (ext === "csv") {
      triggerDownload(ads || markdownToCsv(report), `${stem}${playbook ? "-ads" : ""}.csv`, "text/csv;charset=utf-8");
    } else {
      const html = playbook
        ? markdownToHtmlPage(report, {
            title: `亚马逊打法手册：${query} (${marketplace})`,
            icon: "◎",
            meta: [
              `🛠 ${query}`, `🌍 ${marketplace}`, `📊 ${actualSourceLabel}`, `💲 目标价 ${targetPrice}`,
              ...(provider ? [`🤖 ${provider}`] : []),
              ...(elapsedS !== null ? [`⏱ ${elapsedS}s`] : []),
            ],
          })
        : marketReportHtml(report, query, marketplace, provider, elapsedS, actualSourceLabel);
      triggerDownload(html, `${stem}.html`, "text/html;charset=utf-8");
    }
    setOpen(false);
  }

  return (
    <div className="market-report-wrap wb-enter">
      <div className="market-report-toolbar">
        <span className="market-report-meta">
          {phase === "done" && elapsedS !== null
            ? `数据：${actualSourceLabel} · AI：${provider} · ${elapsedS}s · ${query}${playbook ? " · " + targetPrice : ""}`
            : phase === "synthesizing" ? `${provider || "AI"} 生成中…` : ""}
        </span>
        {report && (
          <div className="market-report-actions">
            <button onClick={copy} className="market-btn market-btn-copy">{copyLabel}</button>
            <div className="market-dl-wrap" ref={menu}>
              <button className="market-btn market-btn-copy market-btn-dl" onClick={() => setOpen((o) => !o)}>
                下载<span className="market-dl-arrow"><Icon name={open ? "chev-up" : "chev-down"} size={14} /></span>
              </button>
              {open && (
                <div className="market-dl-menu">
                  {(["md", "csv", "html"] as const).map((ext) => (
                    <button key={ext} className="market-dl-item" onClick={() => download(ext)}>
                      <span className={`market-dl-ext ${ext}`}>.{ext}</span>
                      <span className="market-dl-label">{labels[ext]}</span>
                    </button>
                  ))}
                </div>
              )}
            </div>
          </div>
        )}
      </div>
      <div ref={reportRef} className="market-report-body">
        {!report ? (
          <div aria-busy="true" aria-live="polite">
            {["lg", "md", "lg", "sm", "md", "lg"].map((size, i) => (
              <div key={i} className={`skeleton line ${size}`} />
            ))}
          </div>
        ) : (
          <>
            <MarkdownReport text={report} />
            {phase === "synthesizing" && <span className="cursor-blink">▋</span>}
          </>
        )}
      </div>
    </div>
  );
}

export function isLiveJob(job: InsightJobMeta) {
  return job.status === "queued" || job.status === "running";
}

// 直接返回卡片数组，让 ReportHistory 能按实际条数折叠。两类记录的打开、删除仍由各页处理。
export function reportHistoryItems<T extends MarketEntry | PlaybookEntry>({
  kind, jobId, jobs, entries, openJob, openEntry, deleteJob, deleteEntry,
}: {
  kind: keyof ReportRequests;
  jobId: string | null;
  jobs: InsightJobMeta[];
  entries: T[];
  openJob: (job: InsightJobMeta) => void;
  openEntry: (entry: T) => void;
  deleteJob: (id: string) => void;
  deleteEntry: (id: string) => void;
}) {
  const playbook = kind === "playbook";
  const tasks = jobs.map((job) => {
    const p = job.params as {
      mode?: string; query?: string; keyword?: string; asin?: string; site?: string; price?: number | null;
    };
    const asin = playbook ? p.mode === "asin" : job.kind === "market_asin";
    const live = isLiveJob(job);
    const status = live ? "生成中" : job.status === "done" ? (job.verdict?.label || "已完成")
      : job.status === "failed" ? "失败" : "已停止";
    return {
      key: "j" + job.id, ts: new Date(job.created_at).getTime(), active: job.id === jobId,
      mode: asin ? "asin" : "keyword", query: playbook ? p.query : p.asin || p.keyword,
      site: p.site, flag: p.site || "US",
      open: () => openJob(job),
      remove: live ? null : () => deleteJob(job.id),
      details: (
        <>
          {playbook && p.price != null && <span>{p.price} {currencyOf(p.site || "US")}</span>}
          <span>{status}</span>
          {job.spent > 0 && <span>{job.spent} 点</span>}
        </>
      ),
    };
  });
  const saved = entries.map((entry) => {
    const site = entry.marketplace;
    const source = (entry.data_source || "sorftime") as DataSourceId;
    return {
      key: entry.id, ts: entry.ts, active: false,
      mode: entry.mode, query: entry.query, site,
      flag: MARKETPLACES.find((m) => m.code === site)?.code || "US",
      open: () => openEntry(entry),
      remove: () => deleteEntry(entry.id),
      details: (
        <>
          {playbook && "price" in entry && entry.price && <span>{entry.price} {currencyOf(site)}</span>}
          {entry.provider && <span>{entry.provider}</span>}
          <span>数据：{dataSourceMeta(source, kind).name}</span>
          {!playbook && entry.elapsed_s > 0 && <span>{entry.elapsed_s}s</span>}
        </>
      ),
    };
  });

  const rows = [...tasks, ...saved].sort((a, b) => b.ts - a.ts);
  return rows.map(({ key, active, open, remove, mode, query, site, flag, details, ts }) => (
    <div key={key} className={"market-history-item" + (active ? " is-on" : "")} onClick={open}>
      <div className="market-history-item-top">
        <span className={"market-history-mode " + mode}>{mode === "keyword" ? "词" : "ASIN"}</span>
        <span className="market-history-item-query" title={query}>{query}</span>
        {remove && (
          <button className="market-history-item-del" title="删除" aria-label="删除"
                  onClick={(e) => { e.stopPropagation(); remove(); }}>
            <Icon name="x" size={13} />
          </button>
        )}
      </div>
      <div className="market-history-item-meta">
        <span><img src={FLAG_URL(flag)} alt="" style={{ width: 16, height: 12, verticalAlign: "middle" }} /> {site}</span>
        {details}
        <span className="market-history-item-time">{relativeTime(ts)}</span>
      </div>
    </div>
  ));
}
