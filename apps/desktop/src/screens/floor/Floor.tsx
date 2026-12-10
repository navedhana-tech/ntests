import { useEffect, useState } from "react";
import { useNavigate } from "react-router";
import { CalendarClock, LayoutGrid, List, Plus } from "../../icons";
import type { Agent, Plan, Run } from "../../api/types";
import { PageHeader, useApp } from "../../components/Shell";
import { StaffCard } from "../../components/staff";
import { Button, duration, timeAgo } from "../../components/ui";
import { roleOf, STAFF_STATES } from "../../words";
import { SetupCard } from "../Home";
import { nowDoing } from "../workorder/say";
import { AgentScreen } from "../workorder/Talk";
import { atAGlance, nextStart, staffNow, STUCK_SECONDS, type Live, type Watched } from "./live";
import { NeedsList } from "./Needs";
import { Office } from "./Office";

type View = "office" | "list";
const VIEW_KEY = "ntests.floor.view";
/** The Floor's view, remembered on this computer; the List until someone picks the Office. */
const firstView = (): View => (localStorage.getItem(VIEW_KEY) as View | null) ?? "list";

const QUIET = ["output", "summary"];

/** One work order a staff member is on now: the client, their latest sentence, and how far along. */
function OnJob({ w, client, asking }: { w: Watched; client: string; asking: boolean }) {
  const navigate = useNavigate();
  const { run, plan } = w.detail;
  const last = [...w.events].reverse().find((e) => !QUIET.includes(e.kind));
  const quiet = Math.round((Date.now() - w.lastAt) / 1000);
  const visit = w.events.filter((e) => e.kind === "visit").length;
  const learner = run.agentId === "learning";
  return (
    <button className="on-job" onClick={() => navigate(`/runs/${run.id}`)}>
      <span className="on-job-client">{client}{plan && <span className="muted small"> · pipeline {plan.name}</span>}</span>
      <span className="on-job-says selectable">"{asking ? "Waiting for your OK" : nowDoing(last)}"</span>
      <span className="muted small">
        {learner && `visit ${Math.max(visit, 1)}/${run.visits} · `}{duration(run.startedAt)}
        {!asking && quiet >= STUCK_SECONDS && <span className="tone-fail"> · quiet for {quiet}s</span>}
      </span>
    </button>
  );
}

function Staff({ agent, live, now }: { agent: Agent; live: Live; now: number }) {
  const { projects } = useApp();
  const navigate = useNavigate();
  const role = roleOf(agent);
  const client = (id: string) => projects.find((p) => p.project.id === id)?.project.name ?? "a removed project";
  const { state, jobs, asking: askingRuns, line, last } = staffNow(agent, live, now);
  const broken = agent.command.length === 0;
  const failing = agent.checks.find((c) => !c.ok);
  return (
    <StaffCard role={role} state={state} dim={state === "off"}>
      {jobs.map((w) => <OnJob key={w.detail.run.id} w={w} client={client(w.detail.run.projectId)} asking={askingRuns.has(w.detail.run.id)} />)}
      {line && <p className="small">{client(line.w.detail.run.projectId)}, pipeline {line.w.detail.plan?.name}: starts when the {roleOf(line.before).title} is done.</p>}
      {state === "cant_work" && <p className="small selectable">{broken ? "Their agent.json can't be read." : failing ? <><strong>{failing.name}</strong>: {failing.fix || failing.detail}</> : "A ready check fails."}</p>}
      {(state === "free" || state === "off") && (
        last ? (
          <button className="on-job on-job-past" onClick={() => navigate(`/runs/${last.id}`)}>
            <span className="muted small">Last: {client(last.projectId)}, {timeAgo(last.endedAt ?? last.startedAt)}</span>
            {last.summary && <span className="small selectable">{last.summary}</span>}
          </button>
        ) : <p className="small muted">No test runs yet.</p>
      )}
    </StaffCard>
  );
}

