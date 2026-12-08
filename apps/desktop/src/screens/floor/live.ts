/**
 * What is happening across the company right now, kept once in the Shell for the Floor, the Inbox and the nav's count:
 * who is working on what, what they last said, what waits on you. It follows the backend's event stream, so starting,
 * stopping and an approval show without reloading.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, onRunUpdate } from "../../api/client";
import type { Agent, AppNotification, Finding, Plan, ProjectSummary, Run, RunDetail, RunEvent } from "../../api/types";
import type { StaffState } from "../../words";

/** A running work order being followed: its detail when first seen, then every event since. */
export interface Watched {
  detail: RunDetail;
  events: RunEvent[];
  /** When it last printed anything (ms), to tell a quiet staff member from a stuck one */
  lastAt: number;
}

/** Something only you can settle, newest kind first: the Floor's "Needs you" and the Inbox. */
export type Need =
  | { kind: "ask"; key: string; run: Run; event: RunEvent }
  | { kind: "regression"; key: string; projectId: string; finding: Finding }
  | { kind: "tickets"; key: string; projectId: string; count: number }
  /** Every client's new tickets as one, for the Floor; the Inbox lists them by client */
  | { kind: "all_tickets"; key: string; count: number; clients: number }
  | { kind: "failed"; key: string; run: Run }
  | { kind: "cant_work"; key: string; agent: Agent };

export interface Live {
  runs: Run[] | undefined;
  agents: Agent[] | undefined;
  plans: Plan[];
  notifications: AppNotification[];
  unread: number;
  watched: Record<string, Watched>;
  needs: Need[];
  answer: (run: Run, id: string, allowed: boolean) => Promise<void>;
  markRead: () => void;
  clearNotifications: () => void;
  reload: () => void;
}

const DAY = 24 * 3600 * 1000;

export function openAsks(w: Watched, answeredHere: Set<string>): RunEvent[] {
  const answered = new Set(w.events.filter((e) => e.kind === "approval_answered").map((e) => e.id));
  return w.events.filter((e) => e.kind === "approval_needed" && !answered.has(e.id) && !answeredHere.has(e.id ?? ""));
}

