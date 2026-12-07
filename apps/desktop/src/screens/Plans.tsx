import { useEffect, useState } from "react";
import { useNavigate } from "react-router";
import { ArrowDown, ArrowUp, CalendarClock, ListOrdered, Pencil, Play, Plus, Radio, Trash2, X } from "lucide-react";
import { api } from "../api/client";
import type { Agent, Plan, Project, RunOptions } from "../api/types";
import { useApp } from "../components/Shell";
import { Badge, Button, Empty, ErrorBox, Field, Loading, Modal, Toggle, timeAgo, useLoad } from "../components/ui";
import { useRole } from "../components/staff";
import { StepFields } from "./RunModal";
import { roleOf } from "../words";

const LEARNER = "learning";

/** "daily 02:00" as people say it. */
export function describeSchedule(schedule: string): string {
  const [kind, time] = schedule.split(" ");
  return kind === "hourly" ? "Every hour" : kind === "daily" ? `Every day at ${time}` : kind === "weekdays" ? `Weekdays at ${time}` : "Started by hand";
}

function newStep(agent: Agent | undefined, base: RunOptions): RunOptions {
  const id = agent?.id ?? LEARNER;
  // The learner's options are the run's own fields, so only other agents keep values
  return { ...base, agent: id, values: id === LEARNER ? {} : Object.fromEntries((agent?.options ?? []).map((o) => [o.name, o.default])) };
}

