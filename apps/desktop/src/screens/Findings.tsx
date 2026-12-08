import { api } from "../api/client";
import type { Project, TriageStatus } from "../api/types";
import { useApp } from "../components/Shell";
import { ErrorBox, Loading, useLoad } from "../components/ui";
import { Board, type Ticket } from "./tickets/Board";

/** A client's bug board. */
export function FindingsTab({ project }: { project: Project }) {
  const { reloadProjects, toast } = useApp();
  const { data, error, loading, reload, setData } = useLoad(() => api.listFindings(project.id), [project.id]);
  if (error) return <ErrorBox message={error} onRetry={reload} />;
  if (loading && !data) return <Loading />;
  const tickets: Ticket[] = (data ?? []).map((f) => ({ ...f, projectId: project.id }));
  const triage = async (t: Ticket, status: TriageStatus, note: string) => {
    try {
      await api.triageFinding(project.id, t.id, status, note);
      setData((data ?? []).map((x) => (x.id === t.id ? { ...x, status, note } : x)));
      reloadProjects();
    } catch (e) {
      toast((e as Error).message, "fail");
    }
  };
  return <Board tickets={tickets} onTriage={triage} />;
}
