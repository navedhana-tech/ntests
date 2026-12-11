// A project's roles, each with its own test login, tested signed in as itself; and where its bugs go: GitHub or Jira.
import { useState } from "react";
import { useNavigate } from "react-router";
import { api } from "../../api/client";
import type { Project } from "../../api/types";
import { useApp } from "../../components/Shell";
import { Button, useLoad } from "../../components/ui";
import { Lock, Play, Plus, Send, Users, X } from "../../icons";

export function RolesCard({ project, met }: { project: Project; met: [string, number][] }) {
  const { toast } = useApp();
  const navigate = useNavigate();
  const loaded = useLoad(() => api.roles(project.id), [project.id]);
  const [role, setRole] = useState("");
  const [keyword, setKeyword] = useState("");
  const [value, setValue] = useState("");
  const act = async (what: () => Promise<unknown>, said?: string) => {
    try {
      await what();
      loaded.reload();
      if (said) toast(said, "pass");
    } catch (e) {
      toast((e as Error).message, "fail");
    }
  };
  const testAs = (r: string) => act(async () => {
    const run = await api.startRun(project.id, { visits: 1, actions: 40, headless: true, allowForms: project.allowForms, vision: false, agent: "", values: { role: r },
      focus: `You are signed in as ${r}. Open every page this account can reach, and note any page or action that says it is not allowed.` });
    navigate(`/runs/${run.id}`);
  });
  const roles = loaded.data?.roles ?? {};
  const results = loaded.data?.results ?? [];
  // A page some roles reached and others did not: where one may see what it shouldn't, or miss what it should
  const tested = results.filter((r) => r.runId);
  const everyPage = [...new Set(tested.flatMap((r) => r.pages))].sort();
  const differs = everyPage.filter((p) => tested.some((r) => !r.pages.includes(p)));
  return (
    <div className="card">
      <h3><Users size={15} /> Roles</h3>
      <p className="muted small">Give each kind of account its own test login, like admin, editor or viewer. The Site analyst then tests signed in as each one, and the table shows which pages each role reached. A page a viewer reached that only admins should see is a bug.</p>
      {Object.keys(roles).length > 0 && (
        <ul className="list">
          {Object.entries(roles).map(([r, fields]) => {
            const res = results.find((x) => x.role === r);
            return (
              <li key={r} className="row"><Lock size={13} className="muted" /><strong>{r}</strong><span className="muted small">{fields.join(", ")} in the keychain</span>
                <span className="grow" />
                {res?.runId ? <span className="small muted">{res.pages.length} pages · {res.worked} worked · {res.broke} broke · {res.bugs} bugs</span> : <span className="small muted">not tested yet</span>}
                <Button small onClick={() => testAs(r)}><Play size={13} /> Test as {r}</Button>
                <Button small kind="ghost" onClick={() => act(() => api.removeRole(project.id, r), `Removed ${r}`)}><X size={13} /></Button>
              </li>
            );
          })}
        </ul>
      )}
      <div className="form-row">
        <input className="input" placeholder="Role, like admin" value={role} onChange={(e) => setRole(e.target.value)} list="roles-met" />
        <datalist id="roles-met">{met.map(([who]) => <option key={who} value={who} />)}</datalist>
        <input className="input" placeholder="Field word, like email" value={keyword} onChange={(e) => setKeyword(e.target.value)} />
        <input className="input" type="password" placeholder="Value" value={value} onChange={(e) => setValue(e.target.value)} autoComplete="off" />
        <Button disabled={!role.trim() || !keyword.trim() || !value} onClick={() => act(async () => { await api.saveRoleLogin(project.id, role, keyword, value); setKeyword(""); setValue(""); }, "Saved in your system's keychain")}><Plus size={14} /> Save</Button>
      </div>
      {tested.length > 1 && (
        <>
          <div className="label" style={{ marginTop: 12 }}>Pages that differ between roles</div>
          {differs.length ? (
            <table className="table">
              <thead><tr><th>Page</th>{tested.map((r) => <th key={r.role}>{r.role}</th>)}</tr></thead>
              <tbody>{differs.map((p) => <tr key={p}><td className="mono">{p}</td>{tested.map((r) => <td key={r.role}>{r.pages.includes(p) ? "reached" : <span className="muted">no</span>}</td>)}</tr>)}</tbody>
            </table>
          ) : <p className="muted small">Every role reached the same {everyPage.length} pages.</p>}
        </>
      )}
      {met.length > 0 && <p className="muted small">Kinds of account the Site analyst met: {met.map(([who, n]) => `${who} (${n})`).join(", ")}.</p>}
    </div>
  );
}

export function IssueTrackerCard({ project }: { project: Project }) {
  const { toast } = useApp();
  const loaded = useLoad(() => api.issueTracker(project.id), [project.id]);
  const t = loaded.data;
  const [kind, setKind] = useState<"github" | "jira">("github");
  const [repo, setRepo] = useState("");
  const [site, setSite] = useState("");
  const [key, setKey] = useState("");
  const [email, setEmail] = useState("");
  const [token, setToken] = useState("");
  const save = async (k: string) => {
    try {
      await api.saveIssueTracker(project.id, { kind: k, repo, site, projectKey: key, email, token });
      setToken("");
      loaded.reload();
      toast(k ? "Saved: bugs can be sent from their window" : "Removed", "pass");
    } catch (e) {
      toast((e as Error).message, "fail");
    }
  };
  return (
    <div className="card">
      <h3><Send size={15} /> GitHub or Jira</h3>
      <p className="muted small">Where this project's bugs go. A bug is sent only when you press Send on it, after you see what will be created. The token goes to your system's keychain.</p>
      {t?.kind && t.hasToken ? (
        <div className="row">
          <span>Bugs go to <strong>{t.kind === "github" ? `GitHub ${t.repo}` : `Jira ${t.projectKey} at ${t.site}`}</strong> · {Object.keys(t.sent).length} sent</span>
          <span className="grow" /><Button small kind="ghost" onClick={() => save("")}><X size={13} /> Remove</Button>
        </div>
      ) : (
        <div className="form">
          <div className="segmented">{(["github", "jira"] as const).map((k) => <button key={k} className={kind === k ? "active" : ""} onClick={() => setKind(k)}>{k === "github" ? "GitHub" : "Jira"}</button>)}</div>
          <div className="form-row">
            {kind === "github" ? <input className="input" placeholder="Repository, like acme/shop" value={repo} onChange={(e) => setRepo(e.target.value)} /> : <>
              <input className="input" placeholder="Site, like https://acme.atlassian.net" value={site} onChange={(e) => setSite(e.target.value)} />
              <input className="input" placeholder="Project key, like SHOP" value={key} onChange={(e) => setKey(e.target.value.toUpperCase())} />
              <input className="input" placeholder="Account email" value={email} onChange={(e) => setEmail(e.target.value)} />
            </>}
            <input className="input" type="password" placeholder={kind === "github" ? "Token that may create issues" : "API token"} value={token} onChange={(e) => setToken(e.target.value)} autoComplete="off" />
            <Button onClick={() => save(kind)} disabled={!token}><Plus size={14} /> Save</Button>
          </div>
        </div>
      )}
    </div>
  );
}
