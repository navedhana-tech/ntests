import { useEffect, useState } from "react";
import { CheckCircle2, FolderOpen, HardHat, RefreshCw, XCircle } from "lucide-react";
import { api, desktop, inDesktop, onRunUpdate } from "../api/client";
import type { Agent, Run } from "../api/types";
import { PageHeader, useApp } from "../components/Shell";
import { RoleBadge, StaffCard } from "../components/staff";
import { Badge, Button, ErrorBox, Loading, Toggle, timeAgo, useLoad } from "../components/ui";
import { MANAGER, OPEN_ROLES, openRoleFor, roleOf, type StaffState } from "../words";

const EXAMPLE = `{
  "id": "accessibility",
  "name": "Axe checker",
  "role": "Accessibility auditor",
  "desk": "Accessibility",
  "description": "Checks every page for WCAG problems",
  "version": "0.1.0",
  "command": ["node", "check.js", "{url}", "--out", "{workspace}"],
  "options": [
    { "name": "level", "label": "WCAG level", "kind": "text", "default": "AA" }
  ],
  "needs": ["browser"]
}`;

function stateOf(agent: Agent, working: Run | undefined): StaffState {
  if (agent.command.length === 0) return "cant_work";
  if (!agent.enabled) return "off";
  if (working) return "working";
  return agent.ready ? "free" : "cant_work";
}

/** Each client this staff member worked on: how many work orders, and when last. */
function Experience({ runs, clientName }: { runs: Run[]; clientName: (id: string) => string }) {
  const byClient = new Map<string, { count: number; last: string }>();
  for (const r of runs) {
    const seen = byClient.get(r.projectId);
    byClient.set(r.projectId, { count: (seen?.count ?? 0) + 1, last: seen && seen.last > r.startedAt ? seen.last : r.startedAt });
  }
  if (byClient.size === 0) return <p className="small muted">No work orders yet.</p>;
  return (
    <ul className="experience">
      {[...byClient.entries()].sort((a, b) => b[1].last.localeCompare(a[1].last)).map(([id, e]) => (
        <li key={id}>
          <span className="truncate">{clientName(id)}</span>
          <span className="muted small">{e.count} work order{e.count === 1 ? "" : "s"} · last {timeAgo(e.last)}</span>
        </li>
      ))}
    </ul>
  );
}

function Staff({ agent, runs, clientName, busy, onToggle }: { agent: Agent; runs: Run[]; clientName: (id: string) => string; busy: boolean; onToggle: (on: boolean) => void }) {
  const role = roleOf(agent);
  const broken = agent.command.length === 0;
  const working = runs.find((r) => r.status === "running");
  const state = stateOf(agent, working);
  const failing = agent.checks.filter((c) => !c.ok);
  const label = broken ? "Can't be read" : working ? `Working on ${clientName(working.projectId)}` : undefined;
  return (
    <StaffCard role={role} state={state} stateLabel={label} dim={!agent.enabled && !broken}
      tags={<>{!agent.builtin && <span>{agent.name}</span>}{agent.version && <span>v{agent.version}</span>}</>}>
      <p className="selectable staff-says">{role.does || agent.description}</p>
      {failing.length > 0 && (
        <ul className="check-list">
          {failing.map((c) => (
            <li key={c.name}>
              <XCircle size={15} className={c.name === "Model" ? "tone-warn" : "tone-fail"} />
              <div className="grow">
                <strong>{c.name}</strong> <span className="muted mono small selectable">{c.detail || "not set"}</span>
                {c.fix && <div className="small">{c.fix}</div>}
              </div>
            </li>
          ))}
        </ul>
      )}
      <div>
        <h4 className="staff-sub">Experience</h4>
        <Experience runs={runs} clientName={clientName} />
      </div>
      {agent.checks.length > failing.length && (
        <details className="small">
          <summary className="muted">Ready checks ({agent.checks.length - failing.length} passing)</summary>
          <ul className="check-list">
            {agent.checks.filter((c) => c.ok).map((c) => (
              <li key={c.name}><CheckCircle2 size={15} className="tone-pass" /><div className="grow"><strong>{c.name}</strong> <span className="muted mono small selectable">{c.detail}</span></div></li>
            ))}
          </ul>
        </details>
      )}
      <div className="card-title-row">
        {broken ? <span /> : (
          <Toggle checked={agent.enabled} disabled={busy} onChange={onToggle} label={agent.enabled ? "On duty" : "Off duty"}
            hint={agent.builtin ? "Off duty, they can't take work orders." : "Off duty, they aren't offered for work orders."} />
        )}
        {inDesktop && agent.folder && <Button small kind="ghost" onClick={() => desktop.openFolder(agent.folder)}><FolderOpen size={13} /> Show folder</Button>}
      </div>
    </StaffCard>
  );
}

