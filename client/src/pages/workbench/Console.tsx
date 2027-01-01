/**
 * 任务台 —— 全站的「一个任务入口」。
 *
 * 它把散在 25 个板块里的能力收到一句话后面：说需求 → Agent 匹配技能 → 调板块
 * 能力/MCP 拿真实数据 → 出结论 → 需要动线上数据时停下来问你。板块本身一个没动，
 * 只是从"用户要自己找的入口"变成"Agent 可以调用的能力"。
 *
 * 流式契约见 api/ivyeaAgent.ts：
 *   start / token / final / error          —— 一直都有
 *   step / skill_match / permission_request —— agent serve ≥ v1.9 才有；
 *                                              没有时自动退回自由文本叙述，不白屏。
 *
 * 这个文件只是**组装根**（2026-12-09 解耦复查，上限 400 行由 scripts/check-agent-neutral.mjs 守）：
 *   console/useSessionState   会话状态（轮次 / 产物 / 用量 / 分页）
 *   console/useComposerState  输入框、本会话主脑、附图、偏好落盘
 *   console/useLiveTurn       事件流 → 轮次；接进正在跑的轮次
 *   console/useSendTurn       发一轮（附件整理在 prepareTurnInput）
 *   console/useStopTurn       真·停止
 *   console/useTurnDecisions  审批卡 / 选项卡
 *   console/useSessionLoader  打开历史会话 / 翻更早 / 回退
 *   console/useConsoleEntry   新建任务 / 悬浮球重置 / 地址栏预填与会话 id
 *   console/ConsoleViews      Hero 与对话区两种版面
 */
import { useCallback, useMemo, useRef, useState } from "react";
import { Navigate, useLocation, useNavigate } from "react-router-dom";
import { useAuth } from "../../App";
import { useConfirm } from "../../components/ConfirmDialog";
import { ToastProvider, useToast } from "../../components/toast";
import { sceneChips } from "../../lib/navRegistry";
import { useStickToBottom } from "../../lib/useStickToBottom";
import SourceViewer from "../../components/console/SourceViewer";
import FolderPicker from "../../components/console/FolderPicker";
import Composer from "../../components/console/Composer";
import ArtifactRail from "../../components/console/ArtifactRail";
import FilePreview from "../../components/console/FilePreview";
import type { ConsoleFile } from "../../api/consoleSessions";
import { openSettings } from "../../lib/settingsNav";
import { useConsoleCatalog } from "./console/useConsoleCatalog";
import { useConsoleModel } from "./console/useConsoleModel";
import { useFollowUps } from "./console/useFollowUps";
import { useFollowUpQueue } from "./console/useFollowUpQueue";
import { useSessionAttachments } from "./console/useSessionAttachments";
import { useSessionState } from "./console/useSessionState";
import { useComposerState, usePersistPrefs } from "./console/useComposerState";
import { useLiveTurn } from "./console/useLiveTurn";
import { usePinNewQuestion, useSendTurn } from "./console/useSendTurn";
import { useStopTurn } from "./console/useStopTurn";
import { useTurnDecisions } from "./console/useTurnDecisions";
import { useSessionLoader } from "./console/useSessionLoader";
import { useConsoleEntry, useConsolePrefill } from "./console/useConsoleEntry";
import AccountTask from "./console/AccountTask";
import { ConsoleSurface, type ThreadActions } from "./console/ConsoleViews";

/**
 * 嵌入模式（右下角悬浮球用）。
 *
 * 悬浮球以前是**另一份**简化实现：只有流式正文和一行工具叙述，没有审批档位、
 * 没有确认卡、没有步骤流、没有模型切换……而任务台这边一直在长。两份各自演化的
 * 结果就是"同一个 Agent，在两个入口下能力差一大截"。
 *
 * 所以不再补功能，而是**让悬浮球直接渲染这一份**。embedded 只关掉三件与"页面"
 * 绑定的事：读写地址栏、右侧产物栏、大 Hero。其余全部照旧 —— 以后任务台加什么，
 * 悬浮球自动就有。
 */
