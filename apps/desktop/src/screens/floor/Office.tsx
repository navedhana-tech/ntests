/**
 * The Office (docs/desktop/MANAGER-AND-OFFICE.md, phase 8): the Floor drawn as a room you look down on, one desk per staff
 * member, from the same live data as the List (`useLive`, `staffNow`). Every movement is a real event: typing while they
 * work, a speech bubble when they say something, a raised hand when they wait for you, a paper from the Project manager
 * when work is assigned, a card to the bug board when a ticket is filed. With reduced motion the states show as still
 * signs. Clicking a desk (or Enter on it) opens the Staff panel.
 */
import { useEffect, useMemo, useRef, useState, type KeyboardEvent } from "react";
import { useNavigate } from "react-router";
import { api } from "../../api/client";
import type { Agent, RunEvent } from "../../api/types";
import { useApp } from "../../components/Shell";
import { MANAGER, OPEN_ROLES, roleOf, STAFF_STATES, type Role, type StaffState } from "../../words";
import { nowDoing, say } from "../workorder/say";
import { staffNow, type Live, type StaffNow, type Watched } from "./live";
import { StaffPanel } from "./StaffPanel";

const W = 1000;
const ROOM_W = 188;
const ROOM_TOP = 96;
const SLOT_H = 130;
const ROWS = 4;
const H = ROOM_TOP + 24 + ROWS * SLOT_H;
const ROOMS = ["Management", "Discovery", "Testing", "Automation", "Contractors"] as const;
const DESK_OF: Record<string, (typeof ROOMS)[number]> = { learning: "Discovery", functional: "Testing", playwright: "Automation" };
const BOARD = { x: 770, y: 14, w: 214, h: 62 };
const SAYING_MS = 5000;
const QUIET = ["output", "summary", "artifact", "heartbeat"];
export const MANAGER_ID = "manager";

const reducedMotion = () => typeof window !== "undefined" && window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;

/** Where each desk is: its room, and its place in it. */
interface Desk {
  id: string;
  role: Role;
  x: number;
  y: number;
  agent?: Agent;
  open?: boolean;
}

function layout(agents: Agent[]): Desk[] {
  const byRoom: Record<string, Desk[]> = Object.fromEntries(ROOMS.map((r) => [r, []]));
  byRoom.Management.push({ id: MANAGER_ID, role: MANAGER, x: 0, y: 0 });
  for (const a of agents) byRoom[DESK_OF[a.id] ?? "Contractors"].push({ id: a.id, role: roleOf(a), agent: a, x: 0, y: 0 });
  const filled = new Set(agents.map((a) => roleOf(a).title.toLowerCase()));
  for (const r of OPEN_ROLES) {
    if (!filled.has(r.title.toLowerCase())) byRoom.Contractors.push({ id: `open:${r.title}`, role: { title: r.title, desk: r.desk, icon: r.icon, does: r.would }, x: 0, y: 0, open: true });
  }
  // ponytail: one column of up to 4 desks per room; more contractors than that are listed past the floor (phase 9 folds them into a room you open)
  return ROOMS.flatMap((room, i) => byRoom[room].slice(0, room === "Management" ? 1 : ROWS).map((d, j) => ({ ...d, x: 12 + i * (ROOM_W + 8) + 19, y: ROOM_TOP + 30 + j * SLOT_H })));
}

/** A staff member's sentence for a bubble, in the words the work order uses. */
function spoken(e: RunEvent): string {
  if (e.kind === "finding") return `I filed a ticket: ${e.text}`;
  if (e.kind === "approval_needed") return "May I? I need your OK.";
  if (e.kind === "hint") return `${e.by ?? "You"}: ${e.text}`;
  if (["flow_started", "flow_result", "visit", "page_opened", "model", "journey", "experiment"].includes(e.kind)) return nowDoing(e);
  return say(e).text;
}

const short = (text: string, n: number) => (text.length > n ? text.slice(0, n - 1).trimEnd() + "…" : text);

/** The latest picture a work order saved, loaded once per new picture. */
function useShot(w: Watched | undefined): string | undefined {
  const shots = w?.events.filter((e) => e.kind === "artifact" && e.artifact === "screenshot" && e.path) ?? [];
  const path = shots[shots.length - 1]?.path;
  const runId = w?.detail.run.id;
  const [src, setSrc] = useState<string>();
  useEffect(() => {
    if (!runId || !path) return setSrc(undefined);
    let alive = true;
    api.artifact(runId, path).then((url) => alive && setSrc(url), () => {});
    return () => {
      alive = false;
    };
  }, [runId, path]);
  return src;
}

