/**
 * Home: one screen per kind of user, from the same data. A client sees whether each site can ship and what is wrong; a
 * project manager sees what waits on them, how each plan is going and who is busy; a developer sees what broke, the work
 * orders, and how to run it all from a pipeline.
 */
import { useEffect, useMemo, useState, type ReactNode } from "react";
import { useNavigate } from "react-router";
import { ArrowRight, Bug, CalendarClock, Copy, Download, FileText, Globe, Play, Radio, ShieldAlert, ShieldCheck, ShieldQuestion, ShieldX, Terminal } from "lucide-react";
import { api } from "../../api/client";
import type { Finding, ProjectSummary, ReleaseVerdict, TestPlan } from "../../api/types";
import { PageHeader, useApp } from "../../components/Shell";
import { useRole } from "../../components/staff";
import { Badge, Button, RunStatusBadge, timeAgo } from "../../components/ui";
import { VIEWS } from "../../components/viewAs";
import { atAGlance, nextStart } from "../floor/live";
import { NeedsList } from "../floor/Needs";
import { SetupCard, Welcome } from "../Home";

interface Known {
  verdict?: ReleaseVerdict;
  findings: Finding[];
  plan?: TestPlan | null;
}

/** For each client: its latest release verdict, its bug tickets and its test plan. Fetched again as tickets come in. */
function usePortfolio(projects: ProjectSummary[]): Record<string, Known> | undefined {
  const [known, setKnown] = useState<Record<string, Known>>();
  const key = projects.map((p) => `${p.project.id}:${p.openFindings}:${p.lastRun?.id ?? ""}`).join(",");
  useEffect(() => {
    let alive = true;
    Promise.all(projects.map(async (p) => {
      const [gates, findings, plan] = await Promise.all([
        api.releaseGates(p.project.id).catch(() => []),
        api.listFindings(p.project.id).catch(() => []),
        api.getTestPlan(p.project.id).catch(() => null),
      ]);
      return [p.project.id, { verdict: gates[0], findings, plan }] as const;
    })).then((all) => alive && setKnown(Object.fromEntries(all)));
    return () => {
      alive = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key]);
  return known;
}

/** Whether a site can ship, in a client's words. */
const READY = {
  go: { label: "Ready to release", tone: "pass", icon: ShieldCheck },
  go_with_risks: { label: "Ready, with risks", tone: "warn", icon: ShieldAlert },
  no_go: { label: "Not ready to release", tone: "fail", icon: ShieldX },
  none: { label: "Not judged yet", tone: "muted", icon: ShieldQuestion },
} as const;
const readyOf = (v?: ReleaseVerdict) => READY[v?.verdict ?? "none"];

const SEVERITY = ["high", "medium", "low"] as const;
const open = (f: Finding[]) => f.filter((t) => t.status === "open");
const sevTone = (s: string) => (s === "high" ? "fail" : s === "medium" ? "warn" : "muted");

/** The three questions a client asks of a site, each answered from the tickets the specialists opened. */
const AREAS: { name: string; agents: string[] }[] = [
  { name: "Works", agents: ["learning", "functional", "api", "playwright"] },
  { name: "Good to use", agents: ["accessibility", "speed", "visual", "security"] },
  { name: "Everywhere", agents: ["compatibility", "mobile", "localization"] },
];

function Section({ title, action, children }: { title: string; action?: ReactNode; children: ReactNode }) {
  return (
    <section className="dash-section">
      <div className="dash-section-head"><h2 className="section-title">{title}</h2>{action}</div>
      {children}
    </section>
  );
}

// ------------------------------------------------------------------------------------------------------------- client

function ClientSite({ summary, known }: { summary: ProjectSummary; known?: Known }) {
  const navigate = useNavigate();
  const { toast, live } = useApp();
  const { project, overview } = summary;
  const done = new Set((live.runs ?? []).filter((r) => r.projectId === project.id && r.status === "completed").map((r) => r.agentId));
  const ready = readyOf(known?.verdict);
  const Icon = ready.icon;
  const bugs = open(known?.findings ?? []);
  const go = (tab: string) => navigate(`/p/${project.id}?tab=${tab}`);
  const save = async () => {
    try {
      toast(`Report saved to ${await api.exportReport(project.id)}`, "pass");
    } catch (e) {
      toast((e as Error).message, "fail");
    }
  };
  return (
    <article className="card site-card">
      <header className="site-head">
        <Globe size={18} className="muted" />
        <div className="grow truncate">
          <h3 className="truncate">{project.name}</h3>
          <span className="mono small muted truncate">{project.url}</span>
        </div>
        <Badge tone={project.environment === "production" ? "warn" : "muted"}>{project.environment}</Badge>
      </header>
      <button className={`ready ready-${ready.tone}`} onClick={() => go("release")}>
        <Icon size={26} />
        <span className="grow">
          <strong>{ready.label}</strong>
          <span className="small">{known?.verdict ? `Build ${known.verdict.build}, checked ${timeAgo(known.verdict.at)}` : "The release check hasn't run on a build yet"}</span>
        </span>
        <ArrowRight size={16} />
      </button>
      {known?.verdict && known.verdict.reasons.length > 0 && (
        <ul className="list small selectable">{known.verdict.reasons.slice(0, 3).map((r) => <li key={r}>{r}</li>)}</ul>
      )}
      <div className="areas">
        {AREAS.map((a) => {
          const n = bugs.filter((b) => a.agents.includes(b.agent)).length;
          const tested = a.agents.some((id) => done.has(id));
          return (
            <div key={a.name} className={`area area-${n ? "fail" : tested ? "pass" : "none"}`}>
              <span className="small muted">{a.name}</span>
              <strong>{n ? `${n} problem${n === 1 ? "" : "s"}` : tested ? "No problems" : "Not tested yet"}</strong>
            </div>
          );
        })}
      </div>
      <div className="sev-row">
        {SEVERITY.map((s) => {
          const n = bugs.filter((b) => b.severity === s).length;
          return <span key={s} className={n ? `tone-${sevTone(s)}` : "muted"}><strong>{n}</strong> {s}</span>;
        })}
        <span className="muted small grow">open bugs{overview?.lastVisit ? ` · last tested ${timeAgo(overview.lastVisit)}` : ""}</span>
      </div>
      <footer className="site-actions">
        <Button small onClick={() => go("tickets")}><Bug size={13} /> See the bugs</Button>
        <Button small onClick={() => go("coverage")}>What was tested</Button>
        <span className="grow" />
        <Button small kind="ghost" onClick={save}><Download size={13} /> Report</Button>
      </footer>
    </article>
  );
}

function ClientHome({ known }: { known?: Record<string, Known> }) {
  const { projects } = useApp();
  return (
    <div className="site-grid">
      {projects.map((p) => <ClientSite key={p.project.id} summary={p} known={known?.[p.project.id]} />)}
    </div>
  );
}

// ---------------------------------------------------------------------------------------------------- project manager

const REQ_STATES = [["passed", "Passed", "pass"], ["failed", "Failed", "fail"], ["blocked", "Blocked", "warn"], ["", "Not yet", "muted"]] as const;

function PlanRow({ summary, plan }: { summary: ProjectSummary; plan: TestPlan }) {
  const navigate = useNavigate();
  const total = plan.requirements.length || 1;
  const counts = REQ_STATES.map(([id]) => plan.requirements.filter((r) => (id ? r.status === id : !["passed", "failed", "blocked"].includes(r.status))).length);
  return (
    <button className="plan-row" onClick={() => navigate(`/p/${summary.project.id}?tab=requirements`)}>
      <div className="plan-row-head">
        <strong className="truncate">{summary.project.name}</strong>
        <Badge tone={plan.status === "draft" ? "warn" : "info"}>{plan.status === "draft" ? "Waiting for your sign off" : "Signed off"}</Badge>
        <span className="grow" />
        <span className="small muted">{plan.requirements.length} requirements</span>
      </div>
      <div className="progress" aria-label="Requirements">
        {REQ_STATES.map(([id, , tone], i) => counts[i] > 0 && <span key={id || "todo"} className={`progress-${tone}`} style={{ width: `${(counts[i] / total) * 100}%` }} />)}
      </div>
      <div className="small muted plan-row-legend">
        {REQ_STATES.map(([id, label, tone], i) => counts[i] > 0 && <span key={id || "todo"}><span className={`dot-sm bg-${tone}`} /> {counts[i]} {label.toLowerCase()}</span>)}
      </div>
    </button>
  );
}

function ManagerHome({ known }: { known?: Record<string, Known> }) {
  const { projects, live } = useApp();
  const navigate = useNavigate();
  const role = useRole();
  const plans = projects.filter((p) => known?.[p.project.id]?.plan);
  const running = (live.runs ?? []).filter((r) => r.status === "running");
  const coming = live.plans.map((p) => ({ plan: p, at: nextStart(p) })).filter((x) => x.at).sort((a, b) => a.at!.getTime() - b.at!.getTime()).slice(0, 4);
  const name = (id: string) => projects.find((p) => p.project.id === id)?.project.name ?? "";
  return (
    <div className="dash">
      <Section title="Waiting on you">
        <NeedsList needs={atAGlance(live.needs)} empty="Nothing waits on you. The team will ask here when they need a decision." />
      </Section>
      <div className="two-col">
        <Section title="Test plans" action={<span className="small muted">Requirements in, results back</span>}>
          {plans.length === 0 ? (
            <div className="card muted small">No test plan yet. Open a client and paste its requirements on the Requirements tab; the Project manager plans who tests what.</div>
          ) : <div className="card stack-tight">{plans.map((p) => <PlanRow key={p.project.id} summary={p} plan={known![p.project.id].plan!} />)}</div>}
        </Section>
        <Section title="Release readiness">
          <ul className="card ready-list">
            {projects.map((p) => {
              const r = readyOf(known?.[p.project.id]?.verdict);
              const Icon = r.icon;
              return (
                <li key={p.project.id}>
                  <button onClick={() => navigate(`/p/${p.project.id}?tab=release`)}>
                    <Icon size={16} className={`tone-${r.tone}`} />
                    <span className="grow truncate">{p.project.name}</span>
                    <Badge tone={r.tone}>{r.label}</Badge>
                  </button>
                </li>
              );
            })}
          </ul>
        </Section>
      </div>
      <div className="two-col">
        <Section title="The team now" action={<Button small kind="ghost" onClick={() => navigate("/floor")}>Open the live office <ArrowRight size={13} /></Button>}>
          <div className="card">
            {running.length === 0 ? <p className="muted small">Everyone is free. Start a work order from a client's page.</p> : (
              <ul className="list">
                {running.map((r) => (
                  <li key={r.id}>
                    <button className="link-btn" onClick={() => navigate(`/runs/${r.id}`)}><Radio size={13} className="pulse tone-info" /> {role(r.agentId).title}</button>
                    <span className="muted"> on {name(r.projectId)} · started {timeAgo(r.startedAt)}</span>
                  </li>
                ))}
              </ul>
            )}
          </div>
        </Section>
        <Section title="Coming up" action={<Button small kind="ghost" onClick={() => navigate("/lines")}>Pipelines <ArrowRight size={13} /></Button>}>
          <div className="card">
            {coming.length === 0 ? <p className="muted small">Nothing scheduled. A pipeline can run every night or each weekday.</p> : (
              <ul className="list">
                {coming.map(({ plan, at }) => (
                  <li key={plan.id}><CalendarClock size={13} className="muted" /> <strong>{plan.name}</strong> <span className="muted">on {name(plan.projectId)} · {at!.toLocaleString([], { weekday: "short", hour: "2-digit", minute: "2-digit" })}</span></li>
                ))}
              </ul>
            )}
          </div>
        </Section>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------------------------------------- developer

function CopyLine({ text }: { text: string }) {
  const { toast } = useApp();
  return (
    <button className="code-copy mono" onClick={() => navigator.clipboard.writeText(text).then(() => toast("Copied", "pass"))}>
      <span className="grow truncate">{text}</span> <Copy size={13} />
    </button>
  );
}

function DeveloperHome({ known }: { known?: Record<string, Known> }) {
  const { projects, live } = useApp();
  const navigate = useNavigate();
  const role = useRole();
  const name = (id: string) => projects.find((p) => p.project.id === id)?.project.name ?? "";
  const bugs = useMemo(() => projects.flatMap((p) => open(known?.[p.project.id]?.findings ?? []).map((f) => ({ ...f, projectId: p.project.id })))
    .sort((a, b) => SEVERITY.indexOf(a.severity) - SEVERITY.indexOf(b.severity)), [projects, known]);
  const runs = (live.runs ?? []).slice().sort((a, b) => (a.status === "running" ? -1 : 0) - (b.status === "running" ? -1 : 0) || b.startedAt.localeCompare(a.startedAt)).slice(0, 7);
  const first = projects[0]?.project.name ?? "My site";
  return (
    <div className="dash">
      <Section title="Waiting on you">
        <NeedsList needs={atAGlance(live.needs).filter((n) => n.kind !== "all_tickets" && n.kind !== "tickets")} empty="No failed work order, regression or question." />
      </Section>
      <div className="dash-split">
        <Section title="Bugs to fix" action={<Button small kind="ghost" onClick={() => navigate("/tickets")}>All bugs <ArrowRight size={13} /></Button>}>
          {bugs.length === 0 ? <div className="card muted small">No open bug. New ones show here, most severe first.</div> : (
            <ul className="card bug-list">
              {bugs.slice(0, 9).map((b) => (
                <li key={`${b.projectId}-${b.id}`}>
                  <button onClick={() => navigate(`/p/${b.projectId}?tab=tickets`)}>
                    <Badge tone={sevTone(b.severity)}>{b.severity}</Badge>
                    <span className="grow">
                      <span className="selectable">{b.title}</span>
                      <span className="small muted">{name(b.projectId)}{b.page ? <> · <span className="mono">{b.page}</span></> : ""} · {role(b.agent).title}</span>
                    </span>
                    <ArrowRight size={14} className="muted" />
                  </button>
                </li>
              ))}
              {bugs.length > 9 && <li className="small muted bug-more">and {bugs.length - 9} more</li>}
            </ul>
          )}
        </Section>
        <div className="stack">
          <Section title="Work orders" action={<Button small kind="ghost" onClick={() => navigate("/runs")}>All <ArrowRight size={13} /></Button>}>
            <ul className="card run-list">
              {runs.length === 0 && <li className="muted small">None yet.</li>}
              {runs.map((r) => (
                <li key={r.id}>
                  <button onClick={() => navigate(`/runs/${r.id}`)}>
                    <RunStatusBadge status={r.status} />
                    <span className="grow truncate">{role(r.agentId).title} <span className="muted">· {name(r.projectId)}</span></span>
                    <span className="small muted">{timeAgo(r.startedAt)}</span>
                  </button>
                </li>
              ))}
            </ul>
          </Section>
          <Section title="From your pipeline">
            <div className="card stack-tight">
              <p className="small muted"><Terminal size={13} /> Test a build in CI, then let the release gate pass or stop it (exit 3 is No-go).</p>
              <CopyLine text={`ntests run "${first}" --headless --build $BUILD`} />
              <CopyLine text={`ntests gate "${first}" --build $BUILD --junit gate.xml`} />
            </div>
          </Section>
        </div>
      </div>
    </div>
  );
}

// ----------------------------------------------------------------------------------------------------------- the page

const SAYS = {
  client: { title: "How your sites are doing", subtitle: "Whether each one can be released, and what the testing team found." },
  manager: { title: "Today", subtitle: "What waits on you, how each test plan is going, and who on the team is busy." },
  developer: { title: "Your work", subtitle: "Bugs to fix, most severe first, the team's work orders, and how to run it all from CI." },
};

export function Dashboard() {
  const { projects, viewAs, openNewProject } = useApp();
  const known = usePortfolio(projects);
  const s = SAYS[viewAs];
  const notReady = projects.filter((p) => known?.[p.project.id]?.verdict?.verdict === "no_go").length;
  const bugs = projects.reduce((n, p) => n + p.openFindings, 0);
  const running = projects.filter((p) => p.running).length;
  const Icon = VIEWS[viewAs].icon;
  return (
    <div className="page">
      <PageHeader
        title={s.title}
        subtitle={<><Icon size={13} /> {s.subtitle}</>}
        actions={viewAs !== "client" && projects.length > 0 && <Button kind="primary" onClick={openNewProject}><Play size={15} /> New client</Button>}
      />
      <SetupCard />
      {projects.length === 0 ? <Welcome /> : (
        <>
          <div className="glance" role="list" aria-label="At a glance">
            <span role="listitem"><strong>{projects.length}</strong> {viewAs === "client" ? "sites" : "clients"}</span>
            <span role="listitem" className={notReady ? "tone-fail" : ""}><strong>{notReady}</strong> not ready to release</span>
            <span role="listitem" className={bugs ? "tone-warn" : ""}><strong>{bugs}</strong> open bugs</span>
            {viewAs !== "client" && <span role="listitem" className={running ? "tone-info" : ""}><strong>{running}</strong> being tested now</span>}
            {viewAs === "client" && <span role="listitem" className="muted"><FileText size={13} /> Each site's report is one click away</span>}
          </div>
          {viewAs === "client" ? <ClientHome known={known} /> : viewAs === "manager" ? <ManagerHome known={known} /> : <DeveloperHome known={known} />}
        </>
      )}
    </div>
  );
}