export function useLive(projects: ProjectSummary[]): Live {
  const [runs, setRuns] = useState<Run[]>();
  const [agents, setAgents] = useState<Agent[]>();
  const [plans, setPlans] = useState<Plan[]>([]);
  const [notifications, setNotifications] = useState<AppNotification[]>([]);
  const [regressions, setRegressions] = useState<{ projectId: string; finding: Finding }[]>([]);
  const [watched, setWatched] = useState<Record<string, Watched>>({});
  const [answeredHere, setAnsweredHere] = useState<Set<string>>(new Set());
  const runsRef = useRef(runs);
  runsRef.current = runs;
  const watchedRef = useRef(watched);
  watchedRef.current = watched;
  // Lines of a run whose detail is being fetched, joined to it once it comes
  const pending = useRef<Record<string, { line: string; event: RunEvent | null }[]>>({});

  const loadRuns = useCallback(() => api.listRuns(undefined, 300).then(setRuns).catch(() => {}), []);
  const loadAgents = useCallback(() => api.listAgents(true).then(setAgents).catch(() => {}), []);
  const loadPlans = useCallback(() => api.listPlans("").then(setPlans).catch(() => {}), []);
  const loadNotifications = useCallback(() => api.notifications(100).then(setNotifications).catch(() => {}), []);
  const reload = useCallback(() => {
    loadRuns();
    loadAgents();
    loadPlans();
    loadNotifications();
  }, [loadRuns, loadAgents, loadPlans, loadNotifications]);

  useEffect(() => {
    reload();
    let asked = false; // one runs list at a time for runs not seen yet
    const stop = onRunUpdate((u) => {
      if (u.type === "Line") {
        const known = runsRef.current?.some((r) => r.id === u.runId && r.status === "running");
        if (!known && !asked) {
          asked = true;
          loadPlans(); // a new work order may belong to a line started elsewhere (signed off, scheduled)
          loadRuns().finally(() => (asked = false));
        }
        if (pending.current[u.runId]) {
          pending.current[u.runId].push({ line: u.line, event: u.event });
        } else if (watchedRef.current[u.runId]) {
          const event = u.event;
          setWatched((all) => {
            const w = all[u.runId];
            if (!w) return all;
            return { ...all, [u.runId]: { ...w, lastAt: Date.now(), events: event && event.kind !== "output" ? [...w.events, event] : w.events } };
          });
        }
      } else if (u.type === "Ended") {
        setRuns((all) => all?.map((r) => (r.id === u.run.id ? u.run : r)));
        setWatched((all) => {
          const { [u.run.id]: _, ...rest } = all;
          return rest;
        });
        loadRuns();
        setTimeout(loadNotifications, 300);
      } else if (u.type === "PlanEnded") {
        loadPlans();
        setTimeout(loadNotifications, 300);
      }
    });
    const timer = setInterval(() => {
      loadRuns();
      loadPlans();
    }, 60000);
    return () => {
      stop();
      clearInterval(timer);
    };
  }, [reload, loadRuns, loadPlans, loadNotifications]);

  // Follow each running work order: its detail once, then its lines from the stream
  const runningIds = (runs ?? []).filter((r) => r.status === "running").map((r) => r.id).join(",");
  useEffect(() => {
    const running = runningIds ? runningIds.split(",") : [];
    // A work order that ended while its detail was on the way isn't followed
    setWatched((all) => (Object.keys(all).every((id) => running.includes(id)) ? all : Object.fromEntries(Object.entries(all).filter(([id]) => running.includes(id)))));
    for (const id of running) {
      if (watchedRef.current[id] || pending.current[id]) continue;
      pending.current[id] = [];
      api.getRun(id).then((d) => {
        const early = pending.current[id] ?? [];
        let overlap = Math.min(early.length, d.lines.length);
        while (overlap > 0 && early.slice(0, overlap).some((p, n) => p.line !== d.lines[d.lines.length - overlap + n])) overlap--;
        const events = [...d.events, ...early.slice(overlap).flatMap((p) => (p.event ? [p.event] : []))].filter((e) => e.kind !== "output");
        const last = events[events.length - 1]?.at;
        const lastAt = early.length > overlap ? Date.now() : last ? new Date(last).getTime() : Date.now();
        const stillRunning = runsRef.current?.some((r) => r.id === id && r.status === "running");
        if (d.run.status === "running" && stillRunning) setWatched((all) => ({ ...all, [id]: { detail: d, events, lastAt } }));
      }).catch(() => {}).finally(() => delete pending.current[id]);
    }
  }, [runningIds]);

  // Regressions are the tickets to look at first: fetched for the clients that have new tickets
  const withTickets = projects.filter((p) => p.openFindings > 0).map((p) => `${p.project.id}:${p.openFindings}`).join(",");
  useEffect(() => {
    let alive = true;
    const ids = withTickets ? withTickets.split(",").map((x) => x.split(":")[0]) : [];
    Promise.all(ids.map((id) => api.listFindings(id).then((all) => all.filter((f) => f.kind === "regression" && f.status === "open").map((finding) => ({ projectId: id, finding }))).catch(() => [])))
      .then((all) => alive && setRegressions(all.flat()));
    return () => {
      alive = false;
    };
  }, [withTickets]);

  const answer = useCallback(async (run: Run, id: string, allowed: boolean) => {
    await api.answerApproval(run.projectId, id, allowed);
    setAnsweredHere((s) => new Set(s).add(id));
  }, []);
  const markRead = useCallback(() => {
    api.markNotificationsRead().then(loadNotifications).catch(() => {});
  }, [loadNotifications]);
  const clearNotifications = useCallback(() => {
    api.clearNotifications().then(loadNotifications).catch(() => {});
  }, [loadNotifications]);

  const needs = useMemo(() => {
    const out: Need[] = [];
    for (const w of Object.values(watched)) {
      for (const event of openAsks(w, answeredHere)) out.push({ kind: "ask", key: `ask-${event.id}`, run: w.detail.run, event });
    }
    for (const r of regressions) out.push({ kind: "regression", key: `reg-${r.finding.id}`, ...r });
    for (const p of projects) {
      const left = p.openFindings - regressions.filter((r) => r.projectId === p.project.id).length;
      if (left > 0) out.push({ kind: "tickets", key: `tickets-${p.project.id}`, projectId: p.project.id, count: left });
    }
    // A work order that failed in the last day, unless the same staff member has since worked on that client again
    const latest = new Map<string, Run>();
    for (const r of runs ?? []) {
      const key = `${r.projectId}/${r.agentId}`;
      const seen = latest.get(key);
      if (!seen || r.startedAt > seen.startedAt) latest.set(key, r);
    }
    for (const r of latest.values()) {
      if (r.status === "failed" && Date.now() - new Date(r.endedAt ?? r.startedAt).getTime() < DAY) out.push({ kind: "failed", key: `failed-${r.id}`, run: r });
    }
    for (const a of agents ?? []) {
      if (a.enabled && (a.command.length === 0 || !a.ready)) out.push({ kind: "cant_work", key: `cant-${a.id}`, agent: a });
    }
    return out;
  }, [watched, answeredHere, regressions, projects, runs, agents]);

  return {
    runs, agents, plans, notifications, unread: notifications.filter((n) => !n.read).length, watched, needs,
    answer, markRead, clearNotifications, reload,
  };
}

