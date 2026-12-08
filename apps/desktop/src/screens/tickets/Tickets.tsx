import { useEffect, useState } from "react";
import { api } from "../../api/client";
import type { TriageStatus } from "../../api/types";
import { PageHeader, useApp } from "../../components/Shell";
import { ErrorBox, Loading } from "../../components/ui";
import { Board, type Ticket } from "./Board";

/** Every client's bug tickets on one board. */
export function Tickets() {
  const { projects, reloadProjects, toast } = useApp();
  const [tickets, setTickets] = useState<Ticket[]>();
  const [error, setError] = useState("");
  // Fetched again when a client's count of new tickets changes, as a work order files more
  const key = projects.map((p) => `${p.project.id}:${p.openFindings}`).join(",");
  useEffect(() => {
    let alive = true;
    Promise.all(projects.map((p) => api.listFindings(p.project.id).then((all) => all.map((f) => ({ ...f, projectId: p.project.id })))))
      .then((all) => alive && (setTickets(all.flat()), setError("")))
      .catch((e) => alive && setError((e as Error).message));
    return () => {
      alive = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key]);
  const triage = async (t: Ticket, status: TriageStatus, note: string) => {
    try {
      await api.triageFinding(t.projectId, t.id, status, note);
      setTickets((all) => all?.map((x) => (x.id === t.id && x.projectId === t.projectId ? { ...x, status, note } : x)));
      reloadProjects();
    } catch (e) {
      toast((e as Error).message, "fail");
    }
  };
  return (
    <div className="page page-wide">
      <PageHeader title="Bug board" subtitle="What the team filed, with its evidence, for you to decide. A ticket isn't a judged bug yet: a flow can fail because an agent misread the page." />
      {error ? <ErrorBox message={error} /> : !tickets ? <Loading /> : <Board tickets={tickets} showClient onTriage={triage} />}
    </div>
  );
}
