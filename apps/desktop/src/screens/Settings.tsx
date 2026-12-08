import { useEffect, useState } from "react";
import { CheckCircle2, Copy, Cpu, Download, FileDown, FolderOpen, HardDrive, Info, RefreshCw, Terminal, Trash2, Upload, Users, XCircle } from "lucide-react";
import { api, desktop, inDesktop } from "../api/client";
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
      <PageHeader title="Settings" subtitle="Where your team works from, which model they think with, and work order defaults." />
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
            <h3>The team</h3>
            <div className="form">
              <Field label="Agents folder" hint="The repository's agents folder, which holds qa_agents. Leave empty to use the one next to this app's source. The app runs the agents' qa command and reads the knowledge they export.">
                <input className="input mono" value={settings.agentDir} onChange={(e) => set({ agentDir: e.target.value })} placeholder="Found by itself: ntests\agents" spellCheck={false} />
              </Field>
              <Field label="Python" hint={`Leave empty to use the virtual environment next to the agents folder. Now using: ${health?.python ?? "?"}`}>
                <input className="input mono" value={settings.python} onChange={(e) => set({ python: e.target.value })} placeholder="Found next to the agents folder" spellCheck={false} />
              </Field>
              <Field label="Model address" hint="An OpenAI-style endpoint. A local llama-server is started by a work order when it's down.">
                <input className="input mono" value={settings.llmUrl} onChange={(e) => set({ llmUrl: e.target.value })} spellCheck={false} />
              </Field>
              <Field label="Project manager's model (optional)" hint="A stronger model for reading requirements into a test plan. Empty uses the model above.">
                <input className="input mono" value={settings.managerLlmUrl ?? ""} placeholder={settings.llmUrl} onChange={(e) => set({ managerLlmUrl: e.target.value })} spellCheck={false} />
              </Field>
              <h3>Work order defaults</h3>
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
          <p className="muted small">The <span className="mono">ntests</span> command uses the same clients and data, for scripts and CI (it says project and run). A work order that ends with flows that did not work exits with code 2.</p>
          <pre className="raw selectable">{`ntests doctor
ntests project add --name Shop --url https://staging.example.com/ --env staging
ntests run Shop --visits 2 --headless   # exit 2: flows did not work, 3: a flow broke
ntests run Shop --json                 # one JSON object per line, for CI tools
ntests findings Shop
ntests report Shop -o report.md`}</pre>
        </div>
        <TeamCard />
        <DataCard />
        <AboutCard />
      </div>
    </div>
  );
}

function formatBytes(n: number): string {
  if (n < 1024) return `${n} B`;
  if (n < 1024 ** 2) return `${(n / 1024).toFixed(0)} KB`;
  if (n < 1024 ** 3) return `${(n / 1024 ** 2).toFixed(1)} MB`;
  return `${(n / 1024 ** 3).toFixed(2)} GB`;
}

/** Projects as a file for a teammate: settings only, as logins stay in each person's keychain. */
function TeamCard() {
  const { reloadProjects, toast } = useApp();
  const exportAll = async () => {
    try {
      const where = await desktop.saveText("ntests-projects.json", await api.exportProjects());
      if (where) toast(`Clients saved to ${where}`, "pass");
    } catch (e) {
      toast((e as Error).message, "fail");
    }
  };
  const importFile = async () => {
    try {
      const text = await desktop.openJson();
      if (text === null) return;
      const added = await api.importProjects(text);
      reloadProjects();
      toast(added ? `Added ${added} client${added === 1 ? "" : "s"}` : "Those clients are already here", added ? "pass" : "info");
    } catch (e) {
      toast((e as Error).message, "fail");
    }
  };
  return (
    <div className="card">
      <h3><Users size={15} /> Share clients</h3>
      <p className="muted small">Save your clients to a file a teammate can import: addresses, environments, forms and fixed values. Test logins are not included; the file only says which fields need one.</p>
      <div className="card-foot">
        <Button onClick={exportAll}><Upload size={14} /> Export clients</Button>
        <Button onClick={importFile}><Download size={14} /> Import clients</Button>
      </div>
    </div>
  );
}

function DataCard() {
  const { toast } = useApp();
  const disk = useLoad(() => api.diskUse(), []);
  const [days, setDays] = useState(30);
  const [busy, setBusy] = useState(false);
  const clean = async () => {
    setBusy(true);
    try {
      const n = await api.deleteOldLogs(days);
      toast(n ? `Deleted ${n} old work order logs` : "No work order logs that old", "pass");
      disk.reload();
    } catch (e) {
      toast((e as Error).message, "fail");
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="card">
      <div className="card-title-row">
        <h3><HardDrive size={15} /> Data</h3>
        {inDesktop && disk.data && <Button small kind="ghost" onClick={() => desktop.openFolder(disk.data!.dataDir)}><FolderOpen size={13} /> Open folder</Button>}
      </div>
      {disk.error ? <ErrorBox message={disk.error} onRetry={disk.reload} /> : !disk.data ? <Loading /> : (
        <>
          <p className="muted small">Everything ntests keeps is in <span className="mono selectable">{disk.data.dataDir}</span>: {formatBytes(disk.data.totalBytes)} in all.</p>
          <ul className="list small">
            <li>Work order logs: {disk.data.runLogs} files, {formatBytes(disk.data.runLogsBytes)}</li>
            {disk.data.sites.map(([name, bytes]) => <li key={name}>What the team learned about {name}: {formatBytes(bytes)}</li>)}
          </ul>
          <div className="card-foot">
            <span className="small">Delete work order logs older than</span>
            <input className="input input-small" style={{ width: 70 }} type="number" min={1} value={days} onChange={(e) => setDays(Math.max(1, Number(e.target.value)))} aria-label="Days" />
            <span className="small">days</span>
            <Button small onClick={clean} busy={busy}><Trash2 size={13} /> Delete</Button>
            <span className="muted small">The work orders stay in the history, without their lines.</span>
          </div>
        </>
      )}
    </div>
  );
}

function AboutCard() {
  const { toast } = useApp();
  const about = useLoad(() => api.about(), []);
  const copyDiagnostics = async () => {
    try {
      await navigator.clipboard.writeText(await api.diagnostics());
      toast("Diagnostics copied. Paste them into a bug report.", "pass");
    } catch (e) {
      toast((e as Error).message, "fail");
    }
  };
  const saveDiagnostics = async () => {
    try {
      const where = await desktop.saveText("ntests-diagnostics.txt", await api.diagnostics());
      if (where) toast(`Diagnostics saved to ${where}`, "pass");
    } catch (e) {
      toast((e as Error).message, "fail");
    }
  };
  return (
    <div className="card">
      <h3><Info size={15} /> About</h3>
      {about.data && <p className="small">ntests {about.data.version} · {about.data.os}</p>}
      <p className="muted small">Diagnostics hold versions, settings, readiness and the last lines of recent work orders, to attach to a bug report. They never include login values, which the app never holds outside your keychain.</p>
      <div className="card-foot">
        <Button onClick={copyDiagnostics}><Copy size={14} /> Copy diagnostics</Button>
        <Button onClick={saveDiagnostics}><FileDown size={14} /> Save diagnostics</Button>
      </div>
    </div>
  );
}
