// All unreviewed New cards stay visible across checks, including low matches.
import { createContext, useContext, useEffect, useMemo, useState, type ReactNode } from "react";
import { Link, useNavigate } from "react-router-dom";
import {
  DndContext, DragOverlay, PointerSensor, useDraggable, useDroppable, useSensor, useSensors,
  type DragEndEvent, type DragStartEvent,
} from "@dnd-kit/core";
import { Check, Ban, ChevronDown, ChevronRight, History, Loader2, RefreshCw, RotateCcw } from "lucide-react";
import { api, useData } from "../api";
import { ScoreRing, SOURCE_LABEL } from "../components/ui";
import { UndoBar, declineLabel } from "../components/decline";
import { STAGES, type Card, type DeclineReason, type IngestTask, type Stage } from "../types";

// GOTCHA: the browser fires a click on pointer-up after a drag; ignore clicks right after a drop
// so dropping a card doesn't also open it.
let lastDrop = 0;

// Keep in sync with rescore_min_score in config/ingest.yaml.
const LOW_MATCH = 60;

const LABEL: Record<Stage, string> = {
  new: "New", shortlisted: "Shortlisted", applied: "Applied", interview: "Interview",
  offer: "Offer", rejected: "Rejected", closed: "Closed", declined: "Declined",
};

/** Moves a card to another stage; provided by the page, used by the buttons on each card. */
const MoveCard = createContext<(card: Card, to: Stage) => void>(() => {});

const ReviewCard = createContext<(card: Card) => Promise<void>>(async () => {});

function ReviewAction({ card }: { card: Card }) {
  const review = useContext(ReviewCard);
  const [busy, setBusy] = useState(false);
  const label = card.fresh ? "Mark reviewed" : "Mark unread";
  return (
    <button className="card-action" disabled={busy}
      aria-label={`${label} · ${card.title} at ${card.company}`}
      onPointerDown={(e) => e.stopPropagation()}
      onClick={(e) => {
        e.stopPropagation();
        setBusy(true);
        void review(card).finally(() => setBusy(false));
      }}>
      {card.fresh ? <Check size={12} /> : <RotateCcw size={12} />}{label}
    </button>
  );
}

function CardAction({ card }: { card: Card }) {
  const move = useContext(MoveCard);
  const declined = card.stage === "declined";
  if (!declined && card.stage !== "new" && card.stage !== "shortlisted") return null;
  return (
    <button
      className="card-action"
      aria-label={`${declined ? "Restore" : "Decline"} ${card.title} at ${card.company}`}
      // GOTCHA: the card itself listens for drags and clicks; keep both away from the button.
      onPointerDown={(e) => e.stopPropagation()}
      onClick={(e) => { e.stopPropagation(); move(card, declined ? "new" : "declined"); }}
    >
      {declined ? <RotateCcw size={12} /> : <Ban size={12} />}
      {declined ? "Restore" : "Decline"}
    </button>
  );
}

function JobCard({ card, overlay = false }: { card: Card; overlay?: boolean }) {
  const { attributes, listeners, setNodeRef, isDragging } = useDraggable({ id: card.id, disabled: overlay });
  const navigate = useNavigate();
  const busy = card.task?.status === "running";
  return (
    <div
      ref={setNodeRef} {...listeners} {...attributes}
      className={`card ${isDragging ? "dragging" : ""} ${card.status === "closed" ? "closed" : ""}`}
      // A click (not a drag) opens the job. dnd-kit only starts a drag after 6px of movement.
      onClick={() => {
        if (Date.now() - lastDrop > 300) navigate(`/jobs/${encodeURIComponent(card.id)}`);
      }}
    >
      <div style={{ minWidth: 0 }}>
        <div className="co">{card.company}</div>
        <div className="role">{card.title}</div>
        <div className="meta">
          {card.location && <span className="loc" title={card.location}>{card.location}</span>}
          {card.pay && <span className="num">{card.pay}</span>}
          <span className="faint">{SOURCE_LABEL[card.source] ?? card.source}</span>
        </div>
      </div>
      <ScoreRing score={card.fit_score} verdict={card.verdict} />
      <div className="card-foot">
        <div className="chips">
          {card.stage === "new" && card.fresh && <span className="tag tag-accent">Unread</span>}
          {card.stage === "new" && card.fit_score !== null && card.fit_score < LOW_MATCH && <span className="tag">Low match</span>}
          {card.stage === "declined" && card.decline_reason && <span className="tag">{declineLabel(card.decline_reason)}</span>}
          {card.too_senior && card.stage === "new" && <span className="tag tag-warn" title="The title names a senior level">Too senior</span>}
          {card.top_gap && <span className="tag" title={`Top gap: ${card.top_gap}`}>Gap: {card.top_gap}</span>}
          {card.status === "closed" && <span className="tag tag-bad">Posting closed</span>}
          {card.tailor_status === "awaiting_review" && <span className="tag tag-accent">Drafts ready</span>}
          {card.tailor_status === "rendered" && <span className="tag tag-ok">PDFs ready</span>}
          {busy && <span className="tag"><Loader2 size={11} className="spin" />{card.task?.kind}</span>}
        </div>
        {!overlay && <CardAction card={card} />}
      </div>
      {!overlay && card.stage === "new" && <ReviewAction card={card} />}
    </div>
  );
}

