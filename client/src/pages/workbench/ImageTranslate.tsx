import { useDialogs } from "../../components/ConfirmDialog";
import Icon from "../../components/Icon";
import { Button, EmptyState, MetaItem, Notice, PageHeader } from "../../components/ds";
import { FLAG_URL } from "../../lib/marketplaces";
import { useEffect, useRef, useState } from "react";
import {
  listLangs, saveImageConnection, removeImageConnection, listWorkspace, uploadToWorkspace, deleteWorkspaceImage, translateImage,
  listFolders, createFolder, renameFolder, deleteFolder, moveImage,
} from "../../api/imageTranslate";
import { lockBodyScroll } from "../../lib/scrollLock";
import { errText } from "../../lib/errText";

interface Lang { code: string; lang: string; locale: string; label: string; }
interface Img {
  id: string; url: string; source: string; lang: string;
  parent_id: string; project_id: string; original_name: string; folder_id: string; created_at: number;
}
interface Folder { id: string; name: string; count: number; }
interface TResult { code: string; id?: string; url?: string; error?: string; }
interface BatchGroup { sourceId: string; sourceUrl: string; results: TResult[]; }

const ALL = "ALL", UNFILED = "UNFILED";
// 来源角标：压在图片上，一律深色半透明小胶囊，靠文字区分来源。
// 原来是蓝 / Tailwind 绿 / 紫三种实色块，每张图左上角一块大色斑，整片网格花成一团。
const SOURCE_BADGE: Record<string, string> = { upload: "上传", listing: "Listing", translation: "翻译" };

// 服务端的语言标签带国旗 emoji（「德国 🇩🇪」）—— Windows 不画国旗 emoji，只显示两个字母。
// 这里剥掉 emoji，国旗改用本地打包的 PNG（lib/marketplaces 的 FLAG_URL）。
const stripFlagEmoji = (label: string) => label.replace(/[\u{1F1E6}-\u{1F1FF}]/gu, "").trim();

type Connection = { image_endpoint: string; image_model: string; image_ready: boolean };

function PersonalImageSettings({ connection, saved, busy }: {
  connection: Connection;
  saved: (next: Connection) => void;
  busy: boolean;
}) {
  const { confirm } = useDialogs();
  const [open, setOpen] = useState(false);
  const [key, setKey] = useState("");
  const [model, setModel] = useState(connection.image_model);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");

  async function update(remove = false) {
    if (saving || busy) return;
    if (remove && !await confirm({ title: "移除我的生图密钥", message: "图片翻译和 Listing 生图都会停用，已保存的图片仍可查看。", confirmText: "移除", danger: true })) return;
    setError("");
    setSaving(true);
    try {
      const next: Connection = remove ? await removeImageConnection() : await saveImageConnection(key.trim(), model.trim());
      saved(next);
      setModel(next.image_model);
      setOpen(false);
    } catch (e) {
      setError(errText(e, "未能保存生图设置"));
    } finally {
      setKey("");
      setSaving(false);
    }
  }

  return <div className="schx-form">
    <Button size="sm" disabled={saving || busy} onClick={() => { setKey(""); setError(""); setOpen(!open); setModel(connection.image_model); }}>
      {open ? "取消" : connection.image_ready ? "管理我的生图接口" : "配置我的生图接口"}
    </Button>
    {open && <>
      <small>图片翻译和 Listing 生图共用本账号的 APIMart 密钥。实际生成会向 {connection.image_endpoint} 发送提示词和图片，并使用你的额度。保存时不会试生成。</small>
      <label className="schx-field">
        <span>模型名称</span>
        <input className="dsx-input" maxLength={120} value={model} onChange={e => setModel(e.target.value)} placeholder="填写服务商提供的生图模型名称" />
      </label>
      <label className="schx-field">
        <span>APIMart 密钥</span>
        <input className="dsx-input" type="password" autoComplete="new-password" maxLength={512}
          value={key} onChange={e => setKey(e.target.value)} placeholder="只保存到我的账号" />
      </label>
      {error && <Notice tone="bad">{error}</Notice>}
      <div className="schx-form-foot">
        {connection.image_ready && <Button kind="ghost" disabled={saving || busy} onClick={() => void update(true)}>移除密钥</Button>}
        <Button kind="primary" disabled={saving || busy || !model.trim() || !key.trim()} onClick={() => void update()}>保存接口</Button>
      </div>
    </>}
  </div>;
}

