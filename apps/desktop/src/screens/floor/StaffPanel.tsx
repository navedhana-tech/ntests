/**
 * What opens beside the Office when you click a staff member: what they're doing now, how far along, the conversation
 * (questions answered here too), their screen, the raw log, the tickets they filed and their past work orders.
 */
import { useEffect, useMemo, useRef, useState } from "react";
import { useNavigate } from "react-router";
import { ExternalLink, Square, X } from "lucide-react";
import { api } from "../../api/client";
import type { Agent, RunDetail, RunEvent } from "../../api/types";
import { useApp } from "../../components/Shell";
import { RoleBadge, StatusLight, useRole } from "../../components/staff";
import { Badge, Button, duration, Loading, timeAgo } from "../../components/ui";
import type { Role } from "../../words";
import { AgentScreen, Composer } from "../workorder/Talk";
import { Thread } from "../workorder/Thread";
import { nowDoing, thread } from "../workorder/say";
import type { Live, StaffNow } from "./live";

type Tab = "now" | "talk" | "screen" | "log" | "tickets" | "history";
const TABS: [Tab, string][] = [["now", "Now"], ["talk", "Conversation"], ["screen", "Screen"], ["log", "Log"], ["tickets", "Tickets"], ["history", "History"]];
const QUIET = ["output", "summary", "artifact"];

