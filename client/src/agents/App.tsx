// claudecodeui 原生移植:作为 ops 路由下的页面组件渲染。
// 用 MemoryRouter —— agents 内部的 / 和 /session/:id 路由走内存,
// 不占用浏览器 URL,也不与 ops 外层的 BrowserRouter 冲突。
import { MemoryRouter as Router, Route, Routes } from 'react-router-dom';
import { I18nextProvider } from 'react-i18next';
import { Suspense, useEffect, useState } from 'react';
import { lazyRetry } from '../lib/lazyRetry';
import { api } from './utils/api.js';
import { TaskMasterProvider } from './contexts/TaskMasterContext';
import { TasksSettingsProvider } from './contexts/TasksSettingsContext';
import { WebSocketProvider } from './contexts/WebSocketContext';
import { PluginsProvider } from './contexts/PluginsContext';
import AppContent from './components/app/AppContent';
import i18n from './i18n/config.js';

const Onboarding = lazyRetry(() => import('./components/onboarding/view/Onboarding'));

// 外层工作台校验统一登录和主机权限，这里只判断是否需要首次引导。
export default function AgentsApp() {
  const [stage, setStage] = useState<'checking' | 'setup' | 'ready' | 'error'>('checking');

  useEffect(() => {
    if (stage !== 'checking') return;
    let current = true;
    void (async () => {
      try {
        const response = await api.user.onboardingStatus();
        const status = response.ok && await response.json();
        if (typeof status?.hasCompletedOnboarding !== 'boolean') throw new Error();
        if (current) setStage(status.hasCompletedOnboarding ? 'ready' : 'setup');
      } catch {
        if (current) setStage('error');
      }
    })();
    return () => { current = false; };
  }, [stage]);

  const loading = <p className="p-4" role="status">正在加载智能体…</p>;
  if (stage === 'checking') return loading;
  if (stage === 'error') {
    return (
      <div className="p-4" role="alert">
        无法获取智能体设置。
        <button type="button" onClick={() => setStage('checking')}>重新检查</button>
      </div>
    );
  }
  return (
    <I18nextProvider i18n={i18n}>
      {stage === 'setup' ? (
        <Suspense fallback={loading}>
          <Onboarding onComplete={() => setStage('ready')} />
        </Suspense>
      ) : (
        <WebSocketProvider>
          <PluginsProvider>
            <TasksSettingsProvider>
              <TaskMasterProvider>
                <Router>
                  <Routes>
                    <Route path="/" element={<AppContent />} />
                    <Route path="/session/:sessionId" element={<AppContent />} />
                  </Routes>
                </Router>
              </TaskMasterProvider>
            </TasksSettingsProvider>
          </PluginsProvider>
        </WebSocketProvider>
      )}
    </I18nextProvider>
  );
}
