import { useEffect, useState } from "react";
import { useNavigate } from "react-router";
import { AlertTriangle, Info } from "lucide-react";
import { api } from "../api/client";
import type { Agent, AgentOption, Project, Run, RunOptions } from "../api/types";
import { useApp } from "../components/Shell";
import { Button, Field, Modal, Toggle } from "../components/ui";
import { roleOf } from "../words";

const LEARNER = "learning";

/** A field for one option from an agent's agent.json. */
function OptionField({ option, value, onChange, project }: { option: AgentOption; value: unknown; onChange: (v: unknown) => void; project: Project }) {
  if (option.kind === "bool") {
    const blocked = option.needsConsent && !project.allowForms;
    return <Toggle checked={value === true} disabled={blocked} onChange={onChange} label={option.label} hint={blocked ? "Turned off in this client's settings." : option.help} />;
  }
  return (
    <Field label={option.label} hint={option.help}>
      <input
        className="input"
        type={option.kind === "int" ? "number" : "text"}
        value={String(value ?? "")}
        onChange={(e) => onChange(option.kind === "int" ? Number(e.target.value) : e.target.value)}
      />
    </Field>
  );
}

/** The fields of one agent's run: the site learner's own, or the options from another agent's agent.json. */
export function StepFields({ agent, step, onChange, project }: { agent?: Agent; step: RunOptions; onChange: (patch: Partial<RunOptions>) => void; project: Project }) {
  if (!agent || agent.id === LEARNER) {
    return (
      <>
        <div className="form-row">
          <Field label="Visits" hint="2 or 3 shows what the analyst learns over time">
            <input className="input" type="number" min={1} max={10} value={step.visits} onChange={(e) => onChange({ visits: Number(e.target.value) })} />
          </Field>
          <Field label="Actions per visit" hint="Clicks, fills and page openings">
            <input className="input" type="number" min={1} max={500} value={step.actions} onChange={(e) => onChange({ actions: Number(e.target.value) })} />
          </Field>
        </div>
        <Toggle checked={!step.headless} onChange={(v) => onChange({ headless: !v })} label="Show the browser" hint="Watch the team work. Hide it to work in the background." />
        <Toggle
          checked={step.allowForms}
          onChange={(v) => onChange({ allowForms: v })}
          disabled={!project.allowForms}
          label="Submit forms"
          hint={project.allowForms ? "Sign-ups, sign-ins and other forms are sent with test data." : "Turned off in this client's settings. The team fills forms but doesn't send them."}
        />
        <Toggle
          checked={Number(step.values?.askBeforeRisky ?? 0) > 0}
          onChange={(v) => onChange({ values: { ...step.values, askBeforeRisky: v ? 120 : 0 } })}
          label="Ask me before risky actions"
          hint="Deleting, paying, publishing or changing security settings wait up to 2 minutes for you to allow them in the work order. Off, they are never done."
        />
      </>
    );
  }
  if (!agent.options.length) return <p className="muted small">{roleOf(agent).title} needs no instructions.</p>;
  return (
    <>
      {agent.options.map((o) => (
        <OptionField key={o.name} option={o} project={project} value={step.values?.[o.name] ?? o.default}
          onChange={(v) => onChange({ values: { ...step.values, [o.name]: v } })} />
      ))}
    </>
  );
}