export type ConsoleEmbedProps = {
  embedded?: boolean;
  /** 员工页专用。首次进入仅填入可编辑的任务草稿，沟通使用只读档。 */
  employeeBrief?: { role: string; draft: string };
  /** 嵌入模式下要打开的历史会话（外壳的历史列表选中的那条）。 */
  sessionId?: string;
  /** 会话 id 变化时回传给外壳（它要拿来高亮历史列表）。 */
  onSessionChange?: (id: string) => void;
  /** 数字一变就开新会话。嵌入模式专用 —— 见下面为什么不走全局事件。 */
  resetSignal?: number;
};

function ConsoleHost({ embedded = false, employeeBrief, sessionId: embedSession = "", onSessionChange, resetSignal = 0 }: ConsoleEmbedProps) {
  const location = useLocation();
  const navigate = useNavigate();
  const notify = useToast();
  const catalog = useConsoleCatalog(notify);
  const entry = useConsoleEntry({ embedded, embedSession, resetSignal, onSessionChange, location, navigate });
  return <ConsoleInner key={entry.key} embedded={embedded} brief={embedded ? employeeBrief : undefined} entry={entry} catalog={catalog} />;
}

function ConsoleInner({ embedded, entry, catalog, brief }: {
  brief?: ConsoleEmbedProps["employeeBrief"];
  embedded: boolean;
  entry: ReturnType<typeof useConsoleEntry>;
  catalog: ReturnType<typeof useConsoleCatalog>;
}) {
  const notify = useToast();
  const confirm = useConfirm();
  const navigate = useNavigate();
  const location = useLocation();
  const { role, permissions } = useAuth();
  const isAdmin = role === "admin";
  const visibility = useMemo(() => ({ isAdmin, permissions }), [isAdmin, permissions]);
  const scenes = useMemo(() => sceneChips(visibility), [visibility]);

  const [initialId] = useState(entry.urlSession);
  const session = useSessionState(initialId);
  const { turns, sessionId, busy } = session;
  // 技能 / 预设 / 主脑与 agent 版本能力 / @ 资料 / 工作区：见 console/useConsoleCatalog
  const { workspaces } = catalog;
  const agentModel = useConsoleModel(sessionId);
  const { model, setModel, modelSwitchable, agentTakesAttachments } = agentModel;
  const input = useComposerState(notify, setModel, entry.initialModel, brief && { role: brief.role, draft: entry.urlSession ? "" : brief.draft });
  const { composer, setComposer, patch } = input;
  // 文本来源只跟当前会话走。新会话拿到 id 后接续本次选择，历史会话读服务端留存的型号。
  const [override, setOverride] = useState<{ sid: string; value: string } | undefined>(() =>
    entry.initialModel?.startsWith("text/") ? { sid: "", value: entry.initialModel } : undefined);
  const { textAgent, selected } = agentModel;
  const modelPick = override?.sid === sessionId ? override.value
    : textAgent ? (selected ? textAgent + ":" + selected : "") : input.modelPick;
  const textOnly = modelPick.startsWith("text/") || (!!textAgent && !modelPick);
  // 跟进建议（见 console/useFollowUps）
  const follow = useFollowUps(input.prefs.current.followUps !== false);
  usePersistPrefs(input.prefs, composer, input.modelPick, follow.enabled, !!brief);
  // 会话附件；报告页「在任务台追问」带着 ?insight= 进来时那份报告也走这里。
  // 地址栏参数在入口那个预填 effect 里会被抹掉，所以首个渲染时就先记下来。
  const [insightToAttach] = useState(() => (embedded ? "" : new URLSearchParams(location.search).get("insight") || ""));
  const attachments = useSessionAttachments(notify, permissions.includes("analysis") ? insightToAttach : "");
  useConsolePrefill(embedded, location, navigate, setComposer);

  /** 点开预览的那个产物。抽屉只有一个，和 SourceViewer 同理。 */
  const [previewFile, setPreviewFile] = useState<ConsoleFile | null>(null);

  // ── 跟随滚动 ── 判据在 lib/useStickToBottom：**按用户意图（wheel/键）判，不按滚动位置判**。
  const bodyRef = useRef<HTMLDivElement>(null);
  const { atBottom, scrollToBottom, scrollTo, setFollow } = useStickToBottom(bodyRef, [turns, follow.items]);

  // ── 新建工作区（从输入框那个下拉里进来）── 选一个目录就够了，名字取目录名。
  const [pickingWs, setPickingWs] = useState(false);
  const newWorkspace = useCallback(() => setPickingWs(true), []);
  const createWorkspace = (path: string) =>
    catalog.createWorkspace(path, (name) => setComposer((c) => ({ ...c, workspace: name })));

  const { setItems: setFollowUps } = follow;

  const live = useLiveTurn(session, notify, setModel);
  const decisions = useTurnDecisions(session, notify);
  const setComposerText = useCallback((text: string) => patch({ text }), [patch]);
  const loader = useSessionLoader({
    session, urlSession: initialId, attachLiveTurn: live.attachLiveTurn, setFollowUps,
    onOpenFailed: entry.newTask, setComposerText, bodyRef, scrollTo, notify, confirm,
  });
  const changeModel = async (value: string) => {
    const source = value.startsWith("text/") ? value.split(":")[0] : "";
    if (sessionId && textAgent !== source) {
      if (!await confirm({ title: "新建任务并切换来源？", message: "原会话会保留。新任务不会把之前的对话发给另一个来源。",
        confirmText: "新建任务" })) return;
      entry.newTask(value);
      return;
    }
    setOverride(source ? { sid: source === textAgent ? sessionId : "", value } : undefined);
    if (!source) input.setModelPick(value);
  };
  const { send, pendingTopRef } = useSendTurn({
    session, live, notify, composer, setComposer, modelPick, modelSwitchable, agentTakesAttachments,
    textOnly, modelLoaded: agentModel.loaded,
    images: input.images, setImages: input.setImages, docs: attachments.docs, setDocs: attachments.setDocs,
    picked: input.picked, setPicked: input.setPicked, loadFollowUps: follow.load, setFollowUps,
    onNewSessionId: (id) => {
      if (textOnly && modelPick) setOverride({ sid: id, value: modelPick });
      entry.onNewSessionId(id);
    },
  });
  usePinNewQuestion(pendingTopRef, bodyRef, turns, scrollTo, setFollow);
  // 轮次跑着的时候用户又说的话：插进当前这一轮或排到下一轮（见 console/useFollowUpQueue）
  const followQueue = useFollowUpQueue({ sessionId, busy, turns, send, notify,
    ready: !loader.loadingSession && agentModel.queueReady && (!textOnly || modelSwitchable) });
  const { stop, stopping } = useStopTurn(session, followQueue.clear, notify);

  const composerNode = (compact: boolean) => (
    <Composer
      value={composer}
      onChange={change => {
        if (brief && (change.goal || (change.approval && change.approval !== "readonly"))) {
          notify("warn", "岗位会话只做分析。广告调整请从原工单审批。");
          return;
        }
        patch(change);
      }}
      onSubmit={() => void send()}
      onFollowUp={(text) => void followQueue.followUp(text)}
      stopping={stopping}
      queue={followQueue.queue}
      onQueueRemove={followQueue.remove}
      onStop={stop}
      onAttach={attachments.attach}
      busy={busy}
      attaching={attachments.attaching}
      skills={catalog.skills}
      workspaces={workspaces}
      workspacePaths={catalog.wsPaths}
      onNewWorkspace={isAdmin ? newWorkspace : undefined}
      references={catalog.references}
      picked={input.picked}
      onPickedChange={input.setPicked}
      scenes={scenes}
      presets={brief ? [] : catalog.presets}
      onNewTask={entry.newTask}
      images={input.images}
      docs={attachments.docs}
      onDocsChange={attachments.setDocs}
      onDocToKnowledge={attachments.toKnowledge}
      onImagesChange={input.setImages}
      modelLabel={model}
      // 不能逐轮选模型时（全局是外部智能体 / 老版本）以前选过的那个不算数：发消息时也不带它
      modelValue={modelSwitchable ? modelPick : ""}
      modelLockedHint={agentModel.modelLock.hint}
      onModelChange={changeModel}
      modelSwitchable={modelSwitchable}
      onModelSettings={() => openSettings(agentModel.modelLock.section)}
      onModelDefault={input.setModelAsDefault}
      autoFocus={!compact}
      compact={compact}
    />
  );

  const act: ThreadActions = {
    loadEarlier: () => void loader.loadEarlier(),
    rewind: (t) => void loader.rewindTo(t),
    send: (q) => void send(q),
    pickImage: input.pickAnswerImage,
    openFile: setPreviewFile,
    decide: (id, req, choice) => void decisions.decide(id, req, choice),
    answer: (id, req, answers) => void decisions.answerQuestion(id, req, answers),
    switchToAsk: () => patch({ approval: "ask" }),
    stop: () => void stop(),
    scrollToBottom,
  };

  return (
    <ConsoleSurface embedded={embedded} loading={loader.loadingSession} scenes={brief ? [] : scenes}
        onScene={(text) => patch({ text })} turns={turns} earlier={session.earlier}
        sessionId={sessionId} busy={busy} filesByTurn={session.filesByTurn} follow={follow}
        atBottom={atBottom} bodyRef={bodyRef} liveTurn={session.liveTurn} todos={session.todos}
        ctxUsage={session.ctxUsage} sessionStats={session.sessionStats}
        composer={composerNode(turns.length > 0)} act={act}>
      {/* 引用来源里的站内原文查看器。挂在这里而不是每条引用各自持有一个：
          一屏可能有十几条引用，浮层只该有一个。 */}
      <SourceViewer />

      {pickingWs && <FolderPicker onClose={() => setPickingWs(false)} onPick={(p) => void createWorkspace(p)} />}

      {/* 产物预览抽屉。和引用查看器一样只该有一个：一屏可能有十几张文件卡片。 */}
      {previewFile && <FilePreview file={previewFile} onClose={() => setPreviewFile(null)} />}

      {/* 产物栏在悬浮球里放不下，也不该放：面板的价值是"不离开当前页面问一句"，
          真要看产物/待办/审批留痕，点开任务台。 */}
      {!embedded && <ArtifactRail
        answers={turns.filter((t) => t.role === "assistant" && !t.failed).map((t) => t.text)}
        todos={session.todos}
        fileChanges={session.fileChanges}
        files={session.sessionFiles}
        approvals={session.railApprovals}
        sessionId={sessionId}
        model={model}
        readOnly={session.readOnly}
        usage={session.usage}
      />}
    </ConsoleSurface>
  );
}

export default function Console(props: ConsoleEmbedProps = {}) {
  const { role, permissions } = useAuth();
  const location = useLocation();
  const query = new URLSearchParams(location.search);
  // 个人会话用 thread 作为标识，不能把它或个人报告交由主机读取。
  const personalTask = !props.embedded && (query.has("thread") || query.has("report"));
  if (personalTask && !permissions.includes("chat")) return <Navigate to="/console" replace />;
  const host = role === "admin" && !personalTask;
  return (
    <ToastProvider>
      {host ? <ConsoleHost {...props} /> : <AccountTask key={location.key} query={query} />}
    </ToastProvider>
  );
}
