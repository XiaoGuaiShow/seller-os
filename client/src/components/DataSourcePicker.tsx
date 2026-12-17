import Icon from "./Icon";
import { usePicker } from "./ds";
import { useDataSources, dataSourceMeta, type DataSourceId, type DataSourceSurface } from "../lib/dataSource";
import { ALL_SOURCES_LABEL } from "../lib/sourceScope";
import type { InsightChoice } from "../api/insight";

// Shared market-data source dropdown for 首页 / 市场调研 / 打法推荐.
// Availability is evaluated per surface so a source can never appear active on
// a page whose backend would silently use a different provider.
export default function DataSourcePicker({
  value,
  onChange,
  disabled,
  surface = "market",
  all,
}: {
  value: DataSourceId;
  onChange: (id: DataSourceId) => void;
  disabled?: boolean;
  surface?: DataSourceSurface;
  /** 第一项「全部已接的」（lib/sourceScope，ADR-0072）。不给 = 没有这一项（市场看板） */
  all?: { on: boolean; choice: InsightChoice; onPick: () => void };
}) {
  const { ref, open, toggleOpen, close } = usePicker();
  const sources = useDataSources();
  const cur = dataSourceMeta(value, surface);

  return (
    <div className="dsx-pop-wrap" ref={ref}>
      <button type="button" className={"dsx-picker" + (open ? " open" : "")} disabled={disabled}
              onClick={toggleOpen} aria-expanded={open} aria-haspopup="listbox" title="选择数据源">
        <Icon name="report" size={15} />
        <span className="dsx-picker-label"><span className="dsx-picker-cap">数据源</span>{all?.on ? ALL_SOURCES_LABEL : cur.name}</span>
        <Icon name="chev-down" size={14} className="dsx-picker-chev" />
      </button>
      {open && (
        <div className="dsx-pop dsx-menu" role="listbox">
          {all && (
            <button type="button" role="option" aria-selected={all.on} className={"dsx-menu-item" + (all.on ? " on" : "")}
                    disabled={!all.choice.ready} onClick={() => { all.onPick(); close(); }}>
              <span className="dsx-menu-text">
                {all.choice.label}
                {(all.choice.ready ? all.choice.sub : all.choice.note) && <small>{all.choice.ready ? all.choice.sub : all.choice.note}</small>}
              </span>
              {all.on && <Icon name="step-ok" size={14} />}
            </button>
          )}
          {sources.map((source) => {
            const s = dataSourceMeta(source.id, surface);
            const sel = value === s.id && !all?.on;
            return (
              <button key={s.id} type="button" role="option" aria-selected={sel}
                      className={"dsx-menu-item" + (sel ? " on" : "")}
                      disabled={!s.ready}
                      onClick={() => { onChange(s.id); close(); }}>
                <span className="dsx-menu-text">
                  {s.name}
                  {!s.ready && <small>{s.note || "当前页面暂不支持"}</small>}
                </span>
                {sel && <Icon name="step-ok" size={14} />}
              </button>
            );
          })}
        </div>
      )}
    </div>
  );
}
