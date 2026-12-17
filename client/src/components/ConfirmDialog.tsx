import { useLayoutEffect, useMemo, useRef, useState } from "react";
import { lockBodyScroll } from "../lib/scrollLock";
import { ConfirmContext, type ConfirmOptions, type PromptOptions, type Dialogs } from "../lib/dialogs";
import Icon from "./Icon";

export { useConfirm, useDialogs } from "../lib/dialogs";

type Request = ConfirmOptions & {
  id: number;
  input?: PromptOptions;
  notice?: boolean;
  resolve: (result: string | null) => void;
};

export function ConfirmProvider({ children }: { children: React.ReactNode }) {
  // 多个请求同时报错时依次显示，不能覆盖等待确认的操作。
  const [queue, setQueue] = useState<Request[]>([]);
  const serial = useRef(0);
  const dialogs = useMemo<Dialogs>(() => {
    const enqueue = (options: Omit<Request, "id" | "resolve">) =>
      new Promise<string | null>((resolve) => {
        const request = { ...options, resolve, id: ++serial.current };
        setQueue(pending => [...pending, request]);
      });
    return {
      confirm: async options => (await enqueue(options)) !== null,
      prompt: input => enqueue({ input, title: input.title, message: input.message }),
      notify: message => { void enqueue({ title: "提示", message, notice: true, confirmText: "知道了" }); },
    };
  }, []);
  const current = queue[0];

  return (
    <ConfirmContext.Provider value={dialogs}>
      {children}
      {current && <Decision key={current.id} state={current} close={result => {
        current.resolve(result);
        setQueue(pending => pending.filter(item => item !== current));
      }} />}
    </ConfirmContext.Provider>
  );
}

function Decision({ state, close }: { state: Request; close: (result: string | null) => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const input = useRef<HTMLInputElement>(null);

  // 顶层原生模态保证设置页、智能体等下层弹框不能抢到点击和焦点。
  useLayoutEffect(() => {
    const el = dialog.current!;
    const unlock = lockBodyScroll();
    el.showModal();
    input.current?.select();
    return () => { el.close(); unlock(); };
  }, []);

  return (
    <dialog ref={dialog} className="confirm-shell" aria-labelledby="decision-title"
      aria-describedby={state.message ? "decision-message" : undefined}
      onCancel={e => { e.preventDefault(); close(null); }}
      onKeyDown={e => e.stopPropagation()}
      onClick={e => { if (e.target === e.currentTarget) close(null); }}>
      <div className="confirm-card">
        <div className="confirm-body">
          <div className="confirm-heading">
            <span className={`confirm-icon-ring ${state.danger ? "danger" : "normal"}`} aria-hidden>
              <Icon name={state.icon === "🗑" ? "trash" : state.danger || state.icon === "⚠" ? "alert" : "info"} size={18} />
            </span>
            <div className="confirm-title" id="decision-title">{state.title || "请确认"}</div>
          </div>
          {state.message && <div className="confirm-msg" id="decision-message">{state.message}</div>}
          {state.input && <input ref={input} className="confirm-input" aria-label={state.input.title}
            type={state.input.password ? "password" : "text"} autoComplete={state.input.password ? "new-password" : "off"}
            defaultValue={state.input.defaultValue}
            onKeyDown={e => {
              if (e.key === "Enter" && !e.nativeEvent.isComposing) close(e.currentTarget.value);
            }} />}
        </div>
        <div className="confirm-foot">
          {!state.notice && <button className="dialog-btn" onClick={() => close(null)}>{state.cancelText || "取消"}</button>}
          <button className={`dialog-btn ${state.danger ? "confirm-ok-danger" : "confirm-ok-normal"}`}
            onClick={() => close(input.current?.value ?? "")}>
            {state.confirmText || "确认"}
          </button>
        </div>
      </div>
    </dialog>
  );
}
