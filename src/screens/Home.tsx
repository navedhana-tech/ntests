import { useNavigate } from "react-router";
import { ArrowRight, CheckCircle2, Globe, Play, Plus, Settings2, XCircle } from "lucide-react";
import { PageHeader, useApp } from "../components/Shell";
import { Badge, Button, RunStatusBadge, timeAgo } from "../components/ui";
import type { ProjectSummary } from "../api/types";

function SetupCard() {
  const { health } = useApp();
  const navigate = useNavigate();
  if (health === undefined || health?.ready) return null;
  const problems = health?.checks.filter((c) => !c.ok && c.name !== "Model") ?? [];
  return (
    <div className="card card-warn">
      <div className="card-row">
        <Settings2 size={18} />
        <div className="grow">
          <h3>Finish setup before the first run</h3>
          <p className="muted">ntests runs the AI agents from your agents folder with its Python.</p>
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

function Welcome() {
  const { openNewProject, health } = useApp();
  const steps = [
    { done: !!health?.ready, title: "Connect the agents", text: "Point ntests at your agents folder and its Python in Settings." },
    { done: false, title: "Add your website", text: "Give it the address of a local, staging or live site you build." },
    { done: false, title: "Let the agents learn it", text: "They read each page, try what it offers, and judge what worked. Each visit builds on the last." },
    { done: false, title: "Act on what they found", text: "Review flows that broke, confirm findings, and share a report with your team." },
  ];
  return (
    <div className="welcome">
      <h2>Test any website you build, with AI agents</h2>
      <p className="muted">The agents explore your site like a senior QA engineer: they work out what each page is for, try its features properly and on purpose wrongly, and keep what they learn for next time.</p>
      <ol className="steps">
        {steps.map((s, n) => (
          <li key={s.title} className={s.done ? "done" : ""}>
            <span className="step-num">{s.done ? <CheckCircle2 size={16} /> : n + 1}</span>
            <div><strong>{s.title}</strong><p className="muted">{s.text}</p></div>
          </li>
        ))}
      </ol>
      <Button kind="primary" onClick={openNewProject}><Plus size={15} /> Add your first website</Button>
    </div>
  );
}

function ProjectCard({ summary }: { summary: ProjectSummary }) {
  const navigate = useNavigate();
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
          <span className={openFindings ? "tone-fail" : ""}><strong>{openFindings}</strong> findings</span>
        </div>
      ) : (
        <p className="muted small">Not visited yet. Start a run to let the agents learn it.</p>
      )}
      <div className="card-foot">
        {running ? <RunStatusBadge status="running" /> : lastRun ? <><RunStatusBadge status={lastRun.status} /><span className="muted small">{timeAgo(lastRun.endedAt ?? lastRun.startedAt)}</span></> : <span className="muted small">No runs yet</span>}
        <span className="grow" />
        <ArrowRight size={15} className="muted" />
      </div>
    </button>
  );
}

export function Home() {
  const { projects, openNewProject } = useApp();
  const running = projects.filter((p) => p.running);
  return (
    <div className="page">
      <PageHeader
        title="Projects"
        subtitle="Each project is one website the agents learn and test."
        actions={projects.length > 0 && <Button kind="primary" onClick={openNewProject}><Plus size={15} /> New project</Button>}
      />
      <SetupCard />
      {running.length > 0 && (
        <div className="card card-info">
          <Play size={16} />
          <span className="grow">{running.map((p) => p.project.name).join(", ")} {running.length === 1 ? "is" : "are"} being tested now.</span>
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
