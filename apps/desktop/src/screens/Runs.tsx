import { useNavigate } from "react-router";
import { History } from "lucide-react";
import { api } from "../api/client";
import { PageHeader, useApp } from "../components/Shell";
import { Empty, ErrorBox, Loading, RunStatusBadge, duration, timeAgo, useLoad } from "../components/ui";
import { useRole } from "../components/staff";

export function Runs() {
  const navigate = useNavigate();
  const { projects } = useApp();
  const { data, error, loading, reload } = useLoad(() => api.listRuns(undefined, 200), []);
  const role = useRole();
  const name = (id: string) => projects.find((p) => p.project.id === id)?.project.name ?? "A removed client";
  return (
    <div className="page">
      <PageHeader title="Work orders" subtitle="Every job the team took on, for every client, newest first. Work orders started from the CLI show here too." />
      {error ? <ErrorBox message={error} onRetry={reload} /> : loading && !data ? <Loading /> : !data?.length ? (
        <Empty icon={<History size={28} />} title="No work orders yet">Open a client and give the team a work order.</Empty>
      ) : (
        <table className="table runs-table">
          <thead><tr><th>Client</th><th>Started</th><th>Staff</th><th>Status</th><th>Visits</th><th>Took</th><th>Result</th></tr></thead>
          <tbody>
            {data.map((r) => (
              <tr key={r.id} className="clickable" onClick={() => navigate(`/runs/${r.id}`)}>
                <td>{name(r.projectId)}</td>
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
      )}
    </div>
  );
}