function PlanEditor({ project, plan, onClose, onSaved }: { project: Project; plan?: Plan; onClose: () => void; onSaved: () => void }) {
  const { toast } = useApp();
  const [agents, setAgents] = useState<Agent[]>([]);
  // Scheduled steps run unattended, so the browser is hidden by default
  const [base, setBase] = useState<RunOptions>({ visits: 2, actions: 40, headless: true, allowForms: false, vision: false });
  const [name, setName] = useState(plan?.name ?? "");
  const [steps, setSteps] = useState<RunOptions[]>(plan?.steps ?? []);
  const [kind, setKind] = useState(plan?.schedule.split(" ")[0] ?? "");
  const [time, setTime] = useState(plan?.schedule.split(" ")[1] ?? "02:00");
  const [stopOnFailure, setStopOnFailure] = useState(plan?.stopOnFailure ?? true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => {
    Promise.all([api.listAgents(true), api.getSettings()]).then(([all, settings]) => {
      const usable = all.filter((a) => a.command.length > 0);
      const defaults = { visits: settings.defaultVisits, actions: settings.defaultActions, headless: true, allowForms: false, vision: false };
      setAgents(usable);
      setBase(defaults);
      if (!plan) setSteps([newStep(usable.find((a) => a.id === LEARNER), defaults)]);
    }).catch((e) => setError(e.message));
  }, []);
  const agentOf = (step: RunOptions) => agents.find((a) => a.id === (step.agent || LEARNER));
  const change = (n: number, patch: Partial<RunOptions>) => setSteps((all) => all.map((s, i) => (i === n ? { ...s, ...patch } : s)));
  const move = (n: number, by: number) => setSteps((all) => {
    const next = [...all];
    [next[n], next[n + by]] = [next[n + by], next[n]];
    return next;
  });

  const save = async () => {
    setBusy(true);
    setError("");
    try {
      const schedule = kind === "" ? "" : kind === "hourly" ? "hourly" : `${kind} ${time}`;
      await api.savePlan({ id: plan?.id ?? "", projectId: project.id, name, steps, schedule, stopOnFailure, lastStartedAt: null, createdAt: "" });
      toast(`Saved line ${name}`, "pass");
      onSaved();
      onClose();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal
      wide
      title={plan ? `Edit line ${plan.name}` : "New line"}
      onClose={onClose}
      footer={
        <>
          {error && <span className="field-error grow selectable">{error}</span>}
          <Button kind="ghost" onClick={onClose}>Cancel</Button>
          <Button kind="primary" onClick={save} busy={busy} disabled={!name.trim() || !steps.length}>Save line</Button>
        </>
      }
    >
      <div className="form">
        <Field label="Name" hint="Like Nightly, Before release or Smoke test">
          <input className="input" value={name} onChange={(e) => setName(e.target.value)} placeholder="Nightly" autoFocus />
        </Field>
        <div className="field">
          <span className="field-label">Stations, in order</span>
          <span className="muted small">Each station starts when the one before is done, and the whole job shows on one work order page.</span>
        </div>
        {steps.map((step, n) => (
          <div key={n} className="card plan-step">
            <div className="card-title-row">
              <span className="plan-step-no">{n + 1}</span>
              <select className="input grow" value={step.agent || LEARNER} aria-label={`Agent for step ${n + 1}`}
                onChange={(e) => setSteps((all) => all.map((s, i) => (i === n ? newStep(agents.find((a) => a.id === e.target.value), base) : s)))}>
                {agents.map((a) => <option key={a.id} value={a.id}>{roleOf(a.id, a.name).title}{a.enabled ? "" : " (off duty)"}</option>)}
              </select>
              <button className="icon-btn" title="Earlier" aria-label="Move earlier" disabled={n === 0} onClick={() => move(n, -1)}><ArrowUp size={15} /></button>
              <button className="icon-btn" title="Later" aria-label="Move later" disabled={n === steps.length - 1} onClick={() => move(n, 1)}><ArrowDown size={15} /></button>
              <button className="icon-btn" title="Remove" aria-label="Remove station" onClick={() => setSteps((all) => all.filter((_, i) => i !== n))}><X size={15} /></button>
            </div>
            <StepFields agent={agentOf(step)} step={step} onChange={(patch) => change(n, patch)} project={project} />
          </div>
        ))}
        {steps.length < 10 && (
          <div><Button small onClick={() => setSteps((all) => [...all, newStep(agents.find((a) => a.id !== LEARNER) ?? agents[0], base)])}><Plus size={13} /> Add station</Button></div>
        )}
        <h3 className="form-section">When</h3>
        <div className="form-row">
          <Field label="Schedule" hint="The line starts while ntests is open, in the tray too. For a server, call ntests plan run from cron or CI.">
            <select className="input" value={kind} onChange={(e) => setKind(e.target.value)}>
              <option value="">By hand only</option>
              <option value="hourly">Every hour</option>
              <option value="daily">Every day</option>
              <option value="weekdays">Weekdays</option>
            </select>
          </Field>
          {(kind === "daily" || kind === "weekdays") && (
            <Field label="At" hint="Your local time">
              <input className="input" type="time" value={time} onChange={(e) => setTime(e.target.value)} />
            </Field>
          )}
        </div>
        <Toggle checked={stopOnFailure} onChange={setStopOnFailure} label="Stop the line when a station fails" hint="Turned off, the next stations work anyway." />
      </div>
    </Modal>
  );
}

export function PlansTab({ project }: { project: Project }) {
  const navigate = useNavigate();
  const { toast, reloadProjects } = useApp();
  const role = useRole();
  const { data, error, loading, reload } = useLoad(() => api.listPlans(project.id), [project.id]);
  const [editing, setEditing] = useState<Plan | "new" | null>(null);
  const [busy, setBusy] = useState("");
  const [confirm, setConfirm] = useState("");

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
  const remove = async (plan: Plan) => {
    if (confirm !== plan.id) return setConfirm(plan.id);
    try {
      await api.deletePlan(plan.id);
      reload();
    } catch (e) {
      toast((e as Error).message, "fail");
    }
  };

  if (error) return <ErrorBox message={error} onRetry={reload} />;
  if (loading && !data) return <Loading />;
  return (
    <div className="stack">
      <div className="toolbar">
        <p className="muted grow">A line passes the job from one staff member to the next, like the Site analyst learning the site, then the Functional tester testing it. Start it by hand, on a schedule, or from CI with <code>ntests plan run</code>.</p>
        <Button kind="primary" onClick={() => setEditing("new")}><Plus size={15} /> New line</Button>
      </div>
      {!data?.length ? (
        <Empty icon={<ListOrdered size={28} />} title="No lines yet">Save the staff you put on a job together, in order, and start them with one click or every night.</Empty>
      ) : data.map((plan) => (
        <div key={plan.id} className="card">
          <div className="card-title-row">
            <h3>{plan.name} {plan.running && <Badge tone="info"><Radio size={11} className="pulse" /> Working</Badge>}</h3>
            <span className="badges">
              <Button small kind="ghost" onClick={() => setEditing(plan)}><Pencil size={13} /> Edit</Button>
              <Button small kind={confirm === plan.id ? "danger" : "ghost"} onClick={() => remove(plan)}><Trash2 size={13} /> {confirm === plan.id ? "Delete?" : "Delete"}</Button>
              <Button small kind="primary" onClick={() => run(plan)} busy={busy === plan.id} disabled={plan.running}><Play size={13} /> Start now</Button>
            </span>
          </div>
          <ol className="plan-steps">
            {plan.steps.map((s, n) => <li key={n}>{role(s.agent || LEARNER).title}{(s.agent || LEARNER) === LEARNER && <span className="muted small"> {s.visits} x {s.actions}</span>}</li>)}
          </ol>
          <p className="small muted">
            <CalendarClock size={13} /> {describeSchedule(plan.schedule)}
            {" · "}{plan.lastStartedAt ? `last started ${timeAgo(plan.lastStartedAt)}` : "not started yet"}
            {plan.stopOnFailure ? " · stops when a station fails" : " · every station works"}
          </p>
        </div>
      ))}
      {editing && <PlanEditor project={project} plan={editing === "new" ? undefined : editing} onClose={() => setEditing(null)} onSaved={reload} />}
    </div>
  );
}