export function RunModal({ project, onClose, agent }: { project: Project; onClose: () => void; /** Who to pick first, else the Site analyst */ agent?: string }) {
  const { health, reloadProjects, toast } = useApp();
  const navigate = useNavigate();
  const [options, setOptions] = useState<RunOptions>({ visits: 2, actions: 40, headless: false, allowForms: project.allowForms, vision: false });
  const [agents, setAgents] = useState<Agent[]>([]);
  const [chosen, setChosen] = useState<string[]>([LEARNER]);
  const [values, setValues] = useState<Record<string, Record<string, unknown>>>({});
  // Agents already running on this project, which can't start twice
  const [busyAgents, setBusyAgents] = useState<string[]>([]);
  useEffect(() => {
    api.getSettings().then((s) => setOptions((o) => ({ ...o, visits: s.defaultVisits, actions: s.defaultActions, headless: s.defaultHeadless }))).catch(() => {});
    Promise.all([api.listAgents(true), api.listRuns(project.id, 50)]).then(([all, runs]) => {
      const running = runs.filter((r) => r.status === "running").map((r) => r.agentId);
      const usable = all.filter((a) => a.enabled && a.command.length > 0);
      setBusyAgents(running);
      setAgents(usable);
      setValues(Object.fromEntries(usable.map((a) => [a.id, Object.fromEntries(a.options.map((o) => [o.name, o.default]))])));
      setChosen(agent && usable.some((a) => a.id === agent && !running.includes(agent)) ? [agent] : usable.some((a) => a.id === LEARNER && !running.includes(LEARNER)) ? [LEARNER] : usable.filter((a) => a.ready && !running.includes(a.id)).slice(0, 1).map((a) => a.id));
    }).catch(() => {});
  }, []);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const set = (patch: Partial<RunOptions>) => setOptions((o) => ({ ...o, ...patch }));
  const pick = (id: string, on: boolean) => setChosen((c) => (on ? [...c, id] : c.filter((x) => x !== id)));
  const model = health?.checks.find((c) => c.name === "Model");
  const learner = chosen.includes(LEARNER);
  // From the agents' own measurements: about 10 to 25 seconds per action with a local model, less on later visits
  const minutes = Math.max(2, Math.round((options.visits * options.actions * 15) / 60));
  // In the order the Agents page lists them, so the learner's run leads the group
  const order = agents.length ? agents.filter((a) => chosen.includes(a.id)).map((a) => a.id) : chosen;

  const start = async () => {
    setBusy(true);
    setError("");
    const started: Run[] = [];
    const failed: string[] = [];
    for (const id of order) {
      try {
        started.push(await api.startRun(project.id, { ...options, agent: id, values: { askBeforeRisky: options.values?.askBeforeRisky ?? 0, ...(values[id] ?? {}) }, groupId: started[0]?.groupId ?? "" }));
      } catch (e) {
        failed.push(`${agents.find((a) => a.id === id)?.name ?? id}: ${(e as Error).message}`);
      }
    }
    setBusy(false);
    if (!started.length) return setError(failed.join("\n"));
    reloadProjects();
    if (failed.length) toast(`Some of the team couldn't start. ${failed.join(" ")}`, "fail");
    else toast(`Started testing ${project.name}${started.length > 1 ? ` with ${started.length} agents` : ""}`, "info");
    onClose();
    navigate(`/runs/${started[0].id}`);
  };

  return (
    <Modal
      title={`New work order for ${project.name}`}
      onClose={onClose}
      footer={
        <>
          {error && <span className="field-error grow selectable pre-line">{error}</span>}
          <Button kind="ghost" onClick={onClose}>Cancel</Button>
          <Button kind="primary" onClick={start} busy={busy} disabled={!order.length}>
            {order.length > 1 ? `Put ${order.length} on the job` : "Start the work order"}
          </Button>
        </>
      }
    >
      <div className="form">
        {agents.length > 1 && (
          <div className="agent-picks">
            <span className="field-label">Who works on it</span>
            {agents.map((a) => {
              const why = busyAgents.includes(a.id) ? "Already working on this client." : a.ready ? "" : "Can't work yet. See the Team page.";
              const role = roleOf(a);
              const Icon = role.icon;
              return (
                <label key={a.id} className={`agent-pick${chosen.includes(a.id) ? " on" : ""}${why ? " disabled" : ""}`}>
                  <input type="checkbox" checked={chosen.includes(a.id)} disabled={!!why} onChange={(e) => pick(a.id, e.target.checked)} />
                  <Icon size={15} />
                  <span className="grow">
                    <strong>{role.title}</strong>
                    <span className="muted small block">{why || role.does || a.description}</span>
                  </span>
                </label>
              );
            })}
          </div>
        )}
        {learner && (
          <>
            {agents.length > 1 && <h3 className="form-section">Site analyst</h3>}
            <p className="muted">The Site analyst opens <span className="mono">{project.url}</span>, reads each page, tries what it offers, and judges what worked. Each visit starts fresh and uses what the earlier ones learned.</p>
            <StepFields step={options} onChange={set} project={project} />
            <div className="callout callout-info">
              <Info size={16} />
              <span>About {minutes} minutes with a local model. {model?.ok ? "The model is answering." : "The model isn't running; the work order starts it first, which can take up to 3 minutes."}</span>
            </div>
          </>
        )}
        {agents.filter((a) => a.id !== LEARNER && chosen.includes(a.id) && a.options.length > 0).map((a) => (
          <div key={a.id} className="form">
            <h3 className="form-section">{roleOf(a).title}</h3>
            <StepFields agent={a} step={{ ...options, values: values[a.id] }} project={project}
              onChange={(patch) => setValues((all) => ({ ...all, [a.id]: patch.values ?? all[a.id] }))} />
          </div>
        ))}
        {project.environment === "production" && (
          <div className="callout callout-warn"><AlertTriangle size={16} /><span>This is a live site. Paying, ordering and deleting are always refused.</span></div>
        )}
      </div>
    </Modal>
  );
}
