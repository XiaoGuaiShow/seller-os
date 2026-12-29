import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { GitBranch, Mail, User } from 'lucide-react';

type GitConfigurationStepProps = {
  gitName: string;
  gitEmail: string;
  emailInvalid: boolean;
  isSubmitting: boolean;
  onGitNameChange: (value: string) => void;
  onGitEmailChange: (value: string) => void;
};

export default function GitConfigurationStep({
  gitName,
  gitEmail,
  emailInvalid,
  isSubmitting,
  onGitNameChange,
  onGitEmailChange,
}: GitConfigurationStepProps) {
  const { t } = useTranslation();
  const [emailTouched, setEmailTouched] = useState(false);
  const showEmailError = emailTouched && emailInvalid;
  return (
    <div className="space-y-6">
      <div className="mb-4 text-center">
        <div className="mx-auto mb-3 flex h-10 w-10 items-center justify-center rounded-full bg-blue-100">
          <GitBranch className="h-5 w-5 text-blue-600" />
        </div>
        <h2 className="mb-2 text-xl font-semibold text-foreground">{t('onboarding.gitTitle', 'Git Configuration')}</h2>
        <p className="text-muted-foreground">
          {t('onboarding.gitHint', 'Configure your git identity to ensure proper attribution for commits.')}
        </p>
      </div>

      <div className="space-y-4">
        <div>
          <label htmlFor="gitName" className="mb-2 flex items-center gap-2 text-sm font-medium text-foreground">
            <User className="h-4 w-4" />
            {t('onboarding.name', 'Git Name')} <span className="text-red-500">*</span>
          </label>
          <input
            type="text"
            id="gitName"
            value={gitName}
            onChange={(event) => onGitNameChange(event.target.value)}
            className="h-control w-full rounded-md border border-input bg-card px-3 text-label text-foreground focus:border-transparent focus:outline-none focus:ring-2 focus:ring-blue-500"
            placeholder="John Doe"
            required
            disabled={isSubmitting}
          />
          <p className="mt-1 text-xs text-muted-foreground">{t('onboarding.gitNameHint', 'Saved as `git config --global user.name`.')}</p>
        </div>

        <div>
          <label htmlFor="gitEmail" className="mb-2 flex items-center gap-2 text-sm font-medium text-foreground">
            <Mail className="h-4 w-4" />
            {t('onboarding.email', 'Git Email')} <span className="text-red-500">*</span>
          </label>
          <input
            type="email"
            id="gitEmail"
            onBlur={() => setEmailTouched(true)}
            aria-invalid={showEmailError}
            aria-describedby={showEmailError ? 'gitEmailError' : 'gitEmailHint'}
            value={gitEmail}
            onChange={(event) => onGitEmailChange(event.target.value)}
            className="h-control w-full rounded-md border border-input bg-card px-3 text-label text-foreground focus:border-transparent focus:outline-none focus:ring-2 focus:ring-blue-500"
            placeholder="john@example.com"
            required
            disabled={isSubmitting}
          />
          {showEmailError && (
            <p id="gitEmailError" role="alert" className="mt-1 text-xs text-destructive">
              {t('onboarding.invalid', 'Please enter a valid email address.')}
            </p>
          )}
          <p id="gitEmailHint" className="mt-1 text-xs text-muted-foreground">{t('onboarding.gitEmailHint', 'Saved as `git config --global user.email`.')}</p>
        </div>
      </div>
    </div>
  );
}
