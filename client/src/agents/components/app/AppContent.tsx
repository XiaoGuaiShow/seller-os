import { accountLocal, accountSession } from '../../../lib/accountStorage';
import { useEffect, useRef } from 'react';
import { useNavigate, useParams } from 'react-router-dom';

import Sidebar from '../sidebar/view/Sidebar';
import MainContent from '../main-content/view/MainContent';
import CommandPalette from '../command-palette/CommandPaletteHost';
import { useWebSocket } from '../../contexts/WebSocketContext';
import { PaletteOpsProvider, usePaletteOpsRegister } from '../../contexts/PaletteOpsContext';
import { useSessionProtection } from '../../hooks/useSessionProtection';
import { useProjectsState } from '../../hooks/useProjectsState';
import { authenticatedFetch } from '../../utils/api';

export default function AppContent() {
  return (
    <PaletteOpsProvider>
      <AppContentInner />
    </PaletteOpsProvider>
  );
}

function AppContentInner() {
  const navigate = useNavigate();
  const { sessionId } = useParams<{ sessionId?: string }>();
  const { ws, sendMessage, latestMessage, isConnected } = useWebSocket();
  const wasConnectedRef = useRef(false);

  const {
    activeSessions,
    processingSessions,
    markSessionAsActive,
    markSessionAsInactive,
    markSessionAsProcessing,
    markSessionAsNotProcessing,
  } = useSessionProtection();

  const {
    selectedProject,
    selectedSession,
    activeTab,
    isLoadingProjects,
    externalMessageUpdate,
    newSessionTrigger,
    setActiveTab,
    setIsInputFocused,
    setShowSettings,
    openSettings,
    refreshProjectsSilently,
    sidebarSharedProps,
    handleNewSession,
  } = useProjectsState({
    sessionId,
    navigate,
    latestMessage,
    activeSessions,
  });

  usePaletteOpsRegister({
    openSettings,
    refreshProjects: refreshProjectsSilently,
  });

  useEffect(() => {
    if (typeof navigator === 'undefined' || !('serviceWorker' in navigator)) {
      return undefined;
    }

    const handleServiceWorkerMessage = (event: MessageEvent) => {
      const message = event.data;
      if (!message || message.type !== 'notification:navigate') {
        return;
      }

      if (typeof message.provider === 'string' && message.provider.trim()) {
        localStorage.setItem('selected-provider', message.provider);
      }

      setActiveTab('chat');
      void refreshProjectsSilently();

      if (typeof message.sessionId === 'string' && message.sessionId) {
        navigate(`/session/${message.sessionId}`);
        return;
      }

      navigate('/');
    };

    navigator.serviceWorker.addEventListener('message', handleServiceWorkerMessage);

    return () => {
      navigator.serviceWorker.removeEventListener('message', handleServiceWorkerMessage);
    };
  }, [navigate, refreshProjectsSilently, setActiveTab]);

  // Deep-analysis handoff: the market-research "深入分析" panel stashes a
  // { provider, prompt, doc } payload then navigates here. We preselect the
  // provider, park the prompt + report doc, then open a fresh chat in a
  // dedicated workspace so the composer uploads the report and prefills the
  // prompt without the user having to pick a working dir. Runs once on mount.
  const handoffConsumedRef = useRef(false);
  useEffect(() => {
    if (handoffConsumedRef.current) return;
    handoffConsumedRef.current = true;
    let raw: string | null = null;
    try {
      raw = accountSession.getItem('seller-os-agent-handoff');
    } catch {
      return;
    }
    if (!raw) return;
    accountSession.removeItem('seller-os-agent-handoff');
    try {
      const payload = JSON.parse(raw) as {
        provider?: string;
        prompt?: string;
        doc?: { filename: string; relPath: string; content: string };
      };
      if (typeof payload.provider === 'string' && payload.provider.trim()) {
        localStorage.setItem('selected-provider', payload.provider);
      }
      if (typeof payload.prompt === 'string' && payload.prompt) {
        accountLocal.setItem('seller-os-agent-initial-input', payload.prompt);
      }
      // The full report travels as a document; the composer uploads it into the
      // selected working dir once a project is selected (see useChatComposerState).
      if (payload.doc && typeof payload.doc.content === 'string') {
        accountLocal.setItem('seller-os-agent-handoff-doc', JSON.stringify(payload.doc));
      } else {
        accountLocal.removeItem('seller-os-agent-handoff-doc');
      }
    } catch {
      return;
    }
    setActiveTab('chat');

    // Prepare (or reuse) the dedicated deep-analysis workspace and open a new
    // chat in it, which mounts the composer → uploads the report + prefills.
    void (async () => {
      try {
        const resp = await authenticatedFetch('/api/projects/deep-analysis-workspace', {
          method: 'POST',
        });
        if (!resp.ok) throw new Error(`workspace ${resp.status}`);
        const data = await resp.json();
        await refreshProjectsSilently();
        if (data?.project) {
          handleNewSession(data.project);
          return;
        }
      } catch {
        // Fall back to the plain landing — the prompt/doc stay parked and load
        // as soon as the user picks any working dir.
      }
      navigate('/');
    })();
  }, [navigate, setActiveTab, refreshProjectsSilently, handleNewSession]);

  // Permission recovery: query pending permissions on WebSocket reconnect or session change
  useEffect(() => {
    const isReconnect = isConnected && !wasConnectedRef.current;

    if (isReconnect) {
      wasConnectedRef.current = true;
    } else if (!isConnected) {
      wasConnectedRef.current = false;
    }

    if (isConnected && selectedSession?.id) {
      sendMessage({
        type: 'get-pending-permissions',
        sessionId: selectedSession.id
      });
    }
  }, [isConnected, selectedSession?.id, sendMessage]);

  return (
    <div className="fixed inset-0 flex bg-background">
      <div className="h-full flex-shrink-0 border-r border-border/50">
        <Sidebar {...sidebarSharedProps} processingSessions={processingSessions} />
      </div>

      <div className="flex min-w-0 flex-1 flex-col">
        <MainContent
          projects={sidebarSharedProps.projects}
          onOpenProject={sidebarSharedProps.onProjectSelect}
          selectedProject={selectedProject}
          selectedSession={selectedSession}
          activeTab={activeTab}
          setActiveTab={setActiveTab}
          ws={ws}
          sendMessage={sendMessage}
          latestMessage={latestMessage}
          isLoading={isLoadingProjects}
          onInputFocusChange={setIsInputFocused}
          onSessionActive={markSessionAsActive}
          onSessionInactive={markSessionAsInactive}
          onSessionProcessing={markSessionAsProcessing}
          onSessionNotProcessing={markSessionAsNotProcessing}
          processingSessions={processingSessions}
          onNavigateToSession={(targetSessionId: string, options) =>
            navigate(`/session/${targetSessionId}`, { replace: Boolean(options?.replace) })
          }
          onShowSettings={() => setShowSettings(true)}
          externalMessageUpdate={externalMessageUpdate}
          newSessionTrigger={newSessionTrigger}
        />
      </div>

      <CommandPalette
        selectedProject={selectedProject}
        onStartNewChat={handleNewSession}
        onOpenSettings={() => openSettings()}
        onShowTab={setActiveTab}
      />
    </div>
  );
}
