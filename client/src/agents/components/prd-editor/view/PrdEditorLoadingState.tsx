export default function PrdEditorLoadingState() {
  return (
    <div className="fixed inset-0 z-[200] flex items-center justify-center agent-scrim">
      <div className="agent-workspace flex items-center justify-center bg-white p-8 rounded-lg">
        <div className="flex items-center gap-3">
          <div className="h-6 w-6 animate-spin rounded-full border-b-2 border-blue-600" />
          <span className="text-gray-900">Loading PRD...</span>
        </div>
      </div>
    </div>
  );
}
