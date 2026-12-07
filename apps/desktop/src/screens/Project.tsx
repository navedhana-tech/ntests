import { useEffect, useState } from "react";
import { useNavigate, useParams, useSearchParams } from "react-router";
import { Download, ExternalLink, FileCode, FileText, Play, Radio, Wrench } from "lucide-react";
import { api, onRunUpdate } from "../api/client";
import type { Project as ProjectT, Understanding } from "../api/types";
import { PageHeader, useApp } from "../components/Shell";
import { Badge, Button, Empty, ErrorBox, Loading, RunStatusBadge, Stat, Tabs, VerdictBadge, duration, timeAgo, useLoad } from "../components/ui";
import { RunModal } from "./RunModal";
import { useRole } from "../components/staff";
import { PlansTab } from "./Plans";
import { FlowsTab, JourneysTab, LearnedTab, PagesTab } from "./Knowledge";
import { FindingsTab } from "./Findings";
import { ProjectSettings } from "./ProjectSettings";
import { openExternal } from "./util";

type Tab = "overview" | "findings" | "flows" | "pages" | "journeys" | "learned" | "runs" | "plans" | "settings";

function Overview({ u, onTab }: { u: Understanding; onTab: (t: Tab) => void }) {
  const o = u.overview;
  const rules = o.rules;
  const broken = u.flows.filter((f) => f.verdict === "did_not_work" && f.intent === "normal").slice(0, 5);
  const maxCalls = Math.max(1, ...u.visits.map((v) => v.llmCalls));
  const lastVisit = Math.max(0, ...u.changes.map((c) => c.afterVisit));
  const recent = u.changes.filter((c) => c.afterVisit === lastVisit);
  return (
    <div className="stack">
      {recent.length > 0 && (
        <div className={`card ${recent.some((c) => c.kind === "broke") ? "card-changes-bad" : "card-changes-good"}`}>
          <h3>Changed on visit {lastVisit}</h3>
          <ul className="list">
            {recent.map((c) => (
              <li key={c.flowId} className="selectable">
                {c.kind === "broke" ? <Badge tone="fail">Broke</Badge> : <Badge tone="pass">Fixed</Badge>}{" "}
                {c.intent === "negative" ? (c.kind === "broke" ? "Stopped refusing bad input: " : "Refuses bad input again: ") : ""}
                {c.goal} <span className="mono muted small">{c.page}</span>{" "}
                <span className="muted small">{c.kind === "broke" ? "worked" : "failed"} on visit {c.beforeVisit}</span>
              </li>
            ))}
          </ul>
        </div>
      )}
      <div className="card">
        <h3>What the site is</h3>
        <p className="selectable">{o.purpose || "The Site analyst hasn't described the site yet. It is written at the end of the first visit."}</p>
      </div>
      <div className="stats">
        <Stat label="Visits" value={o.visits} />
        <Stat label="Pages understood" value={o.pages} />
        <Stat label="Flows that work" value={o.flowsWorked} tone="pass" />
        <Stat label="Did not work" value={o.flowsBroken} tone={o.flowsBroken ? "fail" : undefined} />
        <Stat label="Unclear" value={o.flowsUnclear} tone={o.flowsUnclear ? "warn" : undefined} hint="Ran, but the evidence doesn't say whether it worked" />
        <Stat label="Not tried yet" value={o.flowsUntried} hint="Found, waiting for a later visit" />
      </div>
      <div className="two-col">
        <div className="card">
          <div className="card-title-row"><h3>Needs a look</h3><Button small kind="ghost" onClick={() => onTab("findings")}>All bug tickets</Button></div>
          {broken.length === 0 ? <p className="muted">No flow failed. Check the bug tickets for errors and wrong data.</p> : (
            <ul className="list">
              {broken.map((f) => (
                <li key={f.id}><VerdictBadge verdict={f.verdict} intent={f.intent} /> <span className="selectable">{f.goal}</span> <span className="mono muted small">{f.page}</span></li>
              ))}
            </ul>
          )}
        </div>
        <div className="card">
          <div className="card-title-row"><h3>Main journeys</h3><Button small kind="ghost" onClick={() => onTab("journeys")}>Details</Button></div>
          {o.journeys.length === 0 ? <p className="muted">Not known yet.</p> : (
            <ul className="list selectable">{o.journeys.slice(0, 5).map((j) => <li key={j}>{j}</li>)}</ul>
          )}
        </div>
      </div>
      {rules.length > 0 && (
        <div className="card">
          <div className="card-title-row"><h3>Rules the evidence shows</h3><Button small kind="ghost" onClick={() => onTab("learned")}>How they were learned</Button></div>
          <ul className="list selectable">{rules.slice(0, 10).map((r) => <li key={r}>{r}</li>)}</ul>
        </div>
      )}
      {u.visits.length > 0 && (
        <div className="card">
          <h3>Model use per visit</h3>
          <p className="muted small">Falling calls mean the team relies on what they already learned.</p>
          <div className="bars">
            {u.visits.map((v) => (
              <div key={v.run} className="bar-row">
                <span className="small muted">Visit {v.run}</span>
                <div className="bar"><div style={{ width: `${(v.llmCalls / maxCalls) * 100}%` }} /></div>
                <span className="small">{v.llmCalls} calls, {Math.round(v.llmSeconds)}s, {v.actions} actions</span>
              </div>
            ))}
          </div>
        </div>
      )}
      {o.questions.length > 0 && (
        <div className="card">
          <h3>Open questions</h3>
          <ul className="list selectable">{o.questions.map((q) => <li key={q}>{q}</li>)}</ul>
        </div>
      )}
    </div>
  );
}

