// claudecodeui 原生移植的 ops 包裹页。
//
// 关键:agents 用**独立的 React root**(createRoot)挂到 #agents-root DOM 节点,
// 从而脱离 ops 的 React 树 —— 不继承 ops 的 BrowserRouter / 各 context,
// agents 自己的 MemoryRouter 成为顶层 Router,避免 "nested <Router>" invariant。
// 仍是同一页面、同一 JS bundle、同一份(作用域化的)CSS —— 不是 iframe。
import { LocalChat, useLocalAgents } from '../../components/LocalAgents';
import { ConfirmContext, useDialogs } from '../../lib/dialogs';
import { useAuth } from '../../App';
import { useState, useEffect, useRef, Component, type ReactNode } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import AgentsApp from '../../agents/App';
import { applySellerOSTheme } from '../../agents/utils/sellerOsTheme';
import { isChunkLoadError } from '../../lib/lazyRetry';
import '../../agents/index.css';

class CcuiBoundary extends Component<{ children: ReactNode }, { err: Error | null }> {
  state = { err: null as Error | null };
  static getDerivedStateFromError(err: Error) { return { err }; }
  componentDidCatch(err: Error) { console.error('[Agents render error]', err); }
  render() {
    if (this.state.err) {
      if (isChunkLoadError(this.state.err)) {
        return (
          <div style={{ padding: 24, fontSize: "var(--type-body)", lineHeight: 1.7 }}>
            <div style={{ marginBottom: 8 }}>页面没加载完整：网络不稳或刚更新了版本，刷新一下即可。</div>
            <button className="tbtn" onClick={() => window.location.reload()}>↻ 刷新页面</button>
          </div>
        );
      }
      return (
        <pre style={{ padding: 16, margin: 0, color: 'var(--x-bad)', whiteSpace: 'pre-wrap', fontSize: "var(--type-body)", lineHeight: 1.5, overflow: 'auto', height: '100%', fontFamily: 'var(--mono)' }}>
          {'这一页出错了：\n\n' + this.state.err.message + '\n\n' + (this.state.err.stack || '')}
        </pre>
      );
    }
    return this.props.children;
  }
}

export default function Agents() {
  const { role } = useAuth();
  // 两个 React 根共用同一组弹框，避免确认操作或错误提示被独立路由隔离。
  const dialogs = useDialogs();
  const locals = useLocalAgents(role === "admin");
  const [local, setLocal] = useState(false);
  const hostRef = useRef<HTMLDivElement>(null);
  const rootRef = useRef<Root | null>(null);
  const appHostRef = useRef<HTMLDivElement | null>(null);
  const portalHostRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!hostRef.current) return;
    const host = hostRef.current;
    const appHost = document.createElement('div');
    const portalHost = document.createElement('div');

    appHost.className = 'agents-app-root';
    appHost.style.width = '100%';
    appHost.style.height = '100%';
    portalHost.id = 'agents-portal-root';
    host.appendChild(appHost);
    host.appendChild(portalHost);
    appHostRef.current = appHost;
    portalHostRef.current = portalHost;

    applySellerOSTheme(host);

    if (!rootRef.current) {
      rootRef.current = createRoot(appHost);
    }
    rootRef.current.render(
      <CcuiBoundary>
        <ConfirmContext.Provider value={dialogs}>
          <AgentsApp />
        </ConfirmContext.Provider>
      </CcuiBoundary>,
    );
    return () => {
      const r = rootRef.current;
      rootRef.current = null;
      r?.unmount();
      if (portalHost.parentNode === host) host.removeChild(portalHost);
      if (appHost.parentNode === host) host.removeChild(appHost);
      appHostRef.current = null;
      portalHostRef.current = null;
    };
  }, [dialogs]);

  return (
    <div className="lx-base">
      {locals.length > 0 && <div className="lx-nav">
        <button className="dsx-btn sm" aria-pressed={!local} onClick={() => setLocal(false)}>服务端会话</button>
        <button className="dsx-btn sm" aria-pressed={local} onClick={() => setLocal(true)}>文本对话</button>
      </div>}
      {local && <LocalChat rows={locals} />}
    <div hidden={local && !!locals.length}
      id="agents-root"
      ref={hostRef}
      style={{ position: 'relative', width: '100%', flex: 1, minHeight: 0, display: local && locals.length ? 'none' : 'block', overflow: 'hidden', transform: 'translateZ(0)' }}
    />
    </div>
  );
}
