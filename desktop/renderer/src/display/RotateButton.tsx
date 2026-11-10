function RotateIcon() {
  return (
    <svg viewBox="0 0 16 16" aria-hidden="true">
      <path d="M13.2 7.2A5.2 5.2 0 1 1 8 2.8V1.2l2.4 2L8 5.2V3.6a3.6 3.6 0 1 0 3.6 3.6h1.6z" />
    </svg>
  );
}

export function RotateButton({
  rotation,
  onCycle,
}: {
  rotation: number;
  onCycle: () => void;
}) {
  return (
    <button
      type="button"
      className="cdm-rotate-btn cdm-glass"
      data-rotation={rotation}
      aria-label={`顺时针旋转90度，当前${rotation}度`}
      title={`旋转 ${rotation}°`}
      onPointerDown={(event) => event.stopPropagation()}
      onClick={onCycle}
    >
      <RotateIcon />
    </button>
  );
}
