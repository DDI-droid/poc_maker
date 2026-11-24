import { useEffect, useRef, useState } from "react";

/** Inline rename: Enter or clicking away saves, Esc cancels. */
export function NameEditor({ value, onSave, onDone }: {
  value: string; onSave: (name: string) => Promise<void> | void; onDone: () => void;
}) {
  const [text, setText] = useState(value);
  const ref = useRef<HTMLInputElement>(null);
  const finished = useRef(false);
  useEffect(() => { ref.current?.select(); }, []);
  const finish = async (save: boolean) => {
    if (finished.current) return;  // Enter, then the blur from unmounting: save once
    finished.current = true;
    const name = text.trim();
    if (save && name && name !== value) await onSave(name);
    onDone();
  };
  return (
    <input ref={ref} className="name-edit" value={text} maxLength={80} aria-label="Channel name" autoFocus
      onChange={(e) => setText(e.target.value)} onBlur={() => finish(true)} onClick={(e) => e.stopPropagation()}
      onKeyDown={(e) => {
        if (e.key === "Enter") { e.preventDefault(); finish(true); }
        if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); finish(false); }
      }} />
  );
}
