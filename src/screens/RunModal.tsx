import { useEffect, useState } from "react";
import { useNavigate } from "react-router";
import { AlertTriangle, Info } from "lucide-react";
import { api } from "../api/client";
import type { Project, RunOptions } from "../api/types";
import { useApp } from "../components/Shell";
import { Button, Field, Modal, Toggle } from "../components/ui";

export function RunModal({ project, onClose }: { project: Project; onClose: () => void }) {
  const { health, reloadProjects, toast } = useApp();
  const navigate = useNavigate();
  const [options, setOptions] = useState<RunOptions>({ visits: 2, actions: 40, headless: false, allowForms: project.allowForms, vision: false });
  useEffect(() => {
    api.getSettings().then((s) => setOptions((o) => ({ ...o, visits: s.defaultVisits, actions: s.defaultActions, headless: s.defaultHeadless }))).catch(() => {});
  }, []);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const set = (patch: Partial<RunOptions>) => setOptions((o) => ({ ...o, ...patch }));
  const model = health?.checks.find((c) => c.name === "Model");
  // From the agents' own measurements: about 10 to 25 seconds per action with a local model, less on later visits
  const minutes = Math.max(2, Math.round((options.visits * options.actions * 15) / 60));

  const start = async () => {
    setBusy(true);
    setError("");
    try {
      const run = await api.startRun(project.id, options);
      reloadProjects();
      toast(`Started testing ${project.name}`, "info");
      onClose();
      navigate(`/runs/${run.id}`);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal
      title={`Test ${project.name}`}
      onClose={onClose}
      footer={
        <>
          {error && <span className="field-error grow selectable">{error}</span>}
          <Button kind="ghost" onClick={onClose}>Cancel</Button>
          <Button kind="primary" onClick={start} busy={busy}>Start run</Button>
        </>
      }
    >
      <div className="form">
        <p className="muted">The agents open <span className="mono">{project.url}</span>, read each page, try what it offers, and judge what worked. Each visit starts fresh and uses what the earlier ones learned.</p>
        <div className="form-row">
          <Field label="Visits" hint="2 or 3 shows what the agents learn over time">
            <input className="input" type="number" min={1} max={10} value={options.visits} onChange={(e) => set({ visits: Number(e.target.value) })} />
          </Field>
          <Field label="Actions per visit" hint="Clicks, fills and page openings">
            <input className="input" type="number" min={1} max={500} value={options.actions} onChange={(e) => set({ actions: Number(e.target.value) })} />
          </Field>
        </div>
        <Toggle checked={!options.headless} onChange={(v) => set({ headless: !v })} label="Show the browser" hint="Watch the agents work. Hide it to run in the background." />
        <Toggle
          checked={options.allowForms}
          onChange={(v) => set({ allowForms: v })}
          disabled={!project.allowForms}
          label="Submit forms"
          hint={project.allowForms ? "Sign-ups, sign-ins and other forms are sent with test data." : "Turned off in this project's settings. The agents fill forms but don't send them."}
        />
        <Toggle checked={options.vision} onChange={(v) => set({ vision: v })} label="Let the model see screenshots" hint="For pages drawn in pictures or canvas. Needs a model that reads images." />
        <div className="callout callout-info">
          <Info size={16} />
          <span>About {minutes} minutes with a local model. {model?.ok ? "The model is answering." : "The model isn't running; the run starts it first, which can take up to 3 minutes."}</span>
        </div>
        {project.environment === "production" && (
          <div className="callout callout-warn"><AlertTriangle size={16} /><span>This is a live site. Paying, ordering and deleting are always refused.</span></div>
        )}
      </div>
    </Modal>
  );
}
