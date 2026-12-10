import { useState } from "react";
import { useNavigate } from "react-router";
import { api } from "../api/client";
import { ArrowRight, CheckCircle2, Globe, Play, Plus, Settings2, XCircle } from "../icons";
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
          <h3>Finish setting up before the first test run</h3>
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

/** The first-run wizard: each thing the team needs, checked live, with what to do; then the first project */
export function Welcome() {
  const { openNewProject, health, reloadHealth, toast } = useApp();
  const navigate = useNavigate();
  const [starting, setStarting] = useState(false);
  const checks = health?.checks ?? [];
  const startModel = async () => {
    setStarting(true);
    try {
      await api.startModel();
      toast("Starting the model: it takes up to 3 minutes", "info");
      setTimeout(reloadHealth, 20000);
    } catch (e) {
      toast((e as Error).message, "fail");
    } finally {
      setStarting(false);
    }
  };
  return (
    <div className="welcome">
      <h2>Your own testing company, staffed by AI agents</h2>
      <p className="muted">Each site you test is a project. Your team explores it like senior QA engineers: they work out what each page is for, try its features properly and on purpose wrongly, file what breaks, and keep what they learn for next time.</p>
      <ol className="steps">
        <li className={health?.ready ? "done" : ""}>
          <span className="step-num">{health?.ready ? <CheckCircle2 size={16} /> : 1}</span>
          <div className="grow">
            <strong>Set up your team</strong>
            <p className="muted">Run <code>setup.ps1</code> in the ntests folder once; it installs what is missing and says what is left.</p>
            {health === null && <p className="tone-fail">The backend is not answering.</p>}
            <ul className="check-list">
              {checks.map((c) => (
                <li key={c.name}>
                  {c.ok ? <CheckCircle2 size={14} className="tone-pass" /> : <XCircle size={14} className={c.name === "Model" ? "tone-warn" : "tone-fail"} />}
                  {" "}<strong>{c.name}:</strong> {c.detail}{!c.ok && c.fix ? <span className="muted"> {c.fix}</span> : null}
                </li>
              ))}
            </ul>
            <div className="toolbar">
              <Button small onClick={reloadHealth}>Check again</Button>
              {checks.some((c) => c.name === "Model" && !c.ok) && <Button small onClick={startModel} busy={starting}>Start the model</Button>}
              {checks.some((c) => !c.ok && (c.name === "Agents" || c.name === "Python")) && <Button small onClick={() => navigate("/settings")}><Settings2 size={13} /> Settings</Button>}
            </div>
          </div>
        </li>
        <li>
          <span className="step-num">2</span>
          <div><strong>Add a project</strong><p className="muted">Give the address of a local, staging or live site you build.</p></div>
        </li>
        <li>
          <span className="step-num">3</span>
          <div><strong>Send in the Site analyst</strong><p className="muted">They read each page, try what it offers, and judge what worked. Each visit builds on the last.</p></div>
        </li>
        <li>
          <span className="step-num">4</span>
          <div><strong>Decide on their bugs</strong><p className="muted">Review flows that broke, decide which are real bugs, and hand over a client report.</p></div>
        </li>
      </ol>
      <Button kind="primary" onClick={openNewProject} disabled={!health?.ready}><Plus size={15} /> Create your first project</Button>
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
          <span className={openFindings ? "tone-fail" : ""}><strong>{openFindings}</strong> new bugs</span>
        </div>
      ) : (
        <p className="muted small">Nobody has visited yet. Give the team a test run to learn it.</p>
      )}
      <CoverageStrip summary={summary} runs={live.runs ?? []} />
      <div className="card-foot">
        {running ? <RunStatusBadge status="running" /> : lastRun ? <><RunStatusBadge status={lastRun.status} /><span className="muted small">{timeAgo(lastRun.endedAt ?? lastRun.startedAt)}</span></> : <span className="muted small">No test runs yet</span>}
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
        title={client ? "Your projects" : "Projects"}
        subtitle={client ? "Each website the testing team works on for you." : "Each project is one website your team learns and tests."}
        actions={projects.length > 0 && !client && <Button kind="primary" onClick={openNewProject}><Plus size={15} /> New project</Button>}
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