export default function ImageTranslate() {
  const { confirm, prompt, notify } = useDialogs();
  const [imageSource, setImageSource] = useState("api");
  const [imageReady, setImageReady] = useState(false);
  const [connection, setConnection] = useState<Connection>();
  const [langs, setLangs] = useState<Lang[]>([]);
  const [workspace, setWorkspace] = useState<Img[]>([]);
  const [folders, setFolders] = useState<Folder[]>([]);
  const [unfiledCount, setUnfiledCount] = useState(0);
  const [activeFolder, setActiveFolder] = useState<string>(ALL);
  const [selectedIds, setSelectedIds] = useState<Set<string>>(new Set());
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const [translating, setTranslating] = useState(false);
  const [progress, setProgress] = useState<{ done: number; total: number } | null>(null);
  const [uploading, setUploading] = useState(false);
  const [batches, setBatches] = useState<BatchGroup[]>([]);
  const [msg, setMsg] = useState<string>("");
  const [preview, setPreview] = useState<string>("");
  const closePreviewRef = useRef<HTMLButtonElement>(null);
  const [dragId, setDragId] = useState<string>("");
  const [dropKey, setDropKey] = useState<string>("");
  const fileRef = useRef<HTMLInputElement>(null);

  const langOf = (code: string) => langs.find((l) => l.code === code);

  async function refreshWorkspace() { try { setWorkspace((await listWorkspace()) ?? []); } catch { /* ignore */ } }
  async function refreshFolders() {
    try { const d = await listFolders(); setFolders(d?.folders ?? []); setUnfiledCount(d?.unfiled_count ?? 0); } catch { /* ignore */ }
  }

  useEffect(() => {
    (async () => {
      try {
        const data = await listLangs();
        setImageSource(data.image_source || "api");
        setImageReady(data.image_ready !== false);
        if (data.image_endpoint) setConnection(data);
        setLangs(data.langs);
      } catch (e) { setMsg(errText(e, "读取生图配置失败，请刷新后重试")); }
      await Promise.all([refreshWorkspace(), refreshFolders()]);
    })();
  }, []);

  // Lightbox: lock background scroll + Esc to close.
  useEffect(() => {
    if (!preview) return;
    const release = lockBodyScroll();
    const previous = document.activeElement;
    closePreviewRef.current?.focus({ preventScroll: true });
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") setPreview(""); };
    window.addEventListener("keydown", onKey);
    return () => {
      release();
      window.removeEventListener("keydown", onKey);
      if (previous instanceof HTMLElement && previous.isConnected) previous.focus({ preventScroll: true });
    };
  }, [preview]);

  const visible = workspace.filter((w) =>
    activeFolder === ALL ? true : activeFolder === UNFILED ? !w.folder_id : w.folder_id === activeFolder);

  async function onUpload(files: FileList | null) {
    if (!files || files.length === 0) return;
    setUploading(true); setMsg("");
    try {
      for (const f of Array.from(files)) {
        const item = await uploadToWorkspace(f);
        // If filtering a real folder, move the new upload into it so it shows up there.
        if (activeFolder !== ALL && activeFolder !== UNFILED) {
          try { await moveImage(item.id, activeFolder); } catch { /* ignore */ }
        }
      }
      await Promise.all([refreshWorkspace(), refreshFolders()]);
    } catch (e: any) {
      setMsg("上传失败：" + (errText(e, "未知错误")));
    }
    setUploading(false);
    if (fileRef.current) fileRef.current.value = "";
  }

  async function onDelete(id: string, e: React.MouseEvent) {
    e.stopPropagation();
    if (!await confirm({ title: "删除图片", message: "删除这张图片？", confirmText: "删除", danger: true })) return;
    try {
      await deleteWorkspaceImage(id);
      setSelectedIds((p) => { const n = new Set(p); n.delete(id); return n; });
      await Promise.all([refreshWorkspace(), refreshFolders()]);
    } catch { /* ignore */ }
  }

  function toggleSelect(id: string) {
    setSelectedIds((p) => { const n = new Set(p); n.has(id) ? n.delete(id) : n.add(id); return n; });
  }
  function toggleLang(code: string) {
    setPicked((p) => { const n = new Set(p); n.has(code) ? n.delete(code) : n.add(code); return n; });
  }

  // ── Folders ──
  async function onNewFolder() {
    const name = (await prompt({ title: "新建文件夹名称" }))?.trim();
    if (!name) return;
    try { const f = await createFolder(name); await refreshFolders(); setActiveFolder(f.id); } catch (e: any) { notify(errText(e, "创建失败")); }
  }
  async function onRenameFolder(f: Folder, e: React.MouseEvent) {
    e.stopPropagation();
    const name = (await prompt({ title: "重命名文件夹", defaultValue: f.name }))?.trim();
    if (!name || name === f.name) return;
    try { await renameFolder(f.id, name); await refreshFolders(); } catch { /* ignore */ }
  }
  async function onDeleteFolder(f: Folder, e: React.MouseEvent) {
    e.stopPropagation();
    if (!await confirm({ title: "删除文件夹", message: `删除文件夹「${f.name}」？里面的图片会移到「未分类」，不会被删除。`, confirmText: "删除", danger: true })) return;
    try {
      await deleteFolder(f.id);
      if (activeFolder === f.id) setActiveFolder(ALL);
      await Promise.all([refreshFolders(), refreshWorkspace()]);
    } catch { /* ignore */ }
  }

  // ── Drag image → folder ──
  async function onDropToFolder(folderId: string) {
    setDropKey("");
    const ids = dragId && selectedIds.has(dragId) ? Array.from(selectedIds) : (dragId ? [dragId] : []);
    setDragId("");
    if (ids.length === 0) return;
    try {
      for (const id of ids) await moveImage(id, folderId);
      await Promise.all([refreshWorkspace(), refreshFolders()]);
    } catch { /* ignore */ }
  }

  // 本机每次处理一种语言，各自拥有独立的超时窗口。
  async function onTranslate() {
    const sources = Array.from(selectedIds);
    if (sources.length === 0 || picked.size === 0) return;
    setTranslating(true); setBatches([]); setMsg(""); setProgress({ done: 0, total: sources.length });
    const langArr = Array.from(picked);
    const acc: BatchGroup[] = [];
    for (let i = 0; i < sources.length; i++) {
      const sid = sources[i];
      const src = workspace.find((w) => w.id === sid);
      const results: TResult[] = [];
      const groups = imageSource === "local" ? langArr.map(code => [code]) : [langArr];
      for (const group of groups) {
        try {
          results.push(...await translateImage(sid, group, imageSource));
        } catch (e: any) {
          results.push(...group.map(code => ({ code, error: errText(e, "失败") })));
        }
        setBatches([...acc, { sourceId: sid, sourceUrl: src?.url || "", results: [...results] }]);
      }
      acc.push({ sourceId: sid, sourceUrl: src?.url || "", results });
      setProgress({ done: i + 1, total: sources.length });
    }
    await Promise.all([refreshWorkspace(), refreshFolders()]);
    const ok = acc.reduce((s, g) => s + g.results.filter((r) => r.url).length, 0);
    const tot = sources.length * langArr.length;
    setMsg(`完成：${ok}/${tot} 张生成成功（${sources.length} 源图 × ${langArr.length} 语言）`);
    setTranslating(false); setProgress(null);
  }

  const dropProps = (key: string, folderId: string) => ({
    onDragOver: (e: React.DragEvent) => { e.preventDefault(); setDropKey(key); },
    onDragLeave: () => setDropKey((k) => (k === key ? "" : k)),
    onDrop: () => onDropToFolder(folderId),
  });

  const folderChip = (key: string, label: string, count: number, opts?: { f?: Folder; droppable?: boolean }) => {
    const on = activeFolder === key, hot = dropKey === key;
    return (
      <div key={key} onClick={() => setActiveFolder(key)}
        {...(opts?.droppable ? dropProps(key, opts.f ? opts.f.id : "") : {})}
        className={"itx-folder" + (on ? " on" : "") + (hot ? " hot" : "")}>
        <span>{label}</span><span className="itx-folder-n">{count}</span>
        {opts?.f && (
          <>
            <span className="itx-folder-act" onClick={(e) => onRenameFolder(opts.f!, e)} title="重命名"><Icon name="edit" size={12} /></span>
            <span className="itx-folder-act" onClick={(e) => onDeleteFolder(opts.f!, e)} title="删除"><Icon name="x" size={12} /></span>
          </>
        )}
      </div>
    );
  };

  return (
    <div className="image-translate-page itx dsx-enter">
      <PageHeader title="图片翻译" meta={<MetaItem>一套图翻成多个站点的语言，产品、版式和配色不变</MetaItem>} />

      <div className="image-translate-layout itx-layout">
        {/* ── 图片工作区 ── */}
        <div className="dsx-card itx-panel">
          <div className="itx-head">
            <div><h2>图片工作区</h2><p>点选要翻译的源图，可以多选</p></div>
            <Button icon="plus" disabled={uploading} onClick={() => fileRef.current?.click()}>
              {uploading ? "上传中…" : "上传图片"}
            </Button>
            <input ref={fileRef} type="file" accept="image/*" multiple style={{ display: "none" }} onChange={(e) => onUpload(e.target.files)} />
          </div>

          {/* Folder bar */}
          <div className="image-translate-folder-bar itx-folders">
            {folderChip(ALL, "全部", workspace.length)}
            {folderChip(UNFILED, "未分类", unfiledCount, { droppable: true })}
            {folders.map((f) => folderChip(f.id, f.name, f.count, { f, droppable: true }))}
            <button onClick={onNewFolder} title="新建文件夹"
              className="itx-newfolder"><Icon name="plus" size={13} />文件夹</button>
            <span className="image-translate-drag-hint itx-hint">拖图到文件夹可以移动</span>
          </div>

          <div className="image-translate-scroll itx-scroll">
            {visible.length === 0 ? (
              <EmptyState icon="translate" title="这里还没有图片"
                desc="上传图片，或者在 Listing 工作台生成图片，会自动进到这里。"
                action={<Button kind="primary" icon="plus" disabled={uploading} onClick={() => fileRef.current?.click()}>上传图片</Button>} />
            ) : (
              <div className="itx-grid">
                {visible.map((img) => {
                  const badge = SOURCE_BADGE[img.source] || img.source;
                  const isSel = selectedIds.has(img.id);
                  return (
                    <div key={img.id} draggable onDragStart={() => setDragId(img.id)} onClick={() => toggleSelect(img.id)}
                      title={img.source === "translation" ? `翻译结果（${stripFlagEmoji(langOf(img.lang)?.label || img.lang || "")}）` : (img.original_name || "")}
                      className={"itx-tile" + (isSel ? " on" : "")}>
                      <button className="itx-select" type="button" aria-pressed={isSel}
                        aria-label={`选择${img.original_name || badge}`}>
                        <img src={img.url} alt="" loading="lazy" />
                      </button>
                      <span className="itx-tile-tag">
                        {badge}{img.source === "translation" && img.lang ? ` ${img.lang}` : ""}
                      </span>
                      {isSel && <span className="itx-tile-check"><Icon name="check" size={12} strokeWidth={2.5} /></span>}
                      <button className="itx-tile-act itx-tile-zoom" onClick={(e) => { e.stopPropagation(); setPreview(img.url); }} title="预览" aria-label="预览">
                        <Icon name="maximize" size={13} />
                      </button>
                      <button className="itx-tile-act itx-tile-del" onClick={(e) => onDelete(img.id, e)} title="删除" aria-label="删除">
                        <Icon name="x" size={13} />
                      </button>
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        </div>

        {/* ── 翻译面板 ── */}
        <div className="dsx-card itx-panel">
          <div className="itx-head">
            <div><h2>翻译</h2><p>{!imageReady ? "当前账号尚未配置生图接口，可以先上传和整理图片。" : imageSource === "local" ? "本机 Codex 按语言依次生成，消耗订阅额度" : "选目标站点的语言，一次出整套"}</p></div>
            <span className={"dsx-pill" + (selectedIds.size ? " brand" : "")}>已选 <b className="dsx-num">{selectedIds.size}</b> 张源图</span>
          </div>
          <div className="image-translate-scroll itx-scroll itx-ctrl">
            {connection && <PersonalImageSettings connection={connection} busy={translating} saved={next => {
              setConnection(next);
              setImageReady(next.image_ready);
            }} />}
            {/* selected sources strip */}
            <div>
              <div className="itx-label">源图</div>
              {selectedIds.size === 0 ? (
                <div className="itx-none">从左边的图片工作区点选一张或多张图</div>
              ) : (
                <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                  {Array.from(selectedIds).map((id) => {
                    const w = workspace.find((x) => x.id === id); if (!w) return null;
                    return (
                      <button key={id} className="itx-preview itx-source" type="button"
                        aria-label={`预览源图 ${w.original_name || ""}`} onClick={() => setPreview(w.url)}>
                        <img src={w.url} alt="" />
                      </button>
                    );
                  })}
                </div>
              )}
            </div>

            {/* target langs */}
            <div>
              <div className="itx-label">目标站点的语言 <span className="itx-none">可多选</span></div>
              <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
                {langs.map((l) => {
                  const on = picked.has(l.code);
                  return (
                    <button key={l.code} onClick={() => toggleLang(l.code)} className={"itx-lang" + (on ? " on" : "")} aria-pressed={on}>
                      <img className="rf-flag" src={FLAG_URL(l.code)} alt="" width={18} height={12} />
                      {stripFlagEmoji(l.label)}
                      {on && <Icon name="check" size={13} />}
                    </button>
                  );
                })}
              </div>
            </div>

            <Button kind="primary" className="image-translate-primary-action itx-go" disabled={!imageReady || selectedIds.size === 0 || picked.size === 0 || translating}
              onClick={onTranslate} icon="translate">
              {translating
                ? `翻译中… ${progress ? `${progress.done}/${progress.total} 张` : ""}`
                : <>一键翻译<span className="itx-go-n dsx-num">{selectedIds.size} 张 × {picked.size} 种语言 = {selectedIds.size * picked.size} 张</span></>}
            </Button>
            {translating && <Notice tone="neutral" icon="schedule">每张图大约 1–3 分钟，逐张处理中，先别关页面。</Notice>}
            {msg && <div className="itx-none" role="status">{msg}</div>}

            {/* results grouped by source */}
            {batches.map((g) => (
              <section className="itx-batch" key={g.sourceId}>
                <div className="itx-batch-head">
                  {g.sourceUrl && (
                    <button type="button" className="itx-preview" aria-label="预览原图" onClick={() => setPreview(g.sourceUrl)}>
                      <img src={g.sourceUrl} alt="" />
                    </button>
                  )}
                  <strong>翻译结果</strong>
                  {g.results.some(r => r.url) && <span>成功的图片已存入工作区</span>}
                </div>
                <div className="itx-results">
                  {g.results.map(({ code, url, error }) => {
                    const label = stripFlagEmoji(langOf(code)?.label || code);
                    return (
                      <div key={code} className={`itx-result${url ? "" : " failed"}`}>
                        <div className="itx-result-head">
                          <strong>{label}</strong>
                          <span>{url ? "已完成" : "未完成"}</span>
                        </div>
                        {url ? (
                          <>
                            <button className="itx-preview" type="button" onClick={() => setPreview(url)} aria-label={`预览${label}站图片`}>
                              <img src={url} alt="" />
                            </button>
                            <a href={url} download aria-label={`下载${label}站图片`}>下载</a>
                          </>
                        ) : (
                          <p>{error || "翻译失败"}</p>
                        )}
                      </div>
                    );
                  })}
                </div>
              </section>
            ))}
          </div>
        </div>
      </div>

      {/* Lightbox */}
      {preview && (
        <div className="vs-lightbox" role="dialog" aria-label="图片预览" onClick={() => setPreview("")}>
          <img src={preview} alt="" />
          <button ref={closePreviewRef} type="button" aria-label="关闭"><Icon name="x" size={20} /></button>
        </div>
      )}
    </div>
  );
}
