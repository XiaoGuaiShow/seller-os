export const CODE_EDITOR_STORAGE_KEYS = {
  wordWrap: 'codeEditorWordWrap',
  showMinimap: 'codeEditorShowMinimap',
  lineNumbers: 'codeEditorLineNumbers',
} as const;

export const CODE_EDITOR_DEFAULTS = {
  wordWrap: false,
  minimapEnabled: true,
  showLineNumbers: true,
} as const;

export const CODE_EDITOR_SETTINGS_CHANGED_EVENT = 'codeEditorSettingsChanged';
