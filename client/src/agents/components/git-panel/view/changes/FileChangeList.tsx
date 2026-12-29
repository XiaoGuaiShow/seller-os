import { FILE_STATUS_GROUPS } from '../../constants/constants';
import type { FileStatusCode, GitDiffMap, GitStatusResponse } from '../../types/types';
import FileChangeItem from './FileChangeItem';

type FileChangeListProps = {
  gitStatus: GitStatusResponse;
  gitDiff: GitDiffMap;
  expandedFiles: Set<string>;
  selectedFiles: Set<string>;
  filePaths?: Set<string>;
  onToggleSelected: (filePath: string) => void;
  onToggleExpanded: (filePath: string) => void;
  onOpenFile: (filePath: string) => void;
  onRequestFileAction: (filePath: string, status: FileStatusCode) => void;
};

export default function FileChangeList({
  gitStatus,
  gitDiff,
  expandedFiles,
  selectedFiles,
  filePaths,
  onToggleSelected,
  onToggleExpanded,
  onOpenFile,
  onRequestFileAction,
}: FileChangeListProps) {
  return (
    <>
      {FILE_STATUS_GROUPS.map(({ key, status }) =>
        (gitStatus[key] || [])
          .filter((filePath) => !filePaths || filePaths.has(filePath))
          .map((filePath) => (
            <FileChangeItem
              key={filePath}
              filePath={filePath}
              status={status}
              isExpanded={expandedFiles.has(filePath)}
              isSelected={selectedFiles.has(filePath)}
              diff={gitDiff[filePath]}
              onToggleSelected={onToggleSelected}
              onToggleExpanded={onToggleExpanded}
              onOpenFile={onOpenFile}
              onRequestFileAction={onRequestFileAction}
            />
          )),
      )}
    </>
  );
}