interface Flight {
  key: string;
  kind: "paper" | "ticket";
  x: number;
  y: number;
  dx: number;
  dy: number;
}

export function Office({ live, now }: { live: Live; now: number }) {
  const { projects } = useApp();
  const navigate = useNavigate();
  const agents = useMemo(() => (live.agents ?? []).slice().sort((a, b) => Number(b.enabled) - Number(a.enabled)), [live.agents]);
  const desks = useMemo(() => layout(agents), [agents]);
  const [selected, setSelected] = useState<string>();
  const [flights, setFlights] = useState<Flight[]>([]);
  const [hidden, setHidden] = useState(typeof document !== "undefined" && document.hidden);
  const seen = useRef<Record<string, number>>({});
  const flown = useRef(new Set<string>()); // each event moves something once, however often its list is fetched again
  const client = (id: string) => projects.find((p) => p.project.id === id)?.project.name ?? "a removed client";
  const managerBusy = live.plans.some((p) => p.running && p.name.startsWith("Test plan"));

  // Animations stop while the window is hidden: nobody is watching
  useEffect(() => {
    const onChange = () => setHidden(document.hidden);
    document.addEventListener("visibilitychange", onChange);
    return () => document.removeEventListener("visibilitychange", onChange);
  }, []);

  // New events that move something across the room: the manager's assignment, a ticket to the board
  useEffect(() => {
    const centre = (id: string) => desks.find((d) => d.id === id);
    const added: Flight[] = [];
    for (const w of Object.values(live.watched)) {
      const { run } = w.detail;
      const from = seen.current[run.id] ?? (now - new Date(run.startedAt).getTime() < 20_000 ? 0 : w.events.length);
      seen.current[run.id] = w.events.length;
      const desk = centre(run.agentId);
      if (!desk || reducedMotion()) continue;
      w.events.slice(from).forEach((e) => {
        const key = `${run.id}|${e.kind}|${e.at ?? ""}|${e.text}`;
        if (flown.current.has(key)) return;
        flown.current.add(key);
        if (e.kind === "finding") added.push({ key, kind: "ticket", x: desk.x + 75, y: desk.y + 20, dx: BOARD.x + 100 - desk.x - 75, dy: BOARD.y + 30 - desk.y - 20 });
        const manager = centre(MANAGER_ID);
        if (e.kind === "hint" && e.by === "Project manager" && manager) {
          added.push({ key, kind: "paper", x: manager.x + 75, y: manager.y + 50, dx: desk.x - manager.x, dy: desk.y - manager.y });
        }
      });
    }
    if (added.length) {
      setFlights((f) => [...f, ...added]);
      const keys = new Set(added.map((a) => a.key));
      window.setTimeout(() => setFlights((f) => f.filter((x) => !keys.has(x.key))), 1400);
    }
  }, [live.watched, desks, now]);

  const states = new Map<string, StaffNow>(agents.map((a) => [a.id, staffNow(a, live, now)]));
  const tickets = projects.reduce((n, p) => n + p.openFindings, 0);
  const asking = agents.filter((a) => states.get(a.id)?.state === "waiting_you");
  const open = (d: Desk) => (d.open ? navigate("/team") : setSelected(d.id));
  const onKey = (d: Desk) => (e: KeyboardEvent) => {
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      open(d);
    }
  };
  const chosen = desks.find((d) => d.id === selected);

  return (
    <div className={`office-wrap${chosen ? " with-panel" : ""}`}>
      <svg className={`office${hidden ? " paused" : ""}`} viewBox={`0 0 ${W} ${H}`} role="group" aria-label="The office: one desk per staff member">
        <rect className="office-floor" x={0} y={0} width={W} height={H} rx={14} />
        {/* The wall: the bug board */}
        <g className="office-board" role="button" tabIndex={0} aria-label={`Bug board: ${tickets} new ticket${tickets === 1 ? "" : "s"}`}
          onClick={() => navigate("/tickets")} onKeyDown={(e) => (e.key === "Enter" || e.key === " ") && navigate("/tickets")}>
          <rect x={BOARD.x} y={BOARD.y} width={BOARD.w} height={BOARD.h} rx={6} />
          <text x={BOARD.x + 12} y={BOARD.y + 22} className="office-label">Bug board</text>
          <text x={BOARD.x + 12} y={BOARD.y + 44} className="office-small">{tickets} new ticket{tickets === 1 ? "" : "s"}</text>
          {Array.from({ length: Math.min(tickets, 6) }, (_, n) => (
            <rect key={n} className="office-ticket" x={BOARD.x + 120 + (n % 3) * 28} y={BOARD.y + 10 + Math.floor(n / 3) * 24} width={22} height={18} rx={2} />
          ))}
        </g>
        <text x={24} y={50} className="office-title">{live.runs?.some((r) => r.status === "running") ? "The team at work" : "The office"}</text>
        {ROOMS.map((room, i) => (
          <g key={room}>
            <rect className="office-room" x={12 + i * (ROOM_W + 8)} y={ROOM_TOP} width={ROOM_W} height={H - ROOM_TOP - 12} rx={10} />
            <text className="office-room-name" x={24 + i * (ROOM_W + 8)} y={ROOM_TOP + 20}>{room}</text>
          </g>
        ))}
        {/* The Project manager's meeting table, where requirements are handed over */}
        <g className="office-table" aria-hidden="true">
          <rect x={12 + 40} y={ROOM_TOP + 30 + SLOT_H + 20} width={110} height={56} rx={28} />
          {[0, 1, 2].map((n) => <circle key={n} cx={12 + 62 + n * 33} cy={ROOM_TOP + 30 + SLOT_H + 12} r={7} />)}
          {[0, 1, 2].map((n) => <circle key={n} cx={12 + 62 + n * 33} cy={ROOM_TOP + 30 + SLOT_H + 84} r={7} />)}
          <text x={12 + 56} y={ROOM_TOP + 30 + SLOT_H + 120} className="office-small">Requirements</text>
        </g>
        {desks.map((d) => {
          if (d.open) return <OpenDesk key={d.id} d={d} onOpen={() => open(d)} onKey={onKey(d)} />;
          if (d.id === MANAGER_ID) {
            return <DeskView key={d.id} d={d} state={managerBusy ? "working" : "free"} label={`Project manager, ${managerBusy ? "following up a test plan" : "free: hand over requirements on a client's Requirements tab"}`}
              selected={selected === d.id} onOpen={() => open(d)} onKey={onKey(d)} sub={managerBusy ? "Following up" : "Free"} />;
          }
          const s = states.get(d.id)!;
          const job = s.jobs[0];
          const doing = s.state === "waiting_you" ? "Waiting for your OK" : job ? nowDoing([...job.events].reverse().find((e) => !QUIET.includes(e.kind))) : "";
          const where = job ? `, working on ${client(job.detail.run.projectId)}: ${doing}` : s.line ? `, waiting for the ${roleOf(s.line.before).title}` : "";
          return (
            <DeskView key={d.id} d={d} state={s.state} job={job} client={job ? client(job.detail.run.projectId) : undefined} now={now}
              label={`${d.role.title}, ${STAFF_STATES[s.state].label.toLowerCase()}${where}`} selected={selected === d.id}
              sub={s.line ? `Next after the ${roleOf(s.line.before).title}` : STAFF_STATES[s.state].label}
              reason={s.state === "cant_work" ? (d.agent?.checks.find((c) => !c.ok)?.fix || "A ready check fails") : undefined}
              onOpen={() => open(d)} onKey={onKey(d)} />
          );
        })}
        {flights.map((f) => (
          <rect key={f.key} className={`office-flight office-flight-${f.kind}`} x={f.x - 8} y={f.y - 6} width={16} height={12} rx={2}
            style={{ ["--dx" as string]: `${f.dx}px`, ["--dy" as string]: `${f.dy}px` }} />
        ))}
      </svg>
      <div className="visually-hidden" aria-live="polite">{asking.map((a) => `${roleOf(a).title} is waiting for your OK.`).join(" ")}</div>
      {chosen && <StaffPanel key={chosen.id} role={chosen.role} agent={chosen.agent} manager={chosen.id === MANAGER_ID}
        staff={chosen.agent ? states.get(chosen.id) : undefined} live={live} onClose={() => {
          setSelected(undefined);
          (document.querySelector(`g.desk[data-id="${CSS.escape(chosen.id)}"]`) as SVGGElement | null)?.focus();
        }} />}
    </div>
  );
}

