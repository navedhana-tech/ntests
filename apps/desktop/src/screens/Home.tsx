import { useNavigate } from "react-router";
import { ArrowRight, CheckCircle2, Globe, Play, Plus, Settings2, XCircle } from "lucide-react";
import { PageHeader, useApp } from "../components/Shell";
import { Badge, Button, RunStatusBadge, timeAgo } from "../components/ui";
import type { ProjectSummary } from "../api/types";
import { CoverageStrip } from "./clients/Coverage";
import { LatestRelease } from "./clients/Release";

export function SetupCard() {
  const { health } = useApp();
  const navigate = useNavigate();
  if (health === undefined || health?.ready) return null;
  const problems = health?.checks.filter((c) => !c.ok && c.name !== "Model") ?? [];
  return (
    <div className="card card-warn">
      <div className="card-row">
        <Settings2 size={18} />
        <div className="grow">
          <h3>Finish setting up before the first work order</h3>
          <p className="muted">Your team works from the agents folder, with its Python.</p>
          <ul className="check-list">
            {(health ? problems : [{ name: "Backend", detail: "Not answering", fix: "" }]).map((c) => (
              <li key={c.name}><XCircle size={14} className="tone-fail" /> <strong>{c.name}:</strong> {c.detail}</li>
            ))}
          </ul>
        </div>
        <Button kind="primary" onClick={() => navigate("/settings")}>Open settings</Button>
      </div>
    </div>
  );
}

export function Welcome() {
  const { openNewProject, health } = useApp();
  const steps = [
    { done: !!health?.ready, title: "Set up your team", text: "Point ntests at the agents folder and its Python in Settings." },
    { done: false, title: "Take on a client", text: "Give the address of a local, staging or live site you build." },
    { done: false, title: "Send in the Site analyst", text: "They read each page, try what it offers, and judge what worked. Each visit builds on the last." },
    { done: false, title: "Decide on their bug tickets", text: "Review flows that broke, decide which tickets are bugs, and hand over a client report." },
  ];
  return (
    <div className="welcome">
      <h2>Your own testing company, staffed by AI agents</h2>
      <p className="muted">Each site you test is a client. Your team explores it like senior QA engineers: they work out what each page is for, try its features properly and on purpose wrongly, file what breaks, and keep what they learn for next time.</p>
      <ol className="steps">
        {steps.map((s, n) => (
          <li key={s.title} className={s.done ? "done" : ""}>
            <span className="step-num">{s.done ? <CheckCircle2 size={16} /> : n + 1}</span>
            <div><strong>{s.title}</strong><p className="muted">{s.text}</p></div>
          </li>
        ))}
      </ol>
      <Button kind="primary" onClick={openNewProject}><Plus size={15} /> Take on your first client</Button>
    </div>
  );
}

function ProjectCard({ summary }: { summary: ProjectSummary }) {
  const navigate = useNavigate();
  const { live } = useApp();
  const { project, overview, lastRun, running, openFindings } = summary;
  return (
    <button className="card project-card" onClick={() => navigate(`/p/${project.id}`)}>
      <div className="card-row">
        <Globe size={16} className="muted" />
        <div className="grow truncate">
          <h3 className="truncate">{project.name}</h3>
          <span className="mono muted small truncate">{project.url}</span>
        </div>
        <Badge tone={project.environment === "production" ? "warn" : "muted"}>{project.environment}</Badge>
      </div>
      {overview ? (
        <div className="mini-stats">
          <span><strong>{overview.pages}</strong> pages</span>
          <span className="tone-pass"><strong>{overview.flowsWorked}</strong> work</span>
          <span className={overview.flowsBroken ? "tone-fail" : ""}><strong>{overview.flowsBroken}</strong> did not</span>
          <span className={openFindings ? "tone-fail" : ""}><strong>{openFindings}</strong> new tickets</span>
        </div>
      ) : (
        <p className="muted small">Nobody has visited yet. Give the team a work order to learn it.</p>
      )}
      <CoverageStrip summary={summary} runs={live.runs ?? []} />
      <div className="card-foot">
        {running ? <RunStatusBadge status="running" /> : lastRun ? <><RunStatusBadge status={lastRun.status} /><span className="muted small">{timeAgo(lastRun.endedAt ?? lastRun.startedAt)}</span></> : <span className="muted small">No work orders yet</span>}
        <span className="grow" />
        <LatestRelease projectId={project.id} />
        <ArrowRight size={15} className="muted" />
      </div>
    </button>
  );
}

export function Home() {
  const { projects, openNewProject, viewAs } = useApp();
  const client = viewAs === "client";
  const running = projects.filter((p) => p.running);
  return (
    <div className="page">
      <PageHeader
        title={client ? "Your projects" : "Clients"}
        subtitle={client ? "Each website the testing team works on for you." : "Each client is one website your team learns and tests."}
        actions={projects.length > 0 && !client && <Button kind="primary" onClick={openNewProject}><Plus size={15} /> New client</Button>}
      />
      <SetupCard />
      {running.length > 0 && (
        <div className="card card-info">
          <Play size={16} />
          <span className="grow">{running.map((p) => p.project.name).join(", ")} {running.length === 1 ? "has" : "have"} the team working on {running.length === 1 ? "it" : "them"} now.</span>
        </div>
      )}
      {projects.length === 0 ? <Welcome /> : (
        <div className="grid-cards">
          {projects.map((p) => <ProjectCard key={p.project.id} summary={p} />)}
        </div>
      )}
    </div>
  );
}
