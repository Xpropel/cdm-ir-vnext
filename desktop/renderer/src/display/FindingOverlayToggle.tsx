export function FindingOverlayToggle({
  visible,
  count,
  hint,
  onToggle,
}: {
  visible: boolean;
  count: number;
  hint: string | null;
  onToggle: () => void;
}) {
  return (
    <div className="cdm-finding-tools" onPointerDown={(event) => event.stopPropagation()}>
      <button
        type="button"
        className="cdm-finding-toggle cdm-glass"
        data-on={visible}
        aria-pressed={visible}
        title={visible ? "隐藏问题标注" : "显示问题标注"}
        onClick={onToggle}
      >
        问题标注 {visible ? "开" : "关"}
        <span className="cdm-finding-toggle-count">{count}</span>
      </button>
      {hint ? <span className="cdm-finding-hint cdm-glass">{hint}</span> : null}
    </div>
  );
}
