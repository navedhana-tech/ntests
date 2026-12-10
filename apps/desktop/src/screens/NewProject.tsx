import { useState } from "react";
import { AlertTriangle } from "lucide-react";
import { api } from "../api/client";
import type { Environment, Project, ProjectInput } from "../api/types";
import { Button, Field, Modal, Toggle } from "../components/ui";
import { PLATFORMS } from "../words";

const ENVIRONMENTS: { id: Environment; label: string; hint: string }[] = [
  { id: "local", label: "Local", hint: "Running on your machine, like http://localhost:3000" },
  { id: "staging", label: "Staging / test", hint: "A copy of the site meant for testing" },
  { id: "production", label: "Production", hint: "The live site real users use" },
];

export function urlProblem(url: string): string {
  if (!url.trim()) return "Enter the site's address.";
  try {
    const parsed = new URL(url.trim());
    if (!["http:", "https:"].includes(parsed.protocol)) return "Use an http or https address.";
  } catch {
    return "Use a full address, like https://staging.example.com/";
  }
  return "";
}

export function ProjectForm({ value, onChange }: { value: ProjectInput; onChange: (v: ProjectInput) => void }) {
  const set = (patch: Partial<ProjectInput>) => onChange({ ...value, ...patch });
  const production = value.environment === "production";
  return (
    <div className="form">
      <Field label="Name" hint="What your team calls this site">
        <input className="input" value={value.name} onChange={(e) => set({ name: e.target.value })} placeholder="Shop staging" autoFocus />
      </Field>
      <Field label="Address" hint="Where the team starts. They stay on this host." error={value.url && urlProblem(value.url) ? urlProblem(value.url) : undefined}>
        <input
          className="input mono"
          value={value.url}
          onChange={(e) => set({ url: e.target.value })}
          // A bare host like shop.example.com is what people type; it means https
          onBlur={() => /^[\w-]+(\.[\w-]+)+(:\d+)?(\/.*)?$/.test(value.url.trim()) && set({ url: `https://${value.url.trim()}` })}
          placeholder="https://staging.example.com/"
          spellCheck={false}
        />
      </Field>
      <div className="field">
        <span className="field-label">Environment</span>
        <div className="choice-row">
          {ENVIRONMENTS.map((env) => (
            <button
              type="button"
              key={env.id}
              className={`choice${value.environment === env.id ? " selected" : ""}`}
              onClick={() => set({ environment: env.id, allowForms: env.id === "production" ? false : value.allowForms })}
              aria-pressed={value.environment === env.id}
            >
              <strong>{env.label}</strong>
              <span>{env.hint}</span>
            </button>
          ))}
        </div>
      </div>
      {production && (
        <div className="callout callout-warn">
          <AlertTriangle size={16} />
          <span>On a live site the team only reads and clicks. Forms stay off unless you turn them on below, and actions like paying or deleting are always refused.</span>
        </div>
      )}
      <Toggle
        checked={value.allowForms}
        onChange={(allowForms) => set({ allowForms })}
        label="Allow submitting forms"
        hint={production ? "Sends real data to your live site. Turn on only if you are sure." : "Lets the team sign up, sign in and send forms with test data. Only for a site you may test."}
      />
      <Field label="Notes" hint="Anything your team should know, like which test account to use">
        <textarea className="input" rows={2} value={value.notes} onChange={(e) => set({ notes: e.target.value })} />
      </Field>
    </div>
  );
}

export function NewProjectModal({ onClose, onCreated }: { onClose: () => void; onCreated: (p: Project) => void }) {
  const [input, setInput] = useState<ProjectInput>({ name: "", url: "", environment: "staging", allowForms: false, fieldValues: {}, notes: "" });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const ready = input.name.trim() && !urlProblem(input.url);
  const create = async () => {
    setBusy(true);
    setError("");
    try {
      onCreated(await api.createProject({ ...input, url: input.url.trim() }));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  return (
    <Modal
      title="New project"
      onClose={onClose}
      footer={
        <>
          {error && <span className="field-error grow">{error}</span>}
          <Button kind="ghost" onClick={onClose}>Cancel</Button>
          <Button kind="primary" onClick={create} disabled={!ready} busy={busy}>Create project</Button>
        </>
      }
    >
      <div className="form">
      <div className="field">
        <span className="field-label">What to test</span>
        <div className="choice-row choice-row-4">
          {PLATFORMS.map((pl) => (
            <button type="button" key={pl.id} className={`choice${pl.ready ? " selected" : ""}`} disabled={!pl.ready} aria-pressed={pl.ready} title={pl.hint}>
              <strong>{pl.label}</strong>
              <span>{pl.ready ? "Websites and web apps" : "Coming later"}</span>
            </button>
          ))}
        </div>
      </div>
      <ProjectForm value={input} onChange={setInput} />
      </div>
    </Modal>
  );
}
