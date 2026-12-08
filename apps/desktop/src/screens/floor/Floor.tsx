import { useEffect, useState } from "react";
import { useNavigate } from "react-router";
import { CalendarClock, Plus } from "lucide-react";
import type { Agent, Plan, Run } from "../../api/types";
import { PageHeader, useApp } from "../../components/Shell";
import { StaffCard } from "../../components/staff";
import { Button, duration, timeAgo } from "../../components/ui";
import { roleOf, type StaffState } from "../../words";
import { SetupCard } from "../Home";
import { nowDoing } from "../workorder/say";
import { atAGlance, nextStart, type Live, type Watched } from "./live";
import { NeedsList } from "./Needs";

const STUCK_SECONDS = 60;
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
      <span className="on-job-client">{client}{plan && <span className="muted small"> · line {plan.name}</span>}</span>
      <span className="on-job-says selectable">"{asking ? "Waiting for your OK" : nowDoing(last)}"</span>
      <span className="muted small">
        {learner && `visit ${Math.max(visit, 1)}/${run.visits} · `}{duration(run.startedAt)}
        {!asking && quiet >= STUCK_SECONDS && <span className="tone-fail"> · quiet for {quiet}s</span>}
      </span>
    </button>
  );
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

function Staff({ agent, live, now }: { agent: Agent; live: Live; now: number }) {
  const { projects } = useApp();
  const navigate = useNavigate();
  const role = roleOf(agent.id, agent.name, agent.description);
  const client = (id: string) => projects.find((p) => p.project.id === id)?.project.name ?? "a removed client";
  const all = Object.values(live.watched);
  const jobs = all.filter((w) => w.detail.run.agentId === agent.id);
  const askingRuns = new Set(live.needs.flatMap((n) => (n.kind === "ask" ? [n.run.id] : [])));
  const asking = jobs.some((w) => askingRuns.has(w.detail.run.id));
  const stuck = !asking && jobs.length > 0 && jobs.every((w) => now - w.lastAt > STUCK_SECONDS * 1000);
  const line = jobs.length ? undefined : waitingIn(agent, all);
  const broken = agent.command.length === 0;
  const state: StaffState = broken ? "cant_work" : !agent.enabled ? "off" : asking ? "waiting_you" : stuck ? "stuck" : jobs.length ? "working"
    : line ? "waiting_line" : agent.ready ? "free" : "cant_work";
  const last: Run | undefined = (live.runs ?? []).find((r) => r.agentId === agent.id && r.status !== "running");
  const failing = agent.checks.find((c) => !c.ok);
  return (
    <StaffCard role={role} state={state} dim={state === "off"}>
      {jobs.map((w) => <OnJob key={w.detail.run.id} w={w} client={client(w.detail.run.projectId)} asking={askingRuns.has(w.detail.run.id)} />)}
      {line && <p className="small">{client(line.w.detail.run.projectId)}, line {line.w.detail.plan?.name}: starts when the {roleOf(line.before).title} is done.</p>}
      {state === "cant_work" && <p className="small selectable">{broken ? "Their agent.json can't be read." : failing ? <><strong>{failing.name}</strong>: {failing.fix || failing.detail}</> : "A ready check fails."}</p>}
      {(state === "free" || state === "off") && (
        last ? (
          <button className="on-job on-job-past" onClick={() => navigate(`/runs/${last.id}`)}>
            <span className="muted small">Last: {client(last.projectId)}, {timeAgo(last.endedAt ?? last.startedAt)}</span>
            {last.summary && <span className="small selectable">{last.summary}</span>}
          </button>
        ) : <p className="small muted">No work orders yet.</p>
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
  if (next.length === 0) return <span className="muted">{plans.some((p) => p.schedule) ? "Nothing else scheduled." : "Nothing scheduled."} A client's Lines tab can run one hourly, daily or on weekdays.</span>;
  return (
    <ul className="coming-up">
      {next.map(({ p, at }) => (
        <li key={p.id}>
          <button className="link-btn" onClick={() => navigate(`/p/${p.projectId}?tab=lines`)}>
            {p.name} on {projects.find((x) => x.project.id === p.projectId)?.project.name ?? "a client"}
          </button>
          <span className="muted"> {dayWord(at, now)}</span>
        </li>
      ))}
    </ul>
  );
}

/** The home screen: what needs you, who is working on what right now, today, and what's coming up. */
export function Floor() {
  const { live, projects, openNewProject } = useApp();
  const [now, setNow] = useState(Date.now());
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
      <PageHeader title="Floor" subtitle="What your team is doing right now, and what waits on you."
        actions={projects.length === 0 ? <Button kind="primary" onClick={openNewProject}><Plus size={15} /> Take on a client</Button> : undefined} />
      <SetupCard />
      <section aria-labelledby="needs-you">
        <h2 className="section-title" id="needs-you">Needs you{needs.length > 0 && <span className="count-pill">{needs.length}</span>}</h2>
        <NeedsList needs={needs} empty="Nothing needs you right now." />
      </section>
      <section aria-labelledby="on-the-floor">
        <h2 className="section-title" id="on-the-floor">On the floor</h2>
        {!live.agents ? <p className="muted">Calling the team…</p> : (
          <div className="staff-grid">{staff.map((a) => <Staff key={a.folder + a.id} agent={a} live={live} now={now} />)}</div>
        )}
      </section>
      <div className="card floor-day">
        <p>
          <strong>Today:</strong> {todays.length} work order{todays.length === 1 ? "" : "s"}
          {count("running") > 0 && <> · {count("running")} going</>} · {count("completed")} finished
          {count("failed") > 0 && <> · <span className="tone-fail">{count("failed")} failed</span></>}
          {count("stopped") > 0 && <> · {count("stopped")} stopped</>}
          {" "}· {tickets} new bug ticket{tickets === 1 ? "" : "s"}
          {regressions > 0 && <> · <span className="tone-fail">{regressions} regression{regressions === 1 ? "" : "s"}</span></>}
        </p>
        <div className="floor-coming"><CalendarClock size={15} className="muted" /> <strong>Coming up:</strong> <ComingUp plans={live.plans} runs={live.runs ?? []} /></div>
      </div>
    </div>
  );
}
