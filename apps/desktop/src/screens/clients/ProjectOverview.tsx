/**
 * A client's first tab: where it stands and what to do next. It leads with the release verdict for a client, the plan and
 * what waits on you for a project manager, and the bugs and work orders for a developer.
 */
import type { ReactNode } from "react";
import { ArrowRight, Bug, CheckCircle2, ClipboardList, Compass, ListChecks, ShieldAlert, ShieldCheck, ShieldQuestion, ShieldX } from "lucide-react";
import { api } from "../../api/client";
import type { Finding, Project, ProjectSummary, Run } from "../../api/types";
import { useApp } from "../../components/Shell";
import { Badge, Button, timeAgo, useLoad } from "../../components/ui";
import { NeedsList } from "../floor/Needs";

const READY = {
  go: { label: "Ready to release", tone: "pass", icon: ShieldCheck },
  go_with_risks: { label: "Ready, with risks", tone: "warn", icon: ShieldAlert },
  no_go: { label: "Not ready to release", tone: "fail", icon: ShieldX },
  none: { label: "Not judged yet", tone: "muted", icon: ShieldQuestion },
} as const;

const AREAS: { name: string; tab: string; agents: string[] }[] = [
  { name: "Does it work", tab: "coverage", agents: ["learning", "functional", "api", "playwright"] },
  { name: "Is it good to use", tab: "coverage", agents: ["accessibility", "speed", "visual", "security"] },
  { name: "Does it work everywhere", tab: "coverage", agents: ["compatibility", "mobile", "localization"] },
];

interface Step { done: boolean; icon: ReactNode; title: string; text: string; action: string; go: () => void }

export function ProjectOverview({ project, summary, tickets, runs, onTab, onStart, learned }: {
  project: Project;
  summary?: ProjectSummary;
  tickets: Finding[];
  runs: Run[];
  onTab: (tab: string) => void;
  onStart: () => void;
  /** What the Site analyst understood of the site, shown under the status for the team */
  learned: ReactNode;
}) {
  const { live, viewAs } = useApp();
  const gates = useLoad(() => api.releaseGates(project.id), [project.id]);
  const plan = useLoad(() => api.getTestPlan(project.id), [project.id]);
  const v = gates.data?.[0];
  const ready = READY[v?.verdict ?? "none"];
  const Icon = ready.icon;
  const open = tickets.filter((t) => t.status === "open");
  const done = new Set(runs.filter((r) => r.status === "completed").map((r) => r.agentId));
  const needs = live.needs.filter((n) => ("projectId" in n && n.projectId === project.id) || ("run" in n && n.run.projectId === project.id));

  const steps: Step[] = [
    { done: !!summary?.overview?.visits, icon: <Compass size={16} />, title: "Map the site", text: "The Site analyst reads each page and tries what it offers.", action: "Start", go: onStart },
    { done: !!plan.data, icon: <ListChecks size={16} />, title: "Plan from requirements", text: "Paste what must work; the Project manager plans who tests what.", action: "Add requirements", go: () => onTab("requirements") },
    { done: done.size > 2, icon: <ClipboardList size={16} />, title: "Test it all", text: "Functional, quality and every-browser checks by the specialists.", action: "See coverage", go: () => onTab("coverage") },
    { done: open.length === 0 && tickets.length > 0, icon: <Bug size={16} />, title: "Decide on the bugs", text: "Mark each ticket a bug, not a bug, or fixed.", action: "Review bugs", go: () => onTab("tickets") },
    { done: !!v, icon: <ShieldCheck size={16} />, title: "Judge the build", text: "The release gate says Go or No-go from all of it.", action: "Release", go: () => onTab("release") },
  ];
  const next = steps.find((s) => !s.done);

  const status = (
    <div className="overview-status">
      <button className={`ready ready-${ready.tone}`} onClick={() => onTab("release")}>
        <Icon size={30} />
        <span className="grow">
          <strong>{ready.label}</strong>
          <span className="small">{v ? `Build ${v.build}, checked ${timeAgo(v.at)}${v.reasons[0] ? ` · ${v.reasons[0]}` : ""}` : "No build has been through the release check yet"}</span>
        </span>
        <ArrowRight size={16} />
      </button>
      <div className="areas areas-wide">
        {AREAS.map((a) => {
          const n = open.filter((b) => a.agents.includes(b.agent)).length;
          const tested = a.agents.some((id) => done.has(id));
          return (
            <button key={a.name} className={`area area-${n ? "fail" : tested ? "pass" : "none"}`} onClick={() => onTab(a.tab)}>
              <span className="small muted">{a.name}</span>
              <strong>{n ? `${n} open problem${n === 1 ? "" : "s"}` : tested ? "No open problems" : "Not tested yet"}</strong>
            </button>
          );
        })}
      </div>
    </div>
  );

  const journey = (
    <div className="card">
      <div className="card-title-row"><h3>Getting to a release</h3>{next && <span className="small muted">Next: {next.title.toLowerCase()}</span>}</div>
      <ol className="to-release">
        {steps.map((s) => (
          <li key={s.title} className={s.done ? "done" : s === next ? "next" : ""}>
            <span className="to-release-icon">{s.done ? <CheckCircle2 size={16} /> : s.icon}</span>
            <div className="grow">
              <strong>{s.title}</strong>
              <p className="small muted">{s.text}</p>
            </div>
            {s === next && <Button small kind="primary" onClick={s.go}>{s.action}</Button>}
          </li>
        ))}
      </ol>
    </div>
  );

  const bugs = (
    <div className="card">
      <div className="card-title-row"><h3>Open bugs</h3><Button small kind="ghost" onClick={() => onTab("tickets")}>All {open.length} <ArrowRight size={13} /></Button></div>
      {open.length === 0 ? <p className="muted small">No open bug.</p> : (
        <ul className="bug-lines">
          {open.slice(0, 6).map((t) => (
            <li key={t.id} className="selectable"><Badge tone={t.severity === "high" ? "fail" : t.severity === "medium" ? "warn" : "muted"}>{t.severity}</Badge> {t.title} {t.page && <span className="mono small muted">{t.page}</span>}</li>
          ))}
        </ul>
      )}
    </div>
  );

  return (
    <div className="stack">
      {status}
      {viewAs !== "client" && needs.length > 0 && (
        <section>
          <h2 className="section-title">Waiting on you</h2>
          <NeedsList needs={needs} empty="" />
        </section>
      )}
      <div className="two-col">
        {viewAs === "developer" ? bugs : journey}
        {viewAs === "developer" ? journey : bugs}
      </div>
      {viewAs !== "client" && learned && (
        <>
          <h2 className="section-title">What the team learned about the site</h2>
          {learned}
        </>
      )}
    </div>
  );
}
