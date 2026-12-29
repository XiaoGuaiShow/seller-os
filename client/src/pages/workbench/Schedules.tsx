/**
 * 定时任务 —— 对标 MyLevis 的「定时任务」/ WorkBuddy 的「自动化」。
 *
 * 一句话：**到点让 Agent 自己跑一轮，结果留在历史里等你看。**
 *
 * 界面上把一条安全底线说明白：无人值守时永远只读。Agent 会巡检、分析、把要改的
 * 东西列清楚，但不会真的动线上数据 —— 没人在屏幕前的时候，"自动批准写操作"
 * 是绝对不该有的东西。
 */
import { useCallback, useEffect, useState } from "react";
import { useAuth } from "../../App";
import { StoreScope, describePlan, reportOptions } from "./StoreScope";
import type { BusinessPlan } from "../../api/schedules";
import { ToastProvider, useToast } from "../../components/toast";
import { useConfirm } from "../../components/ConfirmDialog";
import { MarkdownReport } from "../../lib/reportFormat";
import {
  CRON_PRESETS,
  scheduleApi,
  type ScheduleScope,
  type ScheduleRun,
  type ScheduleTask,
} from "../../api/schedules";
import { ivyeaSkills, type IvyeaSkillInfo } from "../../api/ivyeaAgentAdmin";
import { errText } from "../../lib/errText";
import Icon from "../../components/Icon";
import {
  Button, Card, EmptyState, Notice, Pill, Select, Skeleton, Switch,
} from "../../components/ds";

const BLANK = { name: "", cron: "0 9 * * *", prompt: "", skill: "", enabled: true };

function fmt(ts: number): string {
  if (!ts) return "—";
  const d = new Date(ts * 1000);
  const p = (n: number) => String(n).padStart(2, "0");
  return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
}

function StatusPill({ status }: { status: string }) {
  if (status === "done") return <Pill tone="good" dot>成功</Pill>;
  if (status === "error") return <Pill tone="bad" dot>失败</Pill>;
  if (status === "stopped") return <Pill tone="warn">已停止</Pill>;
  if (status === "skipped") return <Pill tone="warn">已跳过</Pill>;
  if (status === "running") return <Pill tone="warn" dot>运行中</Pill>;
  return <Pill>{status}</Pill>;
}

