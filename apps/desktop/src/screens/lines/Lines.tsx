import { useState } from "react";
import { useNavigate } from "react-router";
import { ListOrdered } from "lucide-react";
import { api } from "../../api/client";
import type { Plan } from "../../api/types";
import { PageHeader, useApp } from "../../components/Shell";
import { Empty } from "../../components/ui";
import { LineCard } from "./LineCard";

/** Every client's lines in one place: what runs on a schedule, and how each line last went. */
export function Lines() {
  const { live, projects, toast, reloadProjects } = useApp();
  const navigate = useNavigate();
  const [busy, setBusy] = useState("");
  const client = (id: string) => projects.find((p) => p.project.id === id)?.project.name ?? "a removed project";
  const run = async (plan: Plan) => {
    setBusy(plan.id);
    try {
      const first = await api.runPlan(plan.id);
      reloadProjects();
      navigate(`/runs/${first.id}`);
    } catch (e) {
      toast((e as Error).message, "fail");
      setBusy("");
    }
  };
  const plans = [...live.plans].sort((a, b) => client(a.projectId).localeCompare(client(b.projectId)) || a.name.localeCompare(b.name));
  return (
    <div className="page">
      <PageHeader title="Pipelines" subtitle="Testers in order, passing a job along: each step starts when the one before is done. Make or change one on its project's Pipelines tab." />
      {plans.length === 0 ? (
        <Empty icon={<ListOrdered size={28} />} title="No pipelines yet">A project's Pipelines tab saves the staff you put on a job together, in order, to start with one click or on a schedule.</Empty>
      ) : (
        <div className="stack">
          {plans.map((plan) => (
            <LineCard key={plan.id} plan={plan} client={client(plan.projectId)} busy={busy === plan.id}
              onRun={() => run(plan)} onEdit={() => navigate(`/p/${plan.projectId}?tab=lines`)} />
          ))}
        </div>
      )}
    </div>
  );
}