function Group({ label, icon, cards }: { label: string; icon: ReactNode; cards: Card[] }) {
  const [open, setOpen] = useState(false);
  return (
    <div className="history">
      <button className="history-head" onClick={() => setOpen(!open)} aria-expanded={open}>
        {open ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
        {icon}
        {label}
        <span className="num">{cards.length}</span>
      </button>
      {open && <div className="history-body">{cards.map((c) => <JobCard key={c.id} card={c} />)}</div>}
    </div>
  );
}

function Column({ stage, cards, declined }: { stage: Stage; cards: Card[]; declined: Card[] }) {
  const { setNodeRef, isOver } = useDroppable({ id: stage });
  const isNew = stage === "new";
  const current = isNew ? cards.filter((c) => c.fresh) : cards;
  const past = isNew ? cards.filter((c) => !c.fresh) : [];
  return (
    <section ref={setNodeRef} className={`col ${isOver ? "over" : ""}`} aria-label={LABEL[stage]}>
      <div className="col-head">
        <span>{LABEL[stage]}</span>
        <span className="num">{current.length}</span>
      </div>
      <div className="col-body">
        {current.length ? current.map((c) => <JobCard key={c.id} card={c} />)
          : <div className="empty-col">{stage === "new" ? "No jobs awaiting review" : "Drop here"}</div>}
        {past.length > 0 && <Group label="History" icon={<History size={14} />} cards={past} />}
        {isNew && declined.length > 0 && <Group label="Declined" icon={<Ban size={14} />} cards={declined} />}
      </div>
    </section>
  );
}

function useJobCheck(onDone: () => void) {
  const [task, setTask] = useState<IngestTask | null>(null);
  const [startError, setStartError] = useState<string | null>(null);
  const running = task?.status === "running";

  useEffect(() => {
    api.ingestStatus().then(setTask).catch(() => {});
  }, []);
  useEffect(() => {
    if (!running) return;
    // A check fetches every source, then scores the top N: usually 1 to 5 minutes.
    const timer = setInterval(async () => {
      try {
        const t = await api.ingestStatus();
        setTask(t);
        if (t?.status !== "running") onDone();
      } catch { /* keep polling */ }
    }, 4000);
    return () => clearInterval(timer);
  }, [running, onDone]);

  const start = async () => {
    setStartError(null);
    try {
      await api.startIngest();
      setTask(await api.ingestStatus());
    } catch (e) {
      setStartError(e instanceof Error ? e.message : String(e));
    }
  };
  return { task, running, start, startError };
}

function checkNote(t: IngestTask | null): string | null {
  if (!t || t.status !== "done" || !t.result) return null;
  const r = t.result;
  return `Last check: ${r.new} new postings, ${r.scored} scored, ${r.rescored} rescored, $${r.spend_usd.toFixed(3)} spent.`;
}

export default function Pipeline() {
  const { data, error, setData, reload } = useData(api.jobs, [], {
    intervalMs: 5000,
    shouldPoll: (d) => d.some((c) => c.task?.status === "running"),
  });
  const [dragging, setDragging] = useState<Card | null>(null);
  const [moveError, setMoveError] = useState<string | null>(null);
  const [undo, setUndo] = useState<{ card: Card; reason: DeclineReason | null } | null>(null);
  const check = useJobCheck(reload);
  const activity = useData(api.activity, [check.task?.status]);
  const when = (value: string | null) => value ? new Date(value).toLocaleString() : "Never";
  const sensors = useSensors(useSensor(PointerSensor, { activationConstraint: { distance: 6 } }));

  const columns = useMemo(() => {
    const by = Object.fromEntries([...STAGES, "declined"].map((s) => [s, [] as Card[]])) as Record<Stage, Card[]>;
    for (const c of data ?? []) by[c.stage]?.push(c);
    return by;
  }, [data]);

  const onStart = (e: DragStartEvent) => setDragging((data ?? []).find((c) => c.id === e.active.id) ?? null);
  // Functional updates, so a quick second move isn't undone when an earlier one fails.
  const patch = (id: string, p: Partial<Card>) =>
    setData((d) => (d ?? []).map((c) => (c.id === id ? { ...c, ...p } : c)));
  const review = async (card: Card) => {
    try {
      await api.reviewCard(card.id, card.fresh);
      patch(card.id, { fresh: !card.fresh });
      setMoveError(null);
    } catch (err) {
      setMoveError(`Could not update review for ${card.company}: ${err instanceof Error ? err.message : err}`);
    }
  };
  const move = async (card: Card, to: Stage, reason: DeclineReason | null = null) => {
    patch(card.id, { stage: to, fresh: to === "new", decline_reason: reason });
    try {
      await api.setStage(card.id, to, reason);
      setMoveError(null);
      // Restoring also brings back reposts declined with it, which only the server knows about.
      if (card.stage === "declined" && to !== "declined") void reload();
      return true;
    } catch (err) {
      patch(card.id, { stage: card.stage, fresh: card.fresh, decline_reason: card.decline_reason });
      setMoveError(`Could not move ${card.company}: ${err instanceof Error ? err.message : err}`);
      return false;
    }
  };
  const moveFromButton = (card: Card, to: Stage) => {
    setUndo(to === "declined" ? { card, reason: null } : null);
    void move(card, to).then((ok) => { if (!ok) setUndo((u) => (u?.card.id === card.id ? null : u)); });
  };
  const pickReason = (reason: DeclineReason | null) => {
    if (!undo) return;
    const { card, reason: before } = undo;
    setUndo({ card, reason });
    void move({ ...card, stage: "declined", decline_reason: before }, "declined", reason);
  };
  const undoDecline = () => {
    if (!undo) return;
    setUndo(null);
    void move({ ...undo.card, stage: "declined", decline_reason: undo.reason }, undo.card.stage);
  };

  const onEnd = (e: DragEndEvent) => {
    setDragging(null);
    lastDrop = Date.now();
    const to = e.over?.id as Stage | undefined;
    const card = (data ?? []).find((c) => c.id === e.active.id);
    if (!to || !card || card.stage === to) return;
    setUndo((u) => (u?.card.id === card.id ? null : u));
    void move(card, to);
  };

  const scored = (data ?? []).filter((c) => c.stage !== "declined" && c.fit_score !== null).length;
  return (
    <div className="page" style={{ maxWidth: "none" }}>
      <div className="page-head">
        <div>
          <h1>Pipeline</h1>
          <p>
            {data ? `${data.length - columns.declined.length} jobs, ${scored} scored. ` : ""}Drag cards between stages. Click a card for detail.
          </p>
          {activity.data && <p className="muted">
            Last full collection {when(activity.data.collected)} · Last job scored {when(activity.data.scored)}
            {activity.data.latest_status === "partial" && " · Some feeds unavailable. See Ops."}
            {activity.data.latest_status === "failed" && " · Ingestion failed. See Ops."}
          </p>}
          {activity.error && <p>Ingestion history unavailable</p>}
        </div>
        <div style={{ display: "flex", gap: 8 }}>
          <button onClick={check.start} disabled={check.running} title="Fetch every source and score the best matches">
            {check.running ? <Loader2 size={14} className="spin" /> : <RefreshCw size={14} />}
            {check.running ? "Checking…" : "Check for jobs"}
          </button>
          <Link className="btn btn-primary" to="/add">Add job</Link>
        </div>
      </div>
      {check.startError && <div className="notice notice-bad" style={{ marginBottom: 12 }}>Could not start a check: {check.startError}</div>}
      {check.task?.status === "failed" && <div className="notice notice-bad" style={{ marginBottom: 12 }}>Job check failed: {check.task.error}</div>}
      {checkNote(check.task) && <p className="muted" style={{ margin: "-8px 0 12px" }}>{checkNote(check.task)}</p>}
      {error && <div className="notice notice-bad">Could not load jobs: {error}</div>}
      {moveError && <div className="notice notice-bad" style={{ marginBottom: 12 }}>{moveError}</div>}
      {!data && !error && <div className="muted">Loading…</div>}
      {data && (
        <ReviewCard.Provider value={review}>
        <MoveCard.Provider value={moveFromButton}>
        <DndContext sensors={sensors} onDragStart={onStart} onDragEnd={onEnd} onDragCancel={() => setDragging(null)}>
          <div className="board">
            {STAGES.map((s) => <Column key={s} stage={s} cards={columns[s]} declined={columns.declined} />)}
          </div>
          <DragOverlay>{dragging ? <JobCard card={dragging} overlay /> : null}</DragOverlay>
        </DndContext>
        </MoveCard.Provider>
        </ReviewCard.Provider>
      )}
      {undo && (
        <UndoBar
          key={undo.card.id} title={`${undo.card.title} at ${undo.card.company}`} reason={undo.reason}
          onPick={pickReason} onUndo={undoDecline} onClose={() => setUndo(null)}
        />
      )}
    </div>
  );
}
