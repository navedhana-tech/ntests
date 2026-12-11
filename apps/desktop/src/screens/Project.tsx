import { useEffect, useState, type ReactNode } from "react";
import { useNavigate, useParams, useSearchParams } from "react-router";
import { Download, ExternalLink, FileText, Play, Radio } from "../icons";
import { api, onRunUpdate } from "../api/client";
import type { Project as ProjectT, Understanding } from "../api/types";
import { PageHeader, useApp } from "../components/Shell";
import { Badge, Button, Empty, ErrorBox, Loading, RunStatusBadge, Stat, Tabs, VerdictBadge, duration, timeAgo, useLoad } from "../components/ui";
import { RunModal } from "./RunModal";
import { useRole } from "../components/staff";
import { PlansTab } from "./Plans";
import { FlowsTab, JourneysTab, LearnedTab, PagesTab } from "./Knowledge";
import { FindingsTab } from "./Findings";
import { ProjectSettings, TestDataTab } from "./ProjectSettings";
import { LookChanges } from "./clients/LookChanges";
import { Requirements } from "./clients/Requirements";
import { Coverage } from "./clients/Coverage";
import { ProjectOverview } from "./clients/ProjectOverview";
import { Builds } from "./clients/Builds";
import { SiteMapGrid } from "./clients/SiteMap";
import { Release } from "./clients/Release";
import { openExternal } from "./util";

