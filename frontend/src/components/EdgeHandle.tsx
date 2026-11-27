/** The collapse/expand handle for a side panel: a slim tab with double chevrons at the vertical middle of the
 * panel's edge. The chevrons point the way the panel will move (« hides the channel list, » shows it). */
export function EdgeHandle({ side, open, label, title, onClick }: {
  side: "left" | "right"; open: boolean; label: string; title?: string; onClick: () => void;
}) {
  const pointsLeft = side === "left" ? open : !open;
  return (
    <button className={`edge-handle ${side}`} onClick={onClick} aria-label={label} title={title ?? label} aria-expanded={open}>
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.25" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        {pointsLeft
          ? <><path d="m11 17-5-5 5-5" /><path d="m18 17-5-5 5-5" /></>
          : <><path d="m6 17 5-5-5-5" /><path d="m13 17 5-5-5-5" /></>}
      </svg>
    </button>
  );
}
