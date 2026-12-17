import type { ConfirmActionType, FileStatusCode, GitStatusGroupEntry } from '../types/types';

export const DEFAULT_BRANCH = 'main';
export const RECENT_COMMITS_LIMIT = 10;

export const FILE_STATUS_GROUPS: GitStatusGroupEntry[] = [
  { key: 'modified', status: 'M' },
  { key: 'added', status: 'A' },
  { key: 'deleted', status: 'D' },
  { key: 'untracked', status: 'U' },
];

export const FILE_STATUS_LABELS: Record<FileStatusCode, string> = {
  M: 'Modified',
  A: 'Added',
  D: 'Deleted',
  U: 'Untracked',
};

export const FILE_STATUS_BADGE_CLASSES: Record<FileStatusCode, string> = {
  M: 'bg-yellow-100 text-yellow-700 border-yellow-200',
  A: 'bg-green-100 text-green-700 border-green-200',
  D: 'bg-red-100 text-red-700 border-red-200',
  U: 'bg-muted text-muted-foreground border-border',
};

export const CONFIRMATION_TITLES: Record<ConfirmActionType, string> = {
  discard: 'Discard Changes',
  delete: 'Delete File',
  commit: 'Confirm Action',
  pull: 'Confirm Pull',
  push: 'Confirm Push',
  publish: 'Publish Branch',
  revertLocalCommit: 'Revert Local Commit',
  deleteBranch: 'Delete Branch',
};

export const CONFIRMATION_ACTION_LABELS: Record<ConfirmActionType, string> = {
  discard: 'Discard',
  delete: 'Delete',
  commit: 'Confirm',
  pull: 'Pull',
  push: 'Push',
  publish: 'Publish',
  revertLocalCommit: 'Revert Commit',
  deleteBranch: 'Delete',
};

export const CONFIRMATION_BUTTON_CLASSES: Record<ConfirmActionType, string> = {
  discard: 'bg-red-600 hover:bg-red-700',
  delete: 'bg-red-600 hover:bg-red-700',
  commit: 'bg-primary hover:bg-primary/90',
  pull: 'bg-green-600 hover:bg-green-700',
  push: 'bg-orange-600 hover:bg-orange-700',
  publish: 'bg-purple-600 hover:bg-purple-700',
  revertLocalCommit: 'bg-yellow-600 hover:bg-yellow-700',
  deleteBranch: 'bg-red-600 hover:bg-red-700',
};

export const CONFIRMATION_ICON_CONTAINER_CLASSES: Record<ConfirmActionType, string> = {
  discard: 'bg-red-100',
  delete: 'bg-red-100',
  commit: 'bg-yellow-100',
  pull: 'bg-yellow-100',
  push: 'bg-yellow-100',
  publish: 'bg-yellow-100',
  revertLocalCommit: 'bg-yellow-100',
  deleteBranch: 'bg-red-100',
};

export const CONFIRMATION_ICON_CLASSES: Record<ConfirmActionType, string> = {
  discard: 'text-red-600',
  delete: 'text-red-600',
  commit: 'text-yellow-600',
  pull: 'text-yellow-600',
  push: 'text-yellow-600',
  publish: 'text-yellow-600',
  revertLocalCommit: 'text-yellow-600',
  deleteBranch: 'text-red-600',
};
