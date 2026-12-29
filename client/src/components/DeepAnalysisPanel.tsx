import { useState } from "react";
import { useAuth } from "../App";
import { useNavigate } from "react-router-dom";
import { reportDraftUrl } from "../api/personalChat";

export type DeepAnalysisType = {
  id: string;
  icon: string;
  label: string;
  promptFn: (query: string, marketplace: string, report: string) => string;
};

export default function DeepAnalysisPanel({
  types,
  query,
  marketplace,
  report,
}: {
  types: readonly DeepAnalysisType[];
  query: string;
  marketplace: string;
  report: string;
  /** filename slug for the report doc; defaults to `query`. */
  slug?: string;
}) {
  const navigate = useNavigate();
  const { permissions } = useAuth();
  const [selectedType, setSelectedType] = useState<string>(types[0]?.id ?? "");
  const [err, setErr] = useState("");
  if (!permissions.includes("chat") || !types.length) return null;

  const handleStart = () => {
    try {
      const typeConf = types.find((t) => t.id === selectedType) ?? types[0];
      navigate(reportDraftUrl(typeConf.promptFn(query, marketplace, report)));
    } catch {
      setErr("无法创建报告草稿，请检查浏览器存储设置。");
    }
  };

  return (
    <div className="market-deep-panel">
      <div className="market-deep-hd">
        <span className="market-deep-title">深入分析</span>
        <span className="market-deep-sub">将报告带入任务台，确认后再发送</span>
      </div>
      <div className="market-deep-body">
        {/* Analysis type selector */}
        <div className="market-deep-types">
          {types.map((t) => (
            <button
              key={t.id}
              className={"market-deep-type" + (selectedType === t.id ? " active" : "")}
              onClick={() => setSelectedType(t.id)}
            >
              <span className="market-deep-type-icon">{t.icon}</span>
              {t.label}
            </button>
          ))}
        </div>

        <div className="market-deep-actions">
          <button className="market-deep-start-btn" onClick={handleStart}>带入任务台</button>
        </div>
        {err && <div className="market-deep-err">{err}</div>}
      </div>
    </div>
  );
}
