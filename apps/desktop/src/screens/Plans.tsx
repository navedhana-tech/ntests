import { useEffect, useState } from "react";
import { useNavigate } from "react-router";
import { ArrowDown, ArrowUp, ListOrdered, Plus, X } from "../icons";
import { api } from "../api/client";
import type { Agent, FlakyCase, Plan, Project, RunOptions } from "../api/types";
import { useApp } from "../components/Shell";
import { Badge, Button, Empty, ErrorBox, Field, Loading, Modal, Toggle, useLoad } from "../components/ui";
import { StepFields } from "./RunModal";
import { roleOf } from "../words";
import { LineCard } from "./lines/LineCard";

const LEARNER = "learning";

export { describeSchedule } from "./lines/LineCard";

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
  const [gate, setGate] = useState(plan?.gate ?? false);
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
      await api.savePlan({ id: plan?.id ?? "", projectId: project.id, name, steps, schedule, stopOnFailure, gate, lastStartedAt: null, createdAt: "" });
      toast(`Saved pipeline ${name}`, "pass");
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
      title={plan ? `Edit pipeline ${plan.name}` : "New pipeline"}
      onClose={onClose}
      footer={
        <>
          {error && <span className="field-error grow selectable">{error}</span>}
          <Button kind="ghost" onClick={onClose}>Cancel</Button>
          <Button kind="primary" onClick={save} busy={busy} disabled={!name.trim() || !steps.length}>Save pipeline</Button>
        </>
      }
    >
      <div className="form">
        <Field label="Name" hint="Like Nightly, Before release or Smoke test">
          <input className="input" value={name} onChange={(e) => setName(e.target.value)} placeholder="Nightly" autoFocus />
        </Field>
        <div className="field">
          <span className="field-label">Stations, in order</span>
          <span className="muted small">Each station starts when the one before is done, and the whole job shows on one test run page.</span>
        </div>
        {steps.map((step, n) => (
          <div key={n} className="card plan-step">
            <div className="card-title-row">
              <span className="plan-step-no">{n + 1}</span>
              <select className="input grow" value={step.agent || LEARNER} aria-label={`Agent for step ${n + 1}`}
                onChange={(e) => setSteps((all) => all.map((s, i) => (i === n ? newStep(agents.find((a) => a.id === e.target.value), base) : s)))}>
                {agents.map((a) => <option key={a.id} value={a.id}>{roleOf(a).title}{a.enabled ? "" : " (off duty)"}</option>)}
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
          <Field label="Schedule" hint="The pipeline starts while ntests is open, in the tray too. For a server, call ntests plan run from cron or CI.">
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
        <Toggle checked={stopOnFailure} onChange={setStopOnFailure} label="Stop the pipeline when a step fails" hint="Turned off, the next stations work anyway." />
        <Toggle checked={gate} onChange={setGate} label="Judge the build when the pipeline ends" hint="The release gate's Go, Go with risks or No-go on what the pipeline ran, kept in the build history." />
      </div>
    </Modal>
  );
}

export function PlansTab({ project }: { project: Project }) {
  const navigate = useNavigate();
  const { toast, reloadProjects } = useApp();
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
        <p className="muted grow">A pipeline passes the job from one staff member to the next, like the Site analyst learning the site, then the Functional tester testing it. Start it by hand, on a schedule, or from CI with <code>ntests plan run</code>.</p>
        <Button kind="primary" onClick={() => setEditing("new")}><Plus size={15} /> New pipeline</Button>
      </div>
      {!data?.length ? (
        <Empty icon={<ListOrdered size={28} />} title="No pipelines yet">Save the staff you put on a job together, in order, and start them with one click or every night.</Empty>
      ) : data.map((plan) => (
        <LineCard key={plan.id} plan={plan} busy={busy === plan.id} confirmDelete={confirm === plan.id}
          onRun={() => run(plan)} onEdit={() => setEditing(plan)} onDelete={() => remove(plan)} />
      ))}
      {editing && <PlanEditor project={project} plan={editing === "new" ? undefined : editing} onClose={() => setEditing(null)} onSaved={reload} />}
      <Builds project={project} />
    </div>
  );
}

const SAID: Record<string, [string, string]> = { go: ["Go", "pass"], go_with_risks: ["Go with risks", "warn"], no_go: ["No-go", "fail"] };

/** The build history the gate keeps, and the flaky cases waiting for the owner's decision */
function Builds({ project }: { project: Project }) {
  const { toast } = useApp();
  const builds = useLoad(() => api.releaseGates(project.id), [project.id]);
  const flaky = useLoad(() => api.quarantine(project.id), [project.id]);
  const decide = async (id: string, decision: FlakyCase["decision"]) => {
    try {
      await api.decideQuarantine(project.id, id, decision);
      flaky.reload();
    } catch (e) {
      toast((e as Error).message, "fail");
    }
  };
  const cases = Object.entries(flaky.data ?? {});
  return (
    <>
      <h3 className="form-section">Builds</h3>
      {!builds.data?.length ? <p className="muted">No build judged yet. Turn on "Judge the build when the line ends", or run <code>ntests gate</code>.</p> : (
        <table className="table">
          <thead><tr><th>Build</th><th>Verdict</th><th>Why</th><th>When</th></tr></thead>
          <tbody>
            {builds.data.slice(0, 20).map((v, n) => {
              const [label, tone] = SAID[v.verdict] ?? [v.verdict, "muted"];
              return (
                <tr key={n}>
                  <td className="selectable">{v.build}</td>
                  <td><Badge tone={tone}>{label}</Badge></td>
                  <td className="muted small">{[...v.reasons, ...v.risks].slice(0, 2).join("; ") || "Everything passed"}</td>
                  <td className="muted small">{new Date(v.at).toLocaleString()}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      )}
      <h3 className="form-section">Flaky cases</h3>
      {!cases.length ? <p className="muted">None: a case that fails, then passes on its clean re-run, is listed here for you to decide on.</p> : (
        <table className="table">
          <thead><tr><th>Case</th><th>Your decision</th><th /></tr></thead>
          <tbody>
            {cases.map(([id, c]) => (
              <tr key={id}>
                <td className="selectable">{c.title}</td>
                <td><Badge tone={c.decision === "quarantined" ? "warn" : c.decision === "kept" ? "pass" : "muted"}>
                  {c.decision === "quarantined" ? "Quarantined: a risk only" : c.decision === "kept" ? "Kept: counts" : "Waiting for you"}</Badge></td>
                <td className="row-actions">
                  {c.decision !== "quarantined" && <Button small onClick={() => decide(id, "quarantined")}>Quarantine</Button>}
                  {c.decision !== "kept" && <Button small onClick={() => decide(id, "kept")}>Keep counting it</Button>}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </>
  );
}