/** The needs at a glance: new tickets as one line, so the staff stay in view. */
export function atAGlance(needs: Need[]): Need[] {
  const tickets = needs.filter((n): n is Extract<Need, { kind: "tickets" }> => n.kind === "tickets");
  if (tickets.length < 2) return needs;
  const count = tickets.reduce((sum, n) => sum + n.count, 0);
  return [...needs.filter((n) => n.kind !== "tickets"), { kind: "all_tickets", key: "all-tickets", count, clients: tickets.length }];
}

/** When a scheduled line next starts, as the backend's scheduler decides it (backend/ntests/plans.py `due`). */
export function nextStart(plan: Plan, now = new Date()): Date | null {
  const s = plan.schedule.trim();
  if (!s) return null;
  if (s === "hourly") {
    const last = new Date(plan.lastStartedAt ?? plan.createdAt).getTime();
    return new Date(Math.max(now.getTime(), last + 59 * 60000));
  }
  const [kind, hhmm] = s.split(/\s+/);
  const [h, m] = (hhmm ?? "").split(":").map(Number);
  if (Number.isNaN(h) || Number.isNaN(m)) return null;
  for (let day = 0; day < 8; day++) {
    const at = new Date(now.getFullYear(), now.getMonth(), now.getDate() + day, h, m);
    if (at <= now) continue;
    if (kind === "weekdays" && (at.getDay() === 0 || at.getDay() === 6)) continue;
    return at;
  }
  return null;
}

export const STUCK_SECONDS = 60;

/** What a staff member is doing now, the one reading both the List and the Office show, so neither says what the other doesn't. */
export interface StaffNow {
  state: StaffState;
  /** The work orders they are on now */
  jobs: Watched[];
  /** Work orders of theirs waiting for your OK */
  asking: Set<string>;
  /** The running line whose earlier station they wait for */
  line?: { w: Watched; before: string };
  /** Their latest work order that ended */
  last?: Run;
}

export function staffNow(agent: Agent, live: Live, now: number): StaffNow {
  const all = Object.values(live.watched);
  const jobs = all.filter((w) => w.detail.run.agentId === agent.id);
  const asking = new Set(live.needs.flatMap((n) => (n.kind === "ask" && n.run.agentId === agent.id ? [n.run.id] : [])));
  const stuck = asking.size === 0 && jobs.length > 0 && jobs.every((w) => now - w.lastAt > STUCK_SECONDS * 1000);
  const line = jobs.length ? undefined : waitingIn(agent, all);
  const state: StaffState = agent.command.length === 0 ? "cant_work" : !agent.enabled ? "off" : asking.size ? "waiting_you" : stuck ? "stuck"
    : jobs.length ? "working" : line ? "waiting_line" : agent.ready ? "free" : "cant_work";
  const last = (live.runs ?? []).find((r) => r.agentId === agent.id && r.status !== "running");
  return { state, jobs, asking, line, last };
}

/** The station before this one on a running line, whose end starts this staff member. */
function waitingIn(agent: Agent, watched: Watched[]): { w: Watched; before: string } | undefined {
  for (const w of watched) {
    const { plan, group } = w.detail;
    if (!plan) continue;
    const later = plan.steps.slice(group.length).map((s) => s.agent || "learning");
    if (later.includes(agent.id)) return { w, before: w.detail.run.agentId };
  }
  return undefined;
}
