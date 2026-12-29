import { useTranslation } from 'react-i18next';
import type { LLMProvider } from '../../../../types/app';
import type { ProviderAuthStatusMap } from '../../../provider-auth/types';

import AgentConnectionCard from './AgentConnectionCard';

type AgentConnectionsStepProps = {
  providerStatuses: ProviderAuthStatusMap;
  onOpenProviderLogin: (provider: LLMProvider) => void;
};

const providerCards = [
  {
    provider: 'claude' as const,
    title: 'Claude Code',
    connectedClassName: 'bg-blue-50 border-blue-200',
    iconContainerClassName: 'bg-blue-100',
    loginButtonClassName: 'bg-blue-600 hover:bg-blue-700',
  },
  {
    provider: 'cursor' as const,
    title: 'Cursor',
    connectedClassName: 'bg-purple-50 border-purple-200',
    iconContainerClassName: 'bg-purple-100',
    loginButtonClassName: 'bg-purple-600 hover:bg-purple-700',
  },
  {
    provider: 'codex' as const,
    title: 'OpenAI Codex',
    connectedClassName: 'bg-gray-100 border-gray-300',
    iconContainerClassName: 'bg-gray-100',
    loginButtonClassName: 'bg-gray-800 hover:bg-gray-900',
  },
  {
    provider: 'gemini' as const,
    title: 'Gemini',
    connectedClassName: 'bg-teal-50 border-teal-200',
    iconContainerClassName: 'bg-teal-100',
    loginButtonClassName: 'bg-teal-600 hover:bg-teal-700',
  },
  {
    provider: 'opencode' as const,
    title: 'OpenCode',
    connectedClassName: 'bg-zinc-100 border-zinc-300',
    iconContainerClassName: 'bg-zinc-100',
    loginButtonClassName: 'bg-zinc-800 hover:bg-zinc-900',
  },
];

export default function AgentConnectionsStep({
  providerStatuses,
  onOpenProviderLogin,
}: AgentConnectionsStepProps) {
  const { t } = useTranslation();
  return (
    <div className="space-y-6">
      <div className="mb-6 text-center">
        <h2 className="mb-2 text-xl font-semibold text-foreground">{t('onboarding.agentsTitle', 'Connect Your AI Agents')}</h2>
        <p className="text-muted-foreground">
          {t('onboarding.agentsHint', 'Login to one or more AI coding assistants. All are optional.')}
        </p>
      </div>

      <div className="space-y-3">
        {providerCards.map((providerCard) => (
          <AgentConnectionCard
            key={providerCard.provider}
            provider={providerCard.provider}
            title={providerCard.title}
            status={providerStatuses[providerCard.provider]}
            connectedClassName={providerCard.connectedClassName}
            iconContainerClassName={providerCard.iconContainerClassName}
            loginButtonClassName={providerCard.loginButtonClassName}
            onLogin={() => onOpenProviderLogin(providerCard.provider)}
          />
        ))}
      </div>

      <div className="pt-2 text-center text-sm text-muted-foreground">
        <p>{t('onboarding.later', 'You can configure these later in Settings.')}</p>
      </div>
    </div>
  );
}
