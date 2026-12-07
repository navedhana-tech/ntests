import { useState } from "react";
import { CheckCircle2, ShieldCheck } from "lucide-react";
import { api } from "../api/client";
import type { Finding, Project, TriageStatus } from "../api/types";
import { useApp } from "../components/Shell";
import { Badge, Button, Empty, ErrorBox, Loading, useLoad } from "../components/ui";
import { useAgentName } from "./Agents";

const KINDS: Record<string, string> = {
  regression: "Regression",
  broken_flow: "Flow did not work",
  accepted_bad_input: "Accepted bad input",
  page_error: "Page or request error",
  data_check: "Wrong data",
  broken_journey: "Journey broke",
  changed_behaviour: "Changed behaviour",
  accessibility: "Accessibility",
  slow_page: "Slow page",
  looks_different: "Looks different",
  reported: "Reported by an agent",
};

const SEVERITY_TONE = { high: "fail", medium: "warn", low: "muted" } as const;

function FindingCard({ finding, onTriage, agent }: { finding: Finding; onTriage: (status: TriageStatus, note: string) => Promise<void>; agent?: string }) {
  const [note, setNote] = useState(finding.note);
  const [busy, setBusy] = useState<TriageStatus | null>(null);
  const act = async (status: TriageStatus) => {
    setBusy(status);
    await onTriage(status, note);
    setBusy(null);
  };
  return (
    <div className={`card finding${finding.status !== "open" ? " finding-closed" : ""}`}>
      <div className="card-row">
        <Badge tone={SEVERITY_TONE[finding.severity]}>{finding.severity}</Badge>
        <Badge>{KINDS[finding.kind] ?? finding.kind}</Badge>
        {agent && <Badge tone="info">{agent}</Badge>}
        {finding.page && <span className="mono small muted">{finding.page}</span>}
        <span className="grow" />
        {finding.lastSeenVisit > 0 && <span className="muted small">visit {finding.lastSeenVisit}</span>}
      </div>
      <h3 className="selectable">{finding.title}</h3>
      <pre className="evidence selectable">{finding.evidence}</pre>
      <p className="small"><span className="muted">To confirm:</span> {finding.nextStep}</p>
      <div className="card-foot">
        <input className="input input-small grow" placeholder="Note for your team (optional)" value={note} onChange={(e) => setNote(e.target.value)} />
        {finding.status === "open" ? (
          <>
            <Button small onClick={() => act("not_a_bug")} busy={busy === "not_a_bug"}>Not a bug</Button>
            <Button small kind="primary" onClick={() => act("fixed")} busy={busy === "fixed"}><CheckCircle2 size={14} /> Fixed</Button>
          </>
        ) : (
          <>
            <Badge tone={finding.status === "fixed" ? "pass" : "muted"}>{finding.status === "fixed" ? "Marked fixed" : "Not a bug"}</Badge>
            <Button small kind="ghost" onClick={() => act("open")} busy={busy === "open"}>Reopen</Button>
          </>
        )}
      </div>
    </div>
  );
}

export function FindingsTab({ project }: { project: Project }) {
  const { reloadProjects, toast } = useApp();
  const { data, error, loading, reload, setData } = useLoad(() => api.listFindings(project.id), [project.id]);
  const [show, setShow] = useState<"open" | "all">("open");
  const [agent, setAgent] = useState("");
  const agentName = useAgentName();
  if (error) return <ErrorBox message={error} onRetry={reload} />;
  if (loading && !data) return <Loading />;
  const every = data ?? [];
  // Which agent found each one matters only once more than one has
  const agentIds = [...new Set(every.map((f) => f.agent))];
  const all = every.filter((f) => !agent || f.agent === agent);
  const shown = all.filter((f) => show === "all" || f.status === "open");
  const triage = async (f: Finding, status: TriageStatus, note: string) => {
    try {
      await api.triageFinding(project.id, f.id, status, note);
      setData(every.map((x) => (x.id === f.id ? { ...x, status, note } : x)));
      reloadProjects();
    } catch (e) {
      toast((e as Error).message, "fail");
    }
  };
  return (
    <div className="stack">
      <div className="toolbar">
        <p className="muted grow">Evidence the agents kept for a tester to confirm. These are not judged bugs: a flow can fail because the agent misread the page.</p>
        {agentIds.length > 1 && (
          <select className="input input-small" value={agent} onChange={(e) => setAgent(e.target.value)} aria-label="Agent">
            <option value="">All agents</option>
            {agentIds.map((id) => <option key={id} value={id}>{agentName(id)}</option>)}
          </select>
        )}
        <div className="segmented">
          <button className={show === "open" ? "active" : ""} onClick={() => setShow("open")}>Open <span className="tab-count">{all.filter((f) => f.status === "open").length}</span></button>
          <button className={show === "all" ? "active" : ""} onClick={() => setShow("all")}>All <span className="tab-count">{all.length}</span></button>
        </div>
      </div>
      {shown.length === 0 ? (
        <Empty icon={<ShieldCheck size={28} />} title={all.length ? "Nothing open" : "No findings yet"}>
          {all.length ? "Everything found so far has been triaged." : "Findings appear when a flow fails, the site accepts bad input, a page shows errors, or data is wrong."}
        </Empty>
      ) : shown.map((f) => <FindingCard key={f.id} finding={f} agent={agentIds.length > 1 ? agentName(f.agent) : undefined} onTriage={(s, n) => triage(f, s, n)} />)}
    </div>
  );
}
