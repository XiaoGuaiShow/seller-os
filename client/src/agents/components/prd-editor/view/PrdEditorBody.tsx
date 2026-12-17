import { useMemo } from 'react';
import { markdown } from '@codemirror/lang-markdown';
import { EditorView } from '@codemirror/view';
import CodeMirror from '@uiw/react-codemirror';
import MarkdownPreview from '../../code-editor/view/subcomponents/markdown/MarkdownPreview';

type PrdEditorBodyProps = {
  content: string;
  onContentChange: (nextContent: string) => void;
  previewMode: boolean;
  wordWrap: boolean;
};

export default function PrdEditorBody({
  content,
  onContentChange,
  previewMode,
  wordWrap,
}: PrdEditorBodyProps) {
  const extensions = useMemo(
    () => [markdown(), ...(wordWrap ? [EditorView.lineWrapping] : [])],
    [wordWrap],
  );

  if (previewMode) {
    return (
      <div className="prose prose-gray h-full max-w-none overflow-y-auto p-6">
        <MarkdownPreview content={content} />
      </div>
    );
  }

  return (
    <CodeMirror
      value={content}
      onChange={onContentChange}
      extensions={extensions}
      height="100%"
      style={{
        fontSize: 'var(--type-body)',
        height: '100%',
      }}
      basicSetup={{
        lineNumbers: true,
        foldGutter: true,
        dropCursor: false,
        allowMultipleSelections: false,
        indentOnInput: true,
        bracketMatching: true,
        closeBrackets: true,
        autocompletion: true,
        highlightSelectionMatches: true,
        searchKeymap: true,
      }}
    />
  );
}
