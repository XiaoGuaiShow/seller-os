import { accountLocal } from '../../../../lib/accountStorage';
import type { ClaudeSettings } from '../types/types';

export const CLAUDE_SETTINGS_KEY = 'claude-settings';

// Quota errors must not remove unsent drafts belonging to this or another account.
export const safeLocalStorage = {
  setItem(key: string, value: string) {
    try { accountLocal.setItem(key, value); }
    catch (error) { console.error('Failed to save chat settings or draft', error); }
  },
  getItem(key: string): string | null {
    try { return accountLocal.getItem(key); }
    catch { return null; }
  },
  removeItem(key: string) {
    try { accountLocal.removeItem(key); }
    catch (error) { console.error('Failed to clear chat settings or draft', error); }
  },
};

export function getClaudeSettings(): ClaudeSettings {
  const raw = safeLocalStorage.getItem(CLAUDE_SETTINGS_KEY);
  if (!raw) {
    return {
      allowedTools: [],
      disallowedTools: [],
      skipPermissions: false,
      projectSortOrder: 'date',
    };
  }

  try {
    const parsed = JSON.parse(raw);
    return {
      ...parsed,
      allowedTools: Array.isArray(parsed.allowedTools) ? parsed.allowedTools : [],
      disallowedTools: Array.isArray(parsed.disallowedTools) ? parsed.disallowedTools : [],
      skipPermissions: Boolean(parsed.skipPermissions),
      projectSortOrder: parsed.projectSortOrder || 'date',
    };
  } catch {
    return {
      allowedTools: [],
      disallowedTools: [],
      skipPermissions: false,
      projectSortOrder: 'date',
    };
  }
}