function DeskView({ d, state, job, client, now = 0, label, sub, reason, selected, onOpen, onKey }: {
  d: Desk;
  state: StaffState;
  job?: Watched;
  client?: string;
  now?: number;
  label: string;
  sub: string;
  reason?: string;
  selected: boolean;
  onOpen: () => void;
  onKey: (e: KeyboardEvent) => void;
}) {
  const Icon = d.role.icon;
  const shot = useShot(job);
  const last = job ? [...job.events].reverse().find((e) => !QUIET.includes(e.kind)) : undefined;
  // A bubble for a few seconds after each thing they say; while waiting for you, it stays
  const [saidAt, setSaidAt] = useState(0);
  const lastKey = last ? `${job?.detail.run.id}-${job?.events.lastIndexOf(last)}` : "";
  useEffect(() => {
    if (lastKey) setSaidAt(Date.now());
  }, [lastKey]);
  const bubble = state === "waiting_you" ? "May I? I need your OK." : last && now - saidAt < SAYING_MS ? spoken(last) : "";
  const tone = STAFF_STATES[state].tone;
  return (
    <g data-id={d.id} className={`desk desk-${state}${selected ? " desk-selected" : ""}`} transform={`translate(${d.x} ${d.y})`} role="button" tabIndex={0}
      aria-label={label} aria-pressed={selected} onClick={onOpen} onKeyDown={onKey}>
      <title>{label}</title>
      <rect className="desk-hit" x={-8} y={-10} width={166} height={SLOT_H - 6} rx={10} />
      <rect className="desk-top" x={10} y={34} width={130} height={30} rx={5} />
      <rect className="desk-monitor" x={48} y={4} width={54} height={34} rx={3} />
      {shot && state !== "off" ? <image href={shot} x={51} y={7} width={48} height={28} preserveAspectRatio="xMidYMin slice" />
        : <rect className={`desk-screen${job ? " on" : ""}`} x={51} y={7} width={48} height={28} rx={2} />}
      <circle className={`desk-lamp${state === "off" ? "" : " on"}`} cx={128} cy={44} r={5} />
      {client && (
        <g className="desk-folder">
          <rect x={16} y={40} width={44} height={18} rx={2} />
          <text x={20} y={53}>{short(client, 7)}</text>
        </g>
      )}
      {/* The staff member: a figure at the desk, the role's badge, never a face */}
      <g className={`figure${state === "free" ? " leaning" : ""}${state === "working" ? " typing" : ""}`}>
        <ellipse className="figure-body" cx={75} cy={84} rx={18} ry={9} />
        <circle className="figure-head" cx={75} cy={74} r={9} />
        {state === "working" && <><circle className="figure-hand l" cx={62} cy={66} r={3.5} /><circle className="figure-hand r" cx={88} cy={66} r={3.5} /></>}
        {state === "waiting_you" && <line className="figure-arm" x1={88} y1={80} x2={98} y2={52} />}
      </g>
      <g className={`desk-badge tone-${tone}`}>
        <circle cx={100} cy={88} r={9} />
        <Icon x={94} y={82} width={12} height={12} aria-hidden="true" />
      </g>
      {state === "stuck" && <g className="desk-alert"><circle cx={75} cy={-6} r={9} /><text x={75} y={-2} textAnchor="middle">!</text></g>}
      {state === "cant_work" && <g className="desk-sign"><rect x={104} y={-6} width={44} height={16} rx={3} /><text x={126} y={6} textAnchor="middle">Fix me</text><title>{reason}</title></g>}
      <text className="desk-name" x={75} y={110} textAnchor="middle">{short(d.role.title, 22)}</text>
      <text className={`desk-state tone-${tone}`} x={75} y={123} textAnchor="middle">{short(sub, 30)}</text>
      {bubble && (
        <foreignObject x={-12} y={-52} width={174} height={50} className={`bubble-wrap${state === "waiting_you" ? " asking" : ""}`}>
          <div className="bubble">{short(bubble, 90)}</div>
        </foreignObject>
      )}
    </g>
  );
}

function OpenDesk({ d, onOpen, onKey }: { d: Desk; onOpen: () => void; onKey: (e: KeyboardEvent) => void }) {
  const Icon = d.role.icon;
  return (
    <g className="desk desk-open" transform={`translate(${d.x} ${d.y})`} role="button" tabIndex={0} aria-label={`Open role: ${d.role.title}. Nobody sits here yet; see Team to hire one.`}
      onClick={onOpen} onKeyDown={onKey}>
      <title>{d.role.does}</title>
      <rect className="desk-hit" x={-8} y={-10} width={166} height={SLOT_H - 6} rx={10} />
      <rect className="desk-top" x={10} y={34} width={130} height={30} rx={5} />
      <g className="desk-card"><rect x={36} y={66} width={78} height={22} rx={4} /><text x={75} y={81} textAnchor="middle">Open role</text></g>
      <Icon x={66} y={38} width={18} height={18} aria-hidden="true" className="desk-open-icon" />
      <text className="desk-name" x={75} y={110} textAnchor="middle">{short(d.role.title, 22)}</text>
      <text className="desk-state" x={75} y={123} textAnchor="middle">Nobody yet</text>
    </g>
  );
}
