import type { AccountsState } from "./useAccounts";
import type { QuotaState } from "./useQuota";

/** 两个缓存独立恢复。只合并连接中断提示，保留各自的业务错误。 */
export default function QuotaReadNotice({ quota, accounts }: { quota: QuotaState; accounts: AccountsState }) {
  const sources = [
    { label: "额度", view: quota.view, readError: quota.readError },
    { label: "账号", view: accounts.view, readError: accounts.readError },
  ];
  const interrupted = sources.filter(s => s.readError === "network");
  const names = interrupted.map(s => s.label).join("和");
  const cached = interrupted.filter(s => s.view).map(s => s.label).join("和");
  return (
    <>
      {interrupted.length > 0 && (
        <div className="qp-alert" role="status">
          {names}数据暂时无法{cached ? "更新" : "加载"}。
          {cached && `当前显示上次的${cached === names ? "" : cached}数据。`}稍后自动重试。
        </div>
      )}
      {sources.map(({ label, readError }) => readError && readError !== "network" && (
        <div className="qp-alert" role="alert" key={label}>{label}读取失败，{readError.message}</div>
      ))}
    </>
  );
}