function Overview({ u, onTab }: { u: Understanding; onTab: (t: string) => void }) {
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
          <div className="card-title-row"><h3>Needs a look</h3><Button small kind="ghost" onClick={() => onTab("findings")}>All bugs</Button></div>
          {broken.length === 0 ? <p className="muted">No flow failed. Check the bugs for errors and wrong data.</p> : (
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
  if (!data?.length) return <Empty title="No test runs yet" />;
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

type Tab = "overview" | "requirements" | "coverage" | "release" | "builds" | "tickets" | "sitemap" | "history" | "lines" | "report" | "data" | "settings";
type SiteView = "map" | "looks" | "flows" | "pages" | "journeys" | "learned";
/** Tabs before the client page was regrouped, so old links (notifications, bookmarks) still land well */
const OLD: Record<string, [Tab, SiteView?]> = {
  brief: ["overview"], findings: ["tickets"], runs: ["history"], plans: ["lines"],
  flows: ["sitemap", "flows"], pages: ["sitemap", "pages"], journeys: ["sitemap", "journeys"], learned: ["sitemap", "learned"],
};
const TABS: Tab[] = ["overview", "settings", "requirements", "coverage", "release", "builds", "tickets", "sitemap", "history", "lines", "report", "data"];

/** How the site's results changed between visits: what broke and what was fixed, newest visit first. */
function Changes({ u }: { u: Understanding }) {
  if (u.changes.length === 0) return <p className="muted">No flow changed its result between visits yet.</p>;
  const visits = [...new Set(u.changes.map((c) => c.afterVisit))].sort((a, b) => b - a);
  return (
    <div className="stack">
      {visits.map((v) => (
        <div key={v} className="card">
          <h3>Visit {v}</h3>
          <ul className="list">
            {u.changes.filter((c) => c.afterVisit === v).map((c) => (
              <li key={c.flowId} className="selectable">
                {c.kind === "broke" ? <Badge tone="fail">Broke</Badge> : <Badge tone="pass">Fixed</Badge>} {c.goal} <span className="mono muted small">{c.page}</span>
              </li>
            ))}
          </ul>
        </div>
      ))}
    </div>
  );
}

function Report({ project }: { project: ProjectT }) {
  const { toast } = useApp();
  const { data, error, loading, reload } = useLoad(() => api.reportMarkdown(project.id), [project.id]);
  const [exporting, setExporting] = useState(false);
  const exportReport = async () => {
    setExporting(true);
    try {
      toast(`Report saved to ${await api.exportReport(project.id)}`, "pass");
    } catch (e) {
      toast((e as Error).message, "fail");
    } finally {
      setExporting(false);
    }
  };
  return (
    <div className="stack">
      <div className="toolbar">
        <p className="muted grow">The report to hand over: what the site is, what was tested, the bugs you confirmed, and what's still open. Saved as Markdown in your Downloads folder.</p>
        <Button kind="primary" onClick={exportReport} busy={exporting}><Download size={15} /> Save the report</Button>
      </div>
      {error ? <ErrorBox message={error} onRetry={reload} /> : loading && !data ? <Loading /> : <pre className="card report-preview selectable">{data}</pre>}
    </div>
  );
}

export function Project() {
  const { projectId = "" } = useParams();
  const [params, setParams] = useSearchParams();
  const asked = params.get("tab") ?? "overview";
  const [tab, oldView] = OLD[asked] ?? [TABS.includes(asked as Tab) ? (asked as Tab) : "overview"];
  const view = (params.get("view") as SiteView) ?? oldView ?? "map";
  const setTab = (t: Tab, v?: SiteView) => setParams(v ? { tab: t, view: v } : { tab: t }, { replace: true });
  const navigate = useNavigate();
  const { projects, toast, live, viewAs } = useApp();
  const summary = projects.find((p) => p.project.id === projectId);
  const project = useLoad(() => api.getProject(projectId), [projectId]);
  const understanding = useLoad(() => api.understanding(projectId), [projectId]);
  const tickets = useLoad(() => api.listFindings(projectId), [projectId, summary?.openFindings]);
  const [runOpen, setRunOpen] = useState<false | { agent?: string }>(false);
  const [testsBusy, setTestsBusy] = useState<"" | "export" | "repair">("");

  // What a run learns shows here as soon as it ends
  useEffect(() => onRunUpdate((u) => u.type === "Ended" && u.run.projectId === projectId && understanding.reload()), [projectId, understanding.reload]);

  if (project.error) return <div className="page"><ErrorBox message={project.error} onRetry={project.reload} /></div>;
  if (!project.data) return <div className="page"><Loading /></div>;
  const p = project.data;
  const u = understanding.data;
  const running = summary?.running;

  // Both run as the Automation engineer, so their log, tickets and end show on the work order like any other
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
  const onOverviewTab = (t: string) => {
    const [to, v] = OLD[t] ?? (TABS.includes(t as Tab) ? [t as Tab] : ["overview"]);
    setTab(to, v);
  };

  const all: Record<Tab, { label: string; count?: number }> = {
    overview: { label: "Overview" },
    requirements: { label: "Requirements" },
    coverage: { label: "What was tested" },
    release: { label: "Release" },
    builds: { label: "Builds and trends" },
    tickets: { label: "Bugs", count: summary?.openFindings },
    sitemap: { label: "Site map", count: u?.pages.length },
    history: { label: "Test runs" },
    lines: { label: "Pipelines" },
    report: { label: "Report" },
    data: { label: "Logins and data" },
    settings: { label: "Settings" },
  };
  // Each kind of user's tabs, most used first; a tab reached by a link shows even when the view leaves it out
  const order: Record<typeof viewAs, Tab[]> = {
    client: ["overview", "release", "builds", "tickets", "coverage", "report"],
    manager: ["overview", "requirements", "coverage", "release", "builds", "tickets", "sitemap", "lines", "history", "report", "data", "settings"],
    developer: ["overview", "tickets", "history", "builds", "sitemap", "coverage", "release", "lines", "data", "settings"],
  };
  const shown = order[viewAs].includes(tab) ? order[viewAs] : [...order[viewAs], tab];
  const tabs = shown.map((id) => ({ id, ...all[id] }));
  const saveReport = async () => {
    try {
      toast(`Report saved to ${await api.exportReport(p.id)}`, "pass");
    } catch (e) {
      toast((e as Error).message, "fail");
    }
  };
  const nothingYet = (
    <Empty icon={<FileText size={28} />} title="Nothing learned yet" action={!running && <Button kind="primary" onClick={() => setRunOpen({})}><Play size={15} /> Give the first test run</Button>}>
      Nobody on the team has visited {p.url} yet. A first test run by the Site analyst reads the site, tries what each page offers, and writes down what they understood.
    </Empty>
  );
  const needsU = (show: (u: Understanding) => ReactNode) =>
    understanding.error ? <ErrorBox message={understanding.error} onRetry={understanding.reload} /> : !u ? (understanding.loading ? <Loading /> : nothingYet) : show(u);

  return (
    <div className={`page${tab === "tickets" ? " page-wide" : ""}`}>
      <PageHeader
        title={<>{p.name} <Badge tone="info">Web</Badge> <Badge tone={p.environment === "production" ? "warn" : "muted"}>{p.environment}</Badge></>}
        subtitle={<button className="link mono" onClick={() => openExternal(p.url)}>{p.url} <ExternalLink size={12} /></button>}
        actions={viewAs === "client" ? <Button kind="primary" onClick={saveReport}><Download size={15} /> Download the report</Button> : running ? (
          <>
            {/* Another staff member can start beside the one working */}
            <Button onClick={() => setRunOpen({})}><Play size={15} /> New test run</Button>
            <Button kind="primary" onClick={() => navigate(`/runs/${running.id}`)}><Radio size={15} className="pulse" /> Watch the work</Button>
          </>
        ) : <Button kind="primary" onClick={() => setRunOpen({})}><Play size={15} /> New test run</Button>}
      >
        <Tabs tabs={tabs} value={tab} onChange={(t) => setTab(t)} />
      </PageHeader>
      {running && tab !== "history" && (
        <div className="banner banner-info">
          <Radio size={15} className="pulse" /> A test run started {timeAgo(running.startedAt)} is going on. <button className="link" onClick={() => navigate(`/runs/${running.id}`)}>Watch it live</button>
        </div>
      )}
      {tab === "overview" ? (
        <ProjectOverview project={p} summary={summary} tickets={tickets.data ?? []} runs={(live.runs ?? []).filter((r) => r.projectId === p.id)}
          onTab={onOverviewTab} onStart={() => setRunOpen({})} learned={u ? <Overview u={u} onTab={onOverviewTab} /> : null} />
      ) : tab === "settings" ? (
        <div className="stack">
          <p className="muted">What the team knows about {p.name} before they start: its address, what they may do there, test logins and values.</p>
          <ProjectSettings project={p} onSaved={project.reload} />
        </div>
) : tab === "requirements" ? <Requirements project={p} /> : tab === "coverage" ? (
        <Coverage u={u} runs={(live.runs ?? []).filter((r) => r.projectId === p.id)} tickets={tickets.data ?? []}
          onStart={(agent) => setRunOpen({ agent })} onTests={playwright} testsBusy={testsBusy} />
      ) : tab === "release" ? <Release project={p} /> :
        tab === "builds" ? <Builds project={p} u={u} /> :
        tab === "tickets" ? <FindingsTab project={p} /> :
        tab === "lines" ? <PlansTab project={p} /> :
        tab === "data" ? <TestDataTab project={p} testAccounts={u?.testAccounts ?? []} onSaved={project.reload} /> :
        tab === "report" ? <Report project={p} /> :
        tab === "history" ? (
          <div className="stack">
            <RunsTab project={p} />
            <h2 className="section-title">What changed between visits</h2>
            {needsU((u) => <Changes u={u} />)}
          </div>
        ) : needsU((u) => (
          <div className="stack">
            <div className="segmented" role="tablist" aria-label="Site map">
              {([["map", "Map"], ["looks", "Look changes"], ["flows", "Flows"], ["pages", "Pages"], ["journeys", "Journeys"], ["learned", "What the analyst learned"]] as [SiteView, string][]).map(([id, label]) => (
                <button key={id} role="tab" aria-selected={view === id} className={view === id ? "active" : ""} onClick={() => setTab("sitemap", id)}>{label}</button>
              ))}
            </div>
            {view === "map" ? <SiteMapGrid u={u} tickets={tickets.data ?? []} onOpenPage={() => setTab("sitemap", "pages")} /> : view === "looks" ? <LookChanges projectId={p.id} /> : view === "pages" ? <PagesTab u={u} /> : view === "journeys" ? <JourneysTab u={u} /> : view === "learned" ? <LearnedTab project={p} u={u} /> : <FlowsTab u={u} />}
          </div>
        ))}
      {runOpen && <RunModal project={p} agent={runOpen.agent} onClose={() => setRunOpen(false)} />}
    </div>
  );
}