function RunHistory({ taskId, scope }: { taskId: string; scope: ScheduleScope }) {
  const [runs, setRuns] = useState<ScheduleRun[] | null>(null);
  const [openRun, setOpenRun] = useState("");

  useEffect(() => {
    let alive = true;
    scheduleApi(scope).scheduleRuns(taskId).then((r) => alive && setRuns(r)).catch(() => alive && setRuns([]));
    return () => { alive = false; };
  }, [taskId, scope]);

  if (runs === null) return <div className="schx-runs"><Skeleton rows={2} /></div>;
  if (!runs.length) return <div className="schx-runs"><div className="schx-runs-none">还没有运行记录。可以点「立即运行」先试一次。</div></div>;

  return (
    <div className="schx-runs">
      <div className="schx-runs-hd">运行历史</div>
      {runs.map((r) => (
        <div key={r.id} className={"schx-run" + (openRun === r.id ? " open" : "")}>
          <button className="schx-run-head" onClick={() => setOpenRun(openRun === r.id ? "" : r.id)}>
            <StatusPill status={r.status} />
            <span className="schx-run-time dsx-num">{fmt(r.started)}</span>
            <Pill>{r.trigger === "manual" ? "手动" : "定时"}</Pill>
            <span className="schx-run-sum">
              {(r.error || r.output || "").replace(/[#*>`]/g, "").slice(0, 80)}
            </span>
            <Icon name={openRun === r.id ? "chev-up" : "chev-down"} size={14} />
          </button>
          {openRun === r.id && (
            <div className="schx-run-body">
              {r.error
                ? <Notice tone={r.status === "error" ? "bad" : "warn"}>{r.error}</Notice>
                : <MarkdownReport text={r.output || "（无输出）"} />}
            </div>
          )}
        </div>
      ))}
    </div>
  );
}

function TaskForm({
  initial, scope, skills, onCancel, onSaved,
}: {
  initial?: ScheduleTask;
  scope: ScheduleScope;
  skills: IvyeaSkillInfo[];
  onCancel: () => void;
  onSaved: () => void;
}) {
  const personal = scope === "personal";
  const store = useAuth().permissions.includes("store");
  const { patchSchedule, createSchedule } = scheduleApi(scope);
  const notify = useToast();
  const [form, setForm] = useState(() => initial
    ? { name: initial.name, cron: initial.cron, prompt: initial.prompt,
        skill: initial.skill, enabled: initial.enabled }
    : { ...BLANK });
  const [business, setBusiness] = useState<BusinessPlan | undefined>(() => {
    if (!initial?.business) return undefined;
    const { kind, sid, days } = initial.business;
    return { kind, sid, days };
  });
  const [saving, setSaving] = useState(false);
  const [preview, setPreview] = useState<
    { ok: boolean; next?: string[]; error?: string; timezone?: string } | null>(null);

  // cron 改一次就预览一次：让人在保存前就看清它到底什么时候跑，而不是等第二天。
  useEffect(() => {
    let alive = true;
    const t = window.setTimeout(() => {
      scheduleApi(scope).previewCron(form.cron).then((d) => alive && setPreview(d)).catch(() => void 0);
    }, 300);
    return () => { alive = false; window.clearTimeout(t); };
  }, [form.cron, scope]);

  const save = async () => {
    if (!form.name.trim() || (business ? !business.sid : !form.prompt.trim())) {
      notify("warn", business ? "请填写任务名并明确选择店铺" : "请填写任务名和任务内容");
      return;
    }
    setSaving(true);
    try {
      const { name, cron, prompt, enabled } = form;
      const payload = business ? { name, cron, business, enabled } : personal ? { name, cron, prompt, enabled } : form;
      if (initial) await patchSchedule(initial.id, payload);
      else await createSchedule(payload);
      notify("success", initial ? "已保存" : "定时任务已创建");
      onSaved();
    } catch (e: any) {
      notify("error", errText(e, "保存失败"));
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="schx-form">
      <label className="schx-field">
        <span>任务名</span>
        <input className="dsx-input" placeholder={personal ? "每周上新检查清单" : "例：每日广告巡检"}
               value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} />
      </label>

      {personal && store && (!initial || business) && <div className="schx-field">
        <span>任务类型</span>
        <Select<BusinessPlan["kind"] | "text"> value={business?.kind ?? "text"}
          options={[...(!initial ? [{ value: "text" as const, label: "生成文本" }] : []),
            { value: "sync", label: "同步经营数据" }, ...reportOptions]}
          onChange={kind => setBusiness(kind === "text" ? undefined :
            { kind, sid: business?.sid ?? 0, days: 1 })} />
      </div>}
      {business ? <StoreScope plan={business} onChange={setBusiness} /> : <label className="schx-field">
        <span>{personal ? "文本指令" : "让 Agent 做什么"}</span>
        <textarea className="dsx-input schx-prompt" rows={4}
                  placeholder={personal ? "请为本周的新品上架拟一份核对清单，包含文案、主图和包装。" :
                    "像跟人交代一样写，例：拉最近 7 天的广告数据，找出高花费零转化的搜索词，给出否词建议。"}
                  value={form.prompt} onChange={(e) => setForm({ ...form, prompt: e.target.value })} />
      </label>}

      <div className="schx-field">
        <span>什么时候跑</span>
        <div className="schx-presets">
          {CRON_PRESETS.map((p) => (
            <button key={p.cron} type="button" className={form.cron === p.cron ? "on" : ""}
                    onClick={() => setForm({ ...form, cron: p.cron })}>{p.label}</button>
          ))}
        </div>
        <div className="schx-cron">
          <input className="dsx-input dsx-num" placeholder="分 时 日 月 星期" aria-label="cron 表达式"
                 value={form.cron} onChange={(e) => setForm({ ...form, cron: e.target.value })} />
          <span className={"schx-preview" + (preview && !preview.ok ? " bad" : "")}>
            {preview === null ? "计算中…"
              : preview.ok
                ? <>接下来：<span className="dsx-num">{(preview.next || []).slice(0, 3).join("　")}</span>{preview.timezone ? `（${preview.timezone}）` : ""}</>
                : `cron 不对：${preview.error}`}
          </span>
        </div>
      </div>

      <div className="schx-row">
        {!personal && <label className="schx-field">
          <span>用哪个技能</span>
          <Select<string> value={form.skill} onChange={(v) => setForm({ ...form, skill: v })}
            options={[{ value: "", label: "自动选" }, ...skills.map((x) => ({ value: x.id, label: x.title || x.id }))]} />
        </label>}
        <label className="schx-switch">
          <Switch checked={form.enabled} onChange={(v) => setForm({ ...form, enabled: v })} />
          <span>保存后立刻启用</span>
        </label>
      </div>

      <div className="schx-form-foot">
        <Button onClick={onCancel}>取消</Button>
        <Button kind="primary" disabled={saving || (!!business && !business.sid) || (preview ? !preview.ok : false)}
                onClick={() => void save()}>{saving ? "保存中…" : "保存"}</Button>
      </div>
    </div>
  );
}

type ScheduleProps = {
  scope: ScheduleScope;
  taskId?: string;
  /** 不列出这些名字的任务（模板建的那些，由自动化页按环节展示）。 */
  exclude?: string[];
  onChanged?: () => void;
};

function SchedulesInner({ scope, taskId, exclude = [], onChanged }: ScheduleProps) {
  const personal = scope === "personal";
  const store = useAuth().permissions.includes("store");
  const { listSchedules, patchSchedule, deleteSchedule, runScheduleNow } = scheduleApi(scope);
  const notify = useToast();
  const confirm = useConfirm();
  const [tasks, setTasks] = useState<ScheduleTask[] | null>(null);
  const [skills, setSkills] = useState<IvyeaSkillInfo[]>([]);
  const [editing, setEditing] = useState<string>("");     // task id 或 "new"
  const [expanded, setExpanded] = useState(taskId || "");
  const [running, setRunning] = useState("");

  // 调度用的是**服务器**本地时区，不是浏览器的。不写出来，跨时区的人会按自己的
  // 钟去理解「每天 09:00」，然后发现报告在半夜到。
  const [tz, setTz] = useState("");

  const load = useCallback(async () => {
    try {
      const d = await listSchedules();
      setTasks((d.tasks || []).filter((t) => !exclude.includes(t.name)));
      onChanged?.();
      setTz(d.timezone || "");
    } catch (e: any) {
      setTasks([]);
      notify("error", errText(e, "读取定时任务失败"));
    }
    // exclude / onChanged 由父组件传常量，不随渲染变
  }, [notify, scope]);

  useEffect(() => { void load(); }, [load]);
  useEffect(() => {
    if (personal) return;
    ivyeaSkills().then((d) => setSkills(d.skills || [])).catch(() => void 0);
  }, [personal]);

  const toggle = async (t: ScheduleTask) => {
    try {
      await patchSchedule(t.id, { enabled: !t.enabled });
      await load();
    } catch (e: any) {
      notify("error", errText(e, "操作失败"));
    }
  };

  const remove = async (t: ScheduleTask) => {
    const ok = await confirm({
      title: `删除定时任务「${t.name}」？`,
      message: "运行历史会一并删除，且无法恢复。",
      danger: true,
    });
    if (!ok) return;
    try { await deleteSchedule(t.id); await load(); notify("success", "已删除"); }
    catch (e: any) { notify("error", errText(e, "删除失败")); }
  };

  const runNow = async (t: ScheduleTask) => {
    setRunning(t.id);
    if (expanded === t.id) setExpanded("");
    notify("info", `「${t.name}」已开始跑，完成后会出现在运行历史里。`);
    try {
      const run = await runScheduleNow(t.id);
      if (run.status === "done") notify("success", "执行完成");
      else notify(run.status === "error" ? "error" : "warn", run.error || run.output || "本次未完成，请查看运行历史");
      setExpanded(t.id);
      await load();
    } catch (e: any) {
      notify("error", errText(e, "触发失败"));
    } finally {
      setRunning("");
    }
  };

  return (
    <div className="schx dsx-enter schx-embedded">
      <div className={personal ? "schx-form-foot" : "schx-embed-bar"}>
        <span>{personal ? "店铺计划只读取本人授权的数据。生成文本会使用模型额度。" : "后台运行永远只读，改动会列成按钮等你点。"}{tz && `按服务器时区 ${tz} 触发。`}</span>
        {editing !== "new" && <Button kind="primary" size="sm" icon="plus" onClick={() => setEditing("new")}>新建任务</Button>}
      </div>

      {editing === "new" && (
        <Card title="新建定时任务" desc={personal ? "执行结果可在任务历史中查看" : "跑完的结果进收件箱"}>
          <TaskForm scope={scope} skills={skills} onCancel={() => setEditing("")}
                    onSaved={() => { setEditing(""); void load(); }} />
        </Card>
      )}

      <Card flush title={personal ? "我的任务" : "已有的"} desc={tasks && tasks.length ? `${tasks.filter((t) => t.enabled).length} 个在跑，共 ${tasks.length} 个` : undefined}>
        {tasks === null ? <div className="bi-pad"><Skeleton rows={3} /></div>
          : tasks.length === 0 ? (
            <EmptyState icon="schedule" title="还没有定时任务" desc={personal ? "可按计划定时执行任务。" : "比如「每天早上看看我的五个竞品有没有降价」。点右上角「新建任务」。"} />
          ) : (
            <ul className="schx-list">
              {tasks.map((t) => (
                <li key={t.id} className={t.enabled ? "" : "off"}>
                  <div className="schx-item">
                    <Switch checked={t.enabled} disabled={!!t.business && !store && !t.enabled} onChange={() => void toggle(t)} />
                    <div className="schx-item-main">
                      <div className="schx-item-name">{t.name}{t.skill && <Pill>技能 {t.skill}</Pill>}</div>
                      <div className="schx-item-prompt">{t.business ? describePlan(t.business) : t.prompt}</div>
                    </div>
                    <div className="schx-item-when">
                      <span className="schx-next">{t.enabled ? t.next_text : "已停用"}</span>
                      <code className="dsx-num">{t.cron}</code>
                    </div>
                    <div className="schx-item-last">
                      <span>上次</span>
                      <span className="dsx-num">{fmt(t.last_run)}</span>
                    </div>
                    <div className="schx-item-act">
                      <Button size="sm" icon="send" disabled={!!running || (!!t.business && !store)} onClick={() => void runNow(t)}>
                        {running === t.id ? "运行中…" : "立即运行"}
                      </Button>
                      <Button size="sm" kind="ghost" onClick={() => setExpanded(expanded === t.id ? "" : t.id)}>
                        {expanded === t.id ? "收起" : "历史"}
                      </Button>
                      <Button size="sm" kind="ghost" disabled={!!t.business && !store} onClick={() => setEditing(editing === t.id ? "" : t.id)}>编辑</Button>
                      <button className="ac-icon" onClick={() => void remove(t)} title="删除" aria-label="删除"><Icon name="close" size={15} /></button>
                    </div>
                  </div>
                  {editing === t.id && (
                    <div className="schx-edit">
                      <TaskForm scope={scope} initial={t} skills={skills} onCancel={() => setEditing("")}
                                onSaved={() => { setEditing(""); void load(); }} />
                    </div>
                  )}
                  {expanded === t.id && <RunHistory scope={scope} taskId={t.id} />}
                </li>
              ))}
            </ul>
          )}
      </Card>
    </div>
  );
}

export default function Schedules(props: ScheduleProps) {
  return (
    <ToastProvider>
      <SchedulesInner {...props} />
    </ToastProvider>
  );
}
