// Decline pieces shared by the board and the job page: the reason picker and the board's undo bar.
import { useEffect, useState } from "react";
import { Undo2, X } from "lucide-react";
import { DECLINE_REASONS, type DeclineReason } from "../types";

const UNDO_MS = 8000;

export function declineLabel(reason: DeclineReason | "repost" | null | undefined): string | null {
  if (!reason) return null;
  return reason === "repost" ? "Repost" : DECLINE_REASONS[reason];
}

export function ReasonPicker({ value, onPick }: {
  value: DeclineReason | "repost" | null; onPick: (r: DeclineReason | null) => void;
}) {
  return (
    <div className="reasons" role="group" aria-label="Why? (optional)">
      {(Object.keys(DECLINE_REASONS) as DeclineReason[]).map((r) => (
        <button key={r} aria-pressed={value === r} onClick={() => onPick(value === r ? null : r)}>
          {DECLINE_REASONS[r]}
        </button>
      ))}
    </div>
  );
}

/** Closes itself after 8s, but not while the pointer or keyboard focus is on it. Give it a `key`
 *  per declined card so the countdown restarts. */
export function UndoBar({ title, reason, onPick, onUndo, onClose }: {
  title: string; reason: DeclineReason | null;
  onPick: (r: DeclineReason | null) => void; onUndo: () => void; onClose: () => void;
}) {
  const [held, setHeld] = useState(false);
  useEffect(() => {
    if (held) return;
    const timer = setTimeout(onClose, UNDO_MS);
    return () => clearTimeout(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [held, reason]);
  return (
    <div
      className="undo-bar" role="status"
      onMouseEnter={() => setHeld(true)} onMouseLeave={() => setHeld(false)}
      onFocus={() => setHeld(true)} onBlur={() => setHeld(false)}
    >
      <div className="undo-head">
        <span>Declined <b>{title}</b></span>
        <button onClick={onUndo}><Undo2 size={14} />Undo</button>
        <button className="btn-ghost icon-btn" onClick={onClose} aria-label="Dismiss"><X size={14} /></button>
      </div>
      <div className="undo-why"><span className="small muted">Why? (optional)</span><ReasonPicker value={reason} onPick={onPick} /></div>
    </div>
  );
}