export function Team() {
  const { toast, reloadHealth, projects } = useApp();
  const { data, error, loading, reload } = useLoad(() => api.listAgents(), []);
  const runs = useLoad(() => api.listRuns(undefined, 500), []);
  const [agents, setAgents] = useState<Agent[]>();
  const [busy, setBusy] = useState("");
  const shown = agents ?? data;
  // A specialist, built in or hired under an open role's title, fills it
  const filled = new Set((shown ?? []).map((a) => openRoleFor(a.role || (a.builtin ? "" : a.name))?.title));
  const open = OPEN_ROLES.filter((r) => !filled.has(r.title));
  const clientName = (id: string) => projects.find((p) => p.project.id === id)?.project.name ?? "A removed client";

  // Who is working changes as work orders start and end
  useEffect(() => onRunUpdate((u) => u.type === "Ended" && runs.reload()), [runs.reload]);
  useEffect(() => {
    if (projects.some((p) => p.running)) runs.reload();
  }, [projects, runs.reload]);

  const toggle = async (agent: Agent, on: boolean) => {
    setBusy(agent.id);
    try {
      // The answer skips asking the model, so keep each agent's model check from the last full look
      const updated = await api.setAgentEnabled(agent.id, on);
      setAgents(updated.map((a) => ({ ...a, checks: shown?.find((s) => s.id === a.id)?.checks ?? a.checks })));
      reloadHealth();
      toast(`${roleOf(agent).title} is ${on ? "on duty" : "off duty"}`, "pass");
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
      else toast(`Contractors' folder: ${folder}`, "info");
    } catch (e) {
      toast((e as Error).message, "fail");
    }
  };
  const refresh = () => {
    setAgents(undefined);
    reload();
    runs.reload();
  };

  return (
    <div className="page">
      <PageHeader
        title="Team"
        subtitle="Your testing staff. Each is an AI agent with one job; kinds of testing nobody covers yet are open roles."
        actions={<Button onClick={refresh} busy={loading && !!shown}><RefreshCw size={15} /> Check again</Button>}
      />
      {error ? <ErrorBox message={error} onRetry={refresh} /> : !shown ? <Loading /> : (
        <div className="staff-grid">
          <StaffCard role={MANAGER} state="free" stateLabel="Ready for requirements" tags={<span>Built in</span>}>
            <p className="selectable staff-says">{MANAGER.does}</p>
            <p className="small muted">Give them a client's requirements on that client's Requirements tab.</p>
          </StaffCard>
          {shown.map((a) => (
            <Staff key={a.folder + a.id} agent={a} runs={(runs.data ?? []).filter((r) => r.agentId === a.id)} clientName={clientName}
              busy={busy === a.id} onToggle={(on) => toggle(a, on)} />
          ))}
        </div>
      )}

      {open.length > 0 && <h2 className="section-title">Open roles</h2>}
      <div className="staff-grid">
        {open.map((r) => (
          <div key={r.title} className="card open-role">
            <div className="staff-head">
              <RoleBadge role={{ ...r, does: r.would }} />
              <Badge>Open</Badge>
            </div>
            <p>{r.would}</p>
            {r.coveredBy && <p className="small muted">Meanwhile: {r.coveredBy}</p>}
          </div>
        ))}
      </div>

      <div className="card hire">
        <div className="card-title-row">
          <h3><HardHat size={16} /> Hire a contractor</h3>
          <Button small onClick={openFolder}><FolderOpen size={13} /> Open contractors' folder</Button>
        </div>
        <p>
          Any agent that speaks the ntests protocol can join: put it in its own folder inside the contractors' folder, with an <code>agent.json</code> that
          says what it is and how to start it. Its <code>role</code> is the job title it works under: an open role's title fills that role. It shows here after <strong>Check again</strong>. <code>{"{url}"}</code> is the client's site,
          <code>{"{workspace}"}</code> the folder it may write to, and <code>{"{python}"}</code> the Python set in Settings.
        </p>
        <pre className="evidence selectable">{EXAMPLE}</pre>
      </div>
    </div>
  );
}