function dayWord(at: Date, now: Date): string {
  const days = Math.round((new Date(at.getFullYear(), at.getMonth(), at.getDate()).getTime() - new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime()) / 86400000);
  const time = at.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  return days === 0 ? `today at ${time}` : days === 1 ? `tomorrow at ${time}` : `${at.toLocaleDateString([], { weekday: "long" })} at ${time}`;
}

function ComingUp({ plans, runs }: { plans: Plan[]; runs: Run[] }) {
  const { projects } = useApp();
  const going = new Set(runs.filter((r) => r.status === "running" && r.planId).map((r) => r.planId));
  const navigate = useNavigate();
  const now = new Date();
  const next = plans.filter((p) => !p.running && !going.has(p.id)).map((p) => ({ p, at: nextStart(p, now) })).filter((x): x is { p: Plan; at: Date } => !!x.at)
    .sort((a, b) => a.at.getTime() - b.at.getTime()).slice(0, 5);
  if (next.length === 0) return <span className="muted">{plans.some((p) => p.schedule) ? "Nothing else scheduled." : "Nothing scheduled."} A project's Pipelines tab can run one hourly, daily or on weekdays.</span>;
  return (
    <ul className="coming-up">
      {next.map(({ p, at }) => (
        <li key={p.id}>
          <button className="link-btn" onClick={() => navigate(`/p/${p.projectId}?tab=lines`)}>
            {p.name} on {projects.find((x) => x.project.id === p.projectId)?.project.name ?? "a project"}
          </button>
          <span className="muted"> {dayWord(at, now)}</span>
        </li>
      ))}
    </ul>
  );
}

/** A small window onto whoever is working now; it opens their test run. */
function LiveNow({ live }: { live: Live }) {
  const { projects } = useApp();
  const navigate = useNavigate();
  const going = Object.values(live.watched).filter((w) => w.detail.run.status === "running");
  const w = going.find((x) => x.events.some((e) => e.kind === "artifact" && e.artifact === "screenshot")) ?? going[0];
  if (!w) return <div className="card live-now-empty"><span className="label faint">Live</span><span className="muted">No runs live right now.</span></div>;
  const { run } = w.detail;
  const who = roleOf(run.agentId).title;
  const where = projects.find((p) => p.project.id === run.projectId)?.project.name ?? "a project";
  const last = [...w.events].reverse().find((e) => !QUIET.includes(e.kind));
  const hasShot = w.events.some((e) => e.kind === "artifact" && e.artifact === "screenshot");
  return (
    <button className="live-now" onClick={() => navigate(`/runs/${run.id}`)} aria-label={`Open the test run: ${who} on ${where}`}>
      <span className="live-now-head"><span className="row"><span className="live-dot" aria-hidden="true" /><strong>{who}</strong></span><span className="muted truncate">{nowDoing(last)}</span>
        <span className="label faint live-now-where">Live · {where}{going.length > 1 ? ` · ${going.length} runs` : ""}</span>
        <span className="live-now-open">Open the test run →</span></span>
      {hasShot ? <AgentScreen runId={run.id} events={w.events} running title="On their screen" /> : <span className="muted small">Their screen shows here once they save a picture of a page.</span>}
    </button>
  );
}

/** Everyone on duty as one row of chips; the ring says what they're doing: violet working, amber needs you, teal done today. */
function StaffStrip({ agents, live, now }: { agents: Agent[]; live: Live; now: number }) {
  const navigate = useNavigate();
  const today = new Date(now).toDateString();
  return (
    <div className="staff-strip" role="list" aria-label="The team now">
      {agents.filter((a) => a.enabled).map((a) => {
        const role = roleOf(a);
        const { state, jobs, last } = staffNow(a, live, now);
        const done = state === "free" && last?.status === "completed" && new Date(last.endedAt ?? last.startedAt).toDateString() === today;
        const ring = done ? "pass" : STAFF_STATES[state].tone;
        const word = done ? "Done today" : STAFF_STATES[state].label;
        const initials = role.title.split(/\s+/).map((w) => w[0]).join("").slice(0, 2).toUpperCase();
        return (
          <button key={a.folder + a.id} role="listitem" className={`staff-chip ring-${ring}${state === "working" ? " staff-chip-live" : ""}`}
            onClick={() => navigate(jobs[0] ? `/runs/${jobs[0].detail.run.id}` : "/team")} title={`${role.title}: ${word}`}>
            <span className="staff-chip-avatar" aria-hidden="true">{initials}</span>
            <span className="staff-chip-text"><span className="truncate">{role.title}</span><span className="staff-chip-state">{word}</span></span>
          </button>
        );
      })}
    </div>
  );
}