export function StaffPanel({ role, agent, manager, staff, live, onClose }: {
  role: Role;
  agent?: Agent;
  manager: boolean;
  staff?: StaffNow;
  live: Live;
  onClose: () => void;
}) {
  const navigate = useNavigate();
  const { projects, toast } = useApp();
  const roleFor = useRole();
  const [tab, setTab] = useState<Tab>("now");
  const [past, setPast] = useState<RunDetail>();
  const [lines, setLines] = useState<string[]>();
  const box = useRef<HTMLElement>(null);
  useEffect(() => box.current?.focus(), []);
  const job = staff?.jobs[0];
  const runId = job?.detail.run.id ?? staff?.last?.id;
  const running = !!job;

  useEffect(() => {
    const close = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", close);
    return () => window.removeEventListener("keydown", close);
  }, [onClose]);

  // A staff member at rest shows their last work order, fetched once
  useEffect(() => {
    if (running || !runId) return;
    api.getRun(runId).then(setPast, () => {});
  }, [running, runId]);

  // The raw log, again every few seconds while it's open on a running work order
  useEffect(() => {
    if (tab !== "log" || !runId) return;
    let alive = true;
    const load = () => api.getRun(runId).then((d) => alive && setLines(d.lines), () => {});
    load();
    const timer = running ? window.setInterval(load, 3000) : undefined;
    return () => {
      alive = false;
      window.clearInterval(timer);
    };
  }, [tab, runId, running]);

  const detail = job?.detail ?? past;
  const events: RunEvent[] = job?.events ?? past?.events ?? [];
  const said = useMemo(() => thread(events).map((message) => ({ message, agent: detail?.run.agentId ?? "" })), [events, detail?.run.agentId]);
  const answeredIds = useMemo(() => new Set(events.filter((e) => e.kind === "approval_answered").map((e) => e.id ?? "")), [events]);
  const client = (id: string) => projects.find((p) => p.project.id === id)?.project.name ?? "a removed client";
  const count = (pred: (e: RunEvent) => boolean) => events.filter(pred).length;
  const last = [...events].reverse().find((e) => !QUIET.includes(e.kind));
  const tickets = events.filter((e) => e.kind === "finding");
  const history = (live.runs ?? []).filter((r) => r.agentId === agent?.id).slice(0, 12);

  if (manager) {
    return (
      <aside ref={box} tabIndex={-1} className="staff-panel card" aria-label="Project manager">
        <div className="staff-panel-head"><RoleBadge role={role} /><span className="grow" /><button className="icon-btn" onClick={onClose} aria-label="Close"><X size={16} /></button></div>
        <p>{role.does}</p>
        <p className="small muted">Hand a client's requirements over on its Requirements tab. I report back there, requirement by requirement, when the team is done.</p>
        <ul className="staff-panel-list">
          {projects.map((p) => <li key={p.project.id}><button className="link-btn" onClick={() => navigate(`/p/${p.project.id}?tab=requirements`)}>{p.project.name}: requirements</button></li>)}
        </ul>
      </aside>
    );
  }

  const stop = async () => {
    if (!job) return;
    try {
      await api.stopRun(job.detail.run.id);
      live.reload();
    } catch (e) {
      toast((e as Error).message, "fail");
    }
  };

  return (
    <aside ref={box} tabIndex={-1} className="staff-panel card" aria-label={`${role.title}: details`}>
      <div className="staff-panel-head">
        <RoleBadge role={role} />
        {staff && <StatusLight state={staff.state} />}
        <span className="grow" />
        <button className="icon-btn" onClick={onClose} aria-label="Close"><X size={16} /></button>
      </div>
      <div className="tabs staff-panel-tabs" role="tablist">
        {TABS.map(([id, label]) => (
          <button key={id} role="tab" aria-selected={tab === id} className={`tab${tab === id ? " active" : ""}`} onClick={() => setTab(id)}>
            {label}{id === "tickets" && tickets.length > 0 ? ` ${tickets.length}` : ""}
          </button>
        ))}
      </div>
      <div className="staff-panel-body">
        {!detail && runId && <Loading />}
        {!runId && tab !== "history" && <p className="muted small">No work orders yet. {role.does}</p>}
        {detail && tab === "now" && (
          <div className="stack">
            <p><strong>{client(detail.run.projectId)}</strong>{detail.plan && <span className="muted small"> · pipeline {detail.plan.name}</span>}</p>
            <p className="selectable">{running ? (staff?.state === "waiting_you" ? "Waiting for your OK: see Conversation." : nowDoing(last)) : `Last work order, ${timeAgo(detail.run.endedAt ?? detail.run.startedAt)}: ${detail.run.summary || detail.run.status}`}</p>
            <p className="small muted">{running ? `Working for ${duration(detail.run.startedAt)}` : `Took ${duration(detail.run.startedAt, detail.run.endedAt)}`}</p>
            <dl className="staff-progress">
              {([
                ["Visits", count((e) => e.kind === "visit")],
                ["Pages read", count((e) => e.kind === "page_understood")],
                ["Flows tried", count((e) => e.kind === "flow_started")],
                ["Worked", count((e) => e.kind === "flow_result" && e.verdict === "worked")],
                ["Didn't", count((e) => e.kind === "flow_result" && e.verdict === "did_not_work")],
                ["Held back", count((e) => e.kind === "refused")],
                ["Tickets", tickets.length],
              ] as [string, number][]).map(([label, n]) => <div key={label}><dt>{label}</dt><dd>{n}</dd></div>)}
            </dl>
            <div className="toolbar">
              <Button onClick={() => navigate(`/runs/${detail.run.id}`)}><ExternalLink size={14} /> Open the work order</Button>
              {running && <Button kind="danger" onClick={stop}><Square size={13} /> Stop</Button>}
            </div>
          </div>
        )}
        {detail && tab === "talk" && (
          <div className="stack">
            <Thread said={said} role={roleFor} projectId={detail.run.projectId} answeredIds={answeredIds} onOpenTickets={() => setTab("tickets")}
              typing={running ? { agent: detail.run.agentId, text: staff?.state === "waiting_you" ? "Waiting for your OK above" : nowDoing(last), quiet: "" } : undefined} />
            {running && <Composer runId={detail.run.id} title={role.title} onError={(m) => toast(m, "fail")} onSent={() => {}} />}
          </div>
        )}
        {detail && tab === "screen" && (
          events.some((e) => e.kind === "artifact") ? <AgentScreen runId={detail.run.id} events={events} running={running} /> : <p className="muted small">No pictures from this work order.</p>
        )}
        {runId && tab === "log" && (lines ? <pre className="evidence log-box selectable">{lines.slice(-400).join("\n")}</pre> : <Loading />)}
        {detail && tab === "tickets" && (
          tickets.length === 0 ? <p className="muted small">No tickets filed in this work order.</p> : (
            <ul className="staff-panel-list">
              {tickets.map((t, n) => (
                <li key={n}><Badge tone={t.severity === "high" ? "fail" : t.severity === "medium" ? "warn" : "muted"}>{t.severity ?? "medium"}</Badge> <span className="selectable">{t.text}</span>
                  {t.page && <span className="muted small mono"> {t.page}</span>}</li>
              ))}
              <li><button className="link-btn" onClick={() => navigate(`/p/${detail.run.projectId}?tab=tickets`)}>All of {client(detail.run.projectId)}'s tickets</button></li>
            </ul>
          )
        )}
        {tab === "history" && (
          history.length === 0 ? <p className="muted small">No work orders yet.</p> : (
            <ul className="staff-panel-list">
              {history.map((r) => (
                <li key={r.id}><button className="link-btn" onClick={() => navigate(`/runs/${r.id}`)}>{client(r.projectId)}</button>
                  <span className="muted small"> · {r.status} · {timeAgo(r.startedAt)}</span>
                  {r.summary && <div className="small selectable">{r.summary}</div>}</li>
              ))}
            </ul>
          )
        )}
      </div>
    </aside>
  );
}
