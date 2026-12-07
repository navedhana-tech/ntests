import { useEffect, useState } from "react";
import { Bot, CheckCircle2, FolderOpen, Plus, RefreshCw, XCircle } from "lucide-react";
import { api, desktop, inDesktop } from "../api/client";
import type { Agent } from "../api/types";
import { PageHeader, useApp } from "../components/Shell";
import { Badge, Button, ErrorBox, Loading, Toggle, useLoad } from "../components/ui";

const EXAMPLE = `{
  "id": "accessibility",
  "name": "Accessibility checker",
  "description": "Checks every page for WCAG problems",
  "version": "0.1.0",
  "command": ["node", "check.js", "{url}", "--out", "{workspace}"],
  "options": [
    { "name": "level", "label": "WCAG level", "kind": "text", "default": "AA" }
  ],
  "needs": ["browser"]
}`;

let names: Promise<Record<string, string>> | null = null;

/** An agent's name from its id, for runs and findings. Asked once per app start; an unknown id shows as itself. */
export function useAgentName(): (id: string) => string {
  const [known, setKnown] = useState<Record<string, string>>({});
  useEffect(() => {
    names ??= api.listAgents(true).then((all) => Object.fromEntries(all.map((a) => [a.id, a.name]))).catch(() => ((names = null), {}));
    names.then(setKnown);
  }, []);
  return (id: string) => known[id] ?? ({ learning: "Site learner", functional: "Functional tester", playwright: "Playwright tests" }[id] ?? id);
}

function AgentCard({ agent, onToggle, busy }: { agent: Agent; onToggle: (on: boolean) => void; busy: boolean }) {
  const broken = agent.command.length === 0;
  const tone = broken ? "fail" : !agent.enabled ? "muted" : agent.ready ? "pass" : "fail";
  const state = broken ? "Can't be read" : !agent.enabled ? "Off" : agent.ready ? "Ready" : "Setup needed";
  return (
    <div className={`card agent-card${agent.enabled || broken ? "" : " agent-off"}`}>
      <div className="card-title-row">
        <h3><Bot size={16} /> {agent.name}</h3>
        <span className="badges">
          {agent.builtin && <Badge>Built in</Badge>}
          {agent.version && <Badge>v{agent.version}</Badge>}
          <Badge tone={tone}>{state}</Badge>
        </span>
      </div>
      {agent.description && <p className="selectable">{agent.description}</p>}
      {(agent.needs.length > 0 || agent.options.length > 0) && (
        <p className="small muted">
          {agent.needs.length > 0 && <>Needs {agent.needs.join(", ")}. </>}
          {agent.options.length > 0 && <>Run options: {agent.options.map((o) => o.label).join(", ")}.</>}
        </p>
      )}
      <ul className="check-list">
        {agent.checks.map((c) => (
          <li key={c.name}>
            {c.ok ? <CheckCircle2 size={15} className="tone-pass" /> : <XCircle size={15} className={c.name === "Model" ? "tone-warn" : "tone-fail"} />}
            <div className="grow">
              <strong>{c.name}</strong> <span className="muted mono small selectable">{c.detail || "not set"}</span>
              {c.fix && <div className="small">{c.fix}</div>}
            </div>
          </li>
        ))}
      </ul>
      <div className="card-title-row">
        {broken ? <span /> : (
          <Toggle checked={agent.enabled} disabled={busy} onChange={onToggle} label={agent.enabled ? "On" : "Off"}
            hint={agent.builtin ? "Runs use this agent. Turned off, runs can't start." : "Turned off, it isn't offered for runs."} />
        )}
        {inDesktop && agent.folder && <Button small kind="ghost" onClick={() => desktop.openFolder(agent.folder)}><FolderOpen size={13} /> Show folder</Button>}
      </div>
    </div>
  );
}

export function Agents() {
  const { toast, reloadHealth } = useApp();
  const { data, error, loading, reload } = useLoad(() => api.listAgents(), []);
  const [agents, setAgents] = useState<Agent[]>();
  const [busy, setBusy] = useState("");
  const shown = agents ?? data;

  const toggle = async (agent: Agent, on: boolean) => {
    setBusy(agent.id);
    try {
      // The answer skips asking the model, so keep each agent's model check from the last full look
      const updated = await api.setAgentEnabled(agent.id, on);
      setAgents(updated.map((a) => ({ ...a, checks: shown?.find((s) => s.id === a.id)?.checks ?? a.checks })));
      reloadHealth();
      toast(`${agent.name} is ${on ? "on" : "off"}`, "pass");
    } catch (e) {
      toast((e as Error).message, "fail");
    } finally {
      setBusy("");
    }
  };
  const openFolder = async () => {
    try {
      const folder = await api.agentsFolder();
      if (inDesktop) await desktop.openFolder(folder);
      else toast(`Agents folder: ${folder}`, "info");
    } catch (e) {
      toast((e as Error).message, "fail");
    }
  };
  const refresh = () => {
    setAgents(undefined);
    reload();
  };

  return (
    <div className="page">
      <PageHeader
        title="Agents"
        subtitle="The AI agents that test your sites. Each one does one kind of testing; add more by dropping a folder in."
        actions={<Button onClick={refresh} busy={loading && !!shown}><RefreshCw size={15} /> Check again</Button>}
      />
      <div className="stack narrow">
        {error ? <ErrorBox message={error} onRetry={refresh} /> : !shown ? <Loading /> : shown.map((a) => (
          <AgentCard key={a.folder + a.id} agent={a} busy={busy === a.id} onToggle={(on) => toggle(a, on)} />
        ))}
        <div className="card">
          <div className="card-title-row">
            <h3><Plus size={16} /> Add an agent</h3>
            <Button small onClick={openFolder}><FolderOpen size={13} /> Open agents folder</Button>
          </div>
          <p>
            Put the agent in its own folder inside the agents folder, with an <code>agent.json</code> that says what it is and how to start it.
            It shows here after <strong>Check again</strong>. <code>{"{url}"}</code> is the site under test, <code>{"{workspace}"}</code> the folder it may write to,
            and <code>{"{python}"}</code> the Python set in Settings.
          </p>
          <pre className="evidence selectable">{EXAMPLE}</pre>
        </div>
      </div>
    </div>
  );
}