/** The home screen: what needs you, who is working on what right now, today, and what's coming up. */
export function Floor() {
  const { live, projects, openNewProject } = useApp();
  const [now, setNow] = useState(Date.now());
  const [view, setViewState] = useState<View>(firstView);
  const setView = (v: View) => {
    localStorage.setItem(VIEW_KEY, v);
    setViewState(v);
  };
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, []);
  const today = new Date().toDateString();
  const todays = (live.runs ?? []).filter((r) => new Date(r.startedAt).toDateString() === today);
  const count = (s: string) => todays.filter((r) => r.status === s).length;
  const tickets = projects.reduce((n, p) => n + p.openFindings, 0);
  const regressions = live.needs.filter((n) => n.kind === "regression").length;
  const needs = atAGlance(live.needs);
  const staff = (live.agents ?? []).slice().sort((a, b) => Number(b.enabled) - Number(a.enabled));

  return (
    <div className="page">
      <PageHeader title="Live office" subtitle="What your team is doing right now, and what waits on you."
        actions={projects.length === 0 ? <Button kind="primary" onClick={openNewProject}><Plus size={15} /> Add a project</Button> : undefined} />
      <SetupCard />
      {live.agents && <StaffStrip agents={staff} live={live} now={now} />}
      <LiveNow live={live} />
      <section aria-labelledby="needs-you">
        <h2 className="section-title" id="needs-you">Needs you{needs.length > 0 && <span className="count-pill">{needs.length}</span>}</h2>
        <NeedsList needs={needs} empty="Nothing needs you right now." />
      </section>
      <section aria-labelledby="on-the-floor">
        <div className="section-title-row">
          <h2 className="section-title" id="on-the-floor">On the floor</h2>
          <div className="segmented" role="tablist" aria-label="How to see the floor">
            <button role="tab" aria-selected={view === "office"} className={view === "office" ? "active" : ""} onClick={() => setView("office")}><LayoutGrid size={13} /> Office</button>
            <button role="tab" aria-selected={view === "list"} className={view === "list" ? "active" : ""} onClick={() => setView("list")}><List size={13} /> List</button>
          </div>
        </div>
        {!live.agents ? <p className="muted">Calling the team…</p> : view === "office" ? <Office live={live} now={now} /> : (
          <div className="staff-grid">{staff.map((a) => <Staff key={a.folder + a.id} agent={a} live={live} now={now} />)}</div>
        )}
      </section>
      <div className="card floor-day">
        <p>
          <strong>Today:</strong> {todays.length} test run{todays.length === 1 ? "" : "s"}
          {count("running") > 0 && <> · {count("running")} going</>} · {count("completed")} finished
          {count("failed") > 0 && <> · <span className="tone-fail">{count("failed")} failed</span></>}
          {count("stopped") > 0 && <> · {count("stopped")} stopped</>}
          {" "}· {tickets} new bug{tickets === 1 ? "" : "s"}
          {regressions > 0 && <> · <span className="tone-fail">{regressions} regression{regressions === 1 ? "" : "s"}</span></>}
        </p>
        <div className="floor-coming"><CalendarClock size={15} className="muted" /> <strong>Coming up:</strong> <ComingUp plans={live.plans} runs={live.runs ?? []} /></div>
      </div>
    </div>
  );
}
