import { useState } from "react";
import { ShieldCheck } from "lucide-react";
import { api } from "../api/client";
import type { Finding, Project, TriageStatus } from "../api/types";
import { useApp } from "../components/Shell";
import { useRole } from "../components/staff";
import { TicketCard } from "../components/TicketCard";
import { Empty, ErrorBox, Loading, useLoad } from "../components/ui";

export function FindingsTab({ project }: { project: Project }) {
  const { reloadProjects, toast } = useApp();
  const { data, error, loading, reload, setData } = useLoad(() => api.listFindings(project.id), [project.id]);
  const [show, setShow] = useState<"open" | "all">("open");
  const [agent, setAgent] = useState("");
  const role = useRole();
  if (error) return <ErrorBox message={error} onRetry={reload} />;
  if (loading && !data) return <Loading />;
  const every = data ?? [];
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
        <p className="muted grow">Tickets the team filed with their evidence, for you to decide. A ticket is not yet a judged bug: a flow can fail because the agent misread the page.</p>
        {agentIds.length > 1 && (
          <select className="input input-small" value={agent} onChange={(e) => setAgent(e.target.value)} aria-label="Filed by">
            <option value="">Filed by anyone</option>
            {agentIds.map((id) => <option key={id} value={id}>{role(id).title}</option>)}
          </select>
        )}
        <div className="segmented">
          <button className={show === "open" ? "active" : ""} onClick={() => setShow("open")}>New <span className="tab-count">{all.filter((f) => f.status === "open").length}</span></button>
          <button className={show === "all" ? "active" : ""} onClick={() => setShow("all")}>All <span className="tab-count">{all.length}</span></button>
        </div>
      </div>
      {shown.length === 0 ? (
        <Empty icon={<ShieldCheck size={28} />} title={all.length ? "No new tickets" : "No tickets yet"}>
          {all.length ? "You've decided on every ticket filed so far." : "The team files a ticket when a flow fails, the site accepts bad input, a page shows errors, or data is wrong."}
        </Empty>
      ) : shown.map((f) => <TicketCard key={f.id} finding={f} filedBy={role(f.agent)} onTriage={(s, n) => triage(f, s, n)} />)}
    </div>
  );
}
