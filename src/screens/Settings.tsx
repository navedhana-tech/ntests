import { useEffect, useState } from "react";
import { CheckCircle2, Cpu, RefreshCw, Terminal, XCircle } from "lucide-react";
import { api } from "../api/client";
import type { Settings as SettingsT } from "../api/types";
import { PageHeader, useApp } from "../components/Shell";
import { Button, ErrorBox, Field, Loading, Toggle, useLoad } from "../components/ui";

export function Settings() {
  const { health, reloadHealth, toast } = useApp();
  const loaded = useLoad(() => api.getSettings(), []);
  const [settings, setSettings] = useState<SettingsT>();
  const [saving, setSaving] = useState(false);
  const [starting, setStarting] = useState(false);
  useEffect(() => setSettings(loaded.data), [loaded.data]);
  const set = (patch: Partial<SettingsT>) => setSettings((s) => s && { ...s, ...patch });

  const save = async () => {
    if (!settings) return;
    setSaving(true);
    try {
      setSettings(await api.saveSettings(settings));
      reloadHealth();
      toast("Settings saved", "pass");
    } catch (e) {
      toast((e as Error).message, "fail");
    } finally {
      setSaving(false);
    }
  };
  const startModel = async () => {
    setStarting(true);
    try {
      await api.startModel(false);
      toast("Starting the local model. It can take up to 3 minutes to load.", "info");
      setTimeout(reloadHealth, 20000);
    } catch (e) {
      toast((e as Error).message, "fail");
    } finally {
      setStarting(false);
    }
  };

  return (
    <div className="page">
      <PageHeader title="Settings" subtitle="Where the agents live, which model they use, and run defaults." />
      <div className="stack narrow">
        <div className="card">
          <div className="card-title-row">
            <h3>Readiness</h3>
            <Button small kind="ghost" onClick={reloadHealth}><RefreshCw size={13} /> Check again</Button>
          </div>
          {!health ? <p className="muted">The backend isn't answering.</p> : (
            <ul className="check-list">
              {health.checks.map((c) => (
                <li key={c.name}>
                  {c.ok ? <CheckCircle2 size={15} className="tone-pass" /> : <XCircle size={15} className={c.name === "Model" ? "tone-warn" : "tone-fail"} />}
                  <div className="grow">
                    <strong>{c.name}</strong> <span className="muted selectable">{c.detail}</span>
                    {c.fix && <div className="small">{c.fix}</div>}
                  </div>
                  {c.name === "Model" && !c.ok && <Button small onClick={startModel} busy={starting}><Cpu size={13} /> Start local model</Button>}
                </li>
              ))}
            </ul>
          )}
        </div>
        {loaded.error ? <ErrorBox message={loaded.error} onRetry={loaded.reload} /> : !settings ? <Loading /> : (
          <div className="card">
            <h3>Agents</h3>
            <div className="form">
              <Field label="Agents folder" hint="The folder that holds run_learning_agent.py. The app only runs it and reads what it stores; it never changes it.">
                <input className="input mono" value={settings.agentDir} onChange={(e) => set({ agentDir: e.target.value })} placeholder="E:\\agents\\browser_use" spellCheck={false} />
              </Field>
              <Field label="Python" hint={`Leave empty to use the virtual environment next to the agents folder. Now using: ${health?.python ?? "?"}`}>
                <input className="input mono" value={settings.python} onChange={(e) => set({ python: e.target.value })} placeholder="Found next to the agents folder" spellCheck={false} />
              </Field>
              <Field label="Model address" hint="An OpenAI-style endpoint. A local llama-server is started by runs when it's down.">
                <input className="input mono" value={settings.llmUrl} onChange={(e) => set({ llmUrl: e.target.value })} spellCheck={false} />
              </Field>
              <h3>Run defaults</h3>
              <div className="form-row">
                <Field label="Visits"><input className="input" type="number" min={1} max={10} value={settings.defaultVisits} onChange={(e) => set({ defaultVisits: Number(e.target.value) })} /></Field>
                <Field label="Actions per visit"><input className="input" type="number" min={1} max={500} value={settings.defaultActions} onChange={(e) => set({ defaultActions: Number(e.target.value) })} /></Field>
              </div>
              <Toggle checked={!settings.defaultHeadless} onChange={(v) => set({ defaultHeadless: !v })} label="Show the browser by default" />
            </div>
            <div className="card-foot"><span className="grow" /><Button kind="primary" onClick={save} busy={saving}>Save settings</Button></div>
          </div>
        )}
        <div className="card">
          <h3><Terminal size={15} /> Command line</h3>
          <p className="muted small">The <span className="mono">ntests</span> command uses the same projects and data, for scripts and CI. A run that ends with flows that did not work exits with code 2.</p>
          <pre className="raw selectable">{`ntests doctor
ntests project add --name Shop --url https://staging.example.com/ --env staging
ntests run Shop --visits 2 --headless
ntests findings Shop
ntests report Shop -o report.md`}</pre>
          {health && <p className="muted small">Data folder: <span className="mono selectable">{health.dataDir}</span></p>}
        </div>
      </div>
    </div>
  );
}