function RunsTab({ project }: { project: ProjectT }) {
  const navigate = useNavigate();
  const { data, error, loading, reload } = useLoad(() => api.listRuns(project.id), [project.id]);
  const role = useRole();
  if (error) return <ErrorBox message={error} onRetry={reload} />;
  if (loading && !data) return <Loading />;
  if (!data?.length) return <Empty title="No work orders yet" />;
  return (
    <table className="table runs-table">
      <thead><tr><th>Started</th><th>Staff</th><th>Status</th><th>Visits</th><th>Took</th><th>Result</th></tr></thead>
      <tbody>
        {data.map((r) => (
          <tr key={r.id} className="clickable" onClick={() => navigate(`/runs/${r.id}`)}>
            <td>{timeAgo(r.startedAt)}</td>
            <td>{role(r.agentId).title}</td>
            <td><RunStatusBadge status={r.status} /></td>
            <td>{r.agentId === "learning" ? `${r.visits} x ${r.actions}` : "–"}</td>
            <td>{duration(r.startedAt, r.endedAt)}</td>
            <td className="selectable">{r.summary}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

export function Project() {
  const { projectId = "" } = useParams();
  const [params, setParams] = useSearchParams();
  const tab = (params.get("tab") as Tab) ?? "overview";
  const setTab = (t: Tab) => setParams({ tab: t }, { replace: true });
  const navigate = useNavigate();
  const { projects, toast } = useApp();
  const summary = projects.find((p) => p.project.id === projectId);
  const project = useLoad(() => api.getProject(projectId), [projectId]);
  const understanding = useLoad(() => api.understanding(projectId), [projectId]);
  const [runOpen, setRunOpen] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [testsBusy, setTestsBusy] = useState<"" | "export" | "repair">("");

  // What a run learns shows here as soon as it ends
  useEffect(() => onRunUpdate((u) => u.type === "Ended" && u.run.projectId === projectId && understanding.reload()), [projectId, understanding.reload]);

  if (project.error) return <div className="page"><ErrorBox message={project.error} onRetry={project.reload} /></div>;
  if (!project.data) return <div className="page"><Loading /></div>;
  const p = project.data;
  const u = understanding.data;
  const running = summary?.running;

  const exportReport = async () => {
    setExporting(true);
    try {
      toast(`Client report saved to ${await api.exportReport(p.id)}`, "pass");
    } catch (e) {
      toast((e as Error).message, "fail");
    } finally {
      setExporting(false);
    }
  };

  // Both run as the Playwright tests agent, so their log, findings and end show on the run page like any run
  const playwright = async (repair: boolean) => {
    setTestsBusy(repair ? "repair" : "export");
    try {
      const run = await api.startRun(p.id, { visits: 1, actions: 40, headless: true, allowForms: p.allowForms, vision: false, agent: "playwright", values: { repair, allowForms: p.allowForms } });
      navigate(`/runs/${run.id}`);
    } catch (e) {
      toast((e as Error).message, "fail");
    } finally {
      setTestsBusy("");
    }
  };

  const tabs: { id: Tab; label: string; count?: number }[] = [
    { id: "overview", label: "Overview" },
    { id: "findings", label: "Bug tickets", count: summary?.openFindings },
    { id: "flows", label: "Flows", count: u?.flows.filter((f) => f.timesDone > 0).length },
    { id: "pages", label: "Pages", count: u?.pages.length },
    { id: "journeys", label: "Journeys", count: u?.journeys.length },
    { id: "learned", label: "What the analyst learned" },
    { id: "runs", label: "Work orders" },
    { id: "plans", label: "Lines" },
    { id: "settings", label: "Settings" },
  ];

  return (
    <div className="page">
      <PageHeader
        title={<>{p.name} <Badge tone={p.environment === "production" ? "warn" : "muted"}>{p.environment}</Badge></>}
        subtitle={<button className="link mono" onClick={() => openExternal(p.url)}>{p.url} <ExternalLink size={12} /></button>}
        actions={
          <>
            <Button onClick={exportReport} busy={exporting} title="Save a Markdown report for the client to your Downloads folder"><Download size={15} /> Client report</Button>
            {u && (
              <>
                <Button onClick={() => playwright(false)} busy={testsBusy === "export"} disabled={!!testsBusy} title="The Automation engineer writes the flows that worked as Playwright tests, in the client's playwright folder">
                  <FileCode size={15} /> Export tests
                </Button>
                <Button onClick={() => playwright(true)} busy={testsBusy === "repair"} disabled={!!testsBusy} title="The Automation engineer runs the Playwright tests and repairs those whose controls moved; a changed result becomes a bug ticket">
                  <Wrench size={15} /> Repair tests
                </Button>
              </>
            )}
            {running ? (
              <>
                {/* Another staff member can start beside the one working */}
                <Button onClick={() => setRunOpen(true)}><Play size={15} /> New work order</Button>
                <Button kind="primary" onClick={() => navigate(`/runs/${running.id}`)}><Radio size={15} className="pulse" /> Watch the work</Button>
              </>
            ) : (
              <Button kind="primary" onClick={() => setRunOpen(true)}><Play size={15} /> New work order</Button>
            )}
          </>
        }
      >
        <Tabs tabs={tabs} value={tab} onChange={setTab} />
      </PageHeader>
      {running && tab !== "runs" && (
        <div className="banner banner-info">
          <Radio size={15} className="pulse" /> A work order started {timeAgo(running.startedAt)} is going on. <button className="link" onClick={() => navigate(`/runs/${running.id}`)}>Watch it live</button>
        </div>
      )}
      {tab === "settings" ? <ProjectSettings project={p} onSaved={project.reload} /> :
        tab === "runs" ? <RunsTab project={p} /> :
        tab === "plans" ? <PlansTab project={p} /> :
        tab === "findings" ? <FindingsTab project={p} /> :
        understanding.error ? <ErrorBox message={understanding.error} onRetry={understanding.reload} /> :
        !u ? (understanding.loading ? <Loading /> : (
          <Empty icon={<FileText size={28} />} title="Nothing learned yet" action={!running && <Button kind="primary" onClick={() => setRunOpen(true)}><Play size={15} /> Give the first work order</Button>}>
            Nobody on the team has visited {p.url} yet. A first work order for the Site analyst reads the site, tries what each page offers, and writes down what they understood.
          </Empty>
        )) :
        tab === "overview" ? <Overview u={u} onTab={setTab} /> :
        tab === "flows" ? <FlowsTab u={u} /> :
        tab === "pages" ? <PagesTab u={u} /> :
        tab === "journeys" ? <JourneysTab u={u} /> :
        <LearnedTab project={p} u={u} />}
      {runOpen && <RunModal project={p} onClose={() => setRunOpen(false)} />}
    </div>
  );
}
