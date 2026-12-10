import { useEffect, useState } from "react";
import { useNavigate } from "react-router";
import { KeyRound, Lock, Mail, Plus, Trash2, Users, X } from "../icons";
import { api } from "../api/client";
import type { Project, ProjectInput, TestData } from "../api/types";
import { useApp } from "../components/Shell";
import { Button, Field, Modal, Toggle } from "../components/ui";
import { ProjectForm, urlProblem } from "./NewProject";

function Logins({ project, onChanged }: { project: Project; onChanged: () => void }) {
  const { toast } = useApp();
  const [keyword, setKeyword] = useState("");
  const [value, setValue] = useState("");
  const [busy, setBusy] = useState(false);
  const add = async () => {
    setBusy(true);
    try {
      await api.saveLogin(project.id, keyword, value);
      setKeyword("");
      setValue("");
      onChanged();
      toast("Saved in your system's keychain", "pass");
    } catch (e) {
      toast((e as Error).message, "fail");
    } finally {
      setBusy(false);
    }
  };
  const remove = async (k: string) => {
    try {
      await api.removeLogin(project.id, k);
      onChanged();
    } catch (e) {
      toast((e as Error).message, "fail");
    }
  };
  return (
    <div className="card">
      <h3><KeyRound size={15} /> Test login</h3>
      <p className="muted small">For sites behind a sign-in. Give the word in the field's label, like <em>email</em> or <em>password</em>, and the test account's value. Values go to your system's keychain, never to a file or log, and reach the team only while they work.</p>
      {project.logins.length > 0 && (
        <ul className="list">
          {project.logins.map((k) => (
            <li key={k} className="row"><Lock size={13} className="muted" /> Fields matching <strong>{k}</strong> <span className="muted">value kept in the keychain</span><span className="grow" /><Button small kind="ghost" onClick={() => remove(k)}><X size={13} /> Remove</Button></li>
          ))}
        </ul>
      )}
      <div className="form-row">
        <input className="input" placeholder="Field word, like email" value={keyword} onChange={(e) => setKeyword(e.target.value)} />
        <input className="input" type="password" placeholder="Value" value={value} onChange={(e) => setValue(e.target.value)} autoComplete="off" />
        <Button onClick={add} disabled={!keyword.trim() || !value} busy={busy}><Plus size={14} /> Save</Button>
      </div>
    </div>
  );
}

function TestInbox({ project }: { project: Project }) {
  const { toast } = useApp();
  const [data, setData] = useState<TestData | null>(null);
  const [host, setHost] = useState("");
  const [user, setUser] = useState("");
  const [password, setPassword] = useState("");
  const [secret, setSecret] = useState("");
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    api.getTestData(project.id).then((d) => { setData(d); setHost(d.imapHost); setUser(d.imapUser); }).catch(() => setData(null));
  }, [project.id]);
  const save = async (change: Parameters<typeof api.saveTestData>[1], said: string) => {
    setBusy(true);
    try {
      setData(await api.saveTestData(project.id, change));
      setPassword("");
      setSecret("");
      toast(said, "pass");
    } catch (e) {
      toast((e as Error).message, "fail");
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="card">
      <h3><Mail size={15} /> Test inbox and authenticator</h3>
      <p className="muted small">For sign-ups that mail a code or a link, and sign-ins with an authenticator app. Give a test mailbox you own (IMAP, read only: nothing is deleted) and the authenticator's secret, the text behind its QR code. The password and the secret go to your system's keychain. A CAPTCHA is never solved: ask the client for a test key or a switch that turns it off in the test environment.</p>
      <div className="form-row">
        <input className="input" placeholder="IMAP server, like imap.example.com" value={host} onChange={(e) => setHost(e.target.value)} />
        <input className="input" placeholder="Mailbox user" value={user} onChange={(e) => setUser(e.target.value)} autoComplete="off" />
        <input className="input" type="password" placeholder={data?.hasImapPassword ? "Password kept in the keychain" : "Mailbox password"} value={password} onChange={(e) => setPassword(e.target.value)} autoComplete="off" />
        <Button onClick={() => save({ imapHost: host.trim(), imapUser: user.trim(), ...(password ? { imapPassword: password } : {}) }, "Test inbox saved")} disabled={!host.trim() || !user.trim() || (!password && !data?.hasImapPassword)} busy={busy}>Save inbox</Button>
        {data?.hasImapPassword && <Button small kind="ghost" onClick={() => save({ imapPassword: "" }, "Inbox password removed")}><X size={13} /> Remove</Button>}
      </div>
      <div className="form-row">
        <input className="input mono" type="password" placeholder={data?.hasTotpSecret ? "Secret kept in the keychain" : "Authenticator secret, like JBSWY3DPEHPK3PXP"} value={secret} onChange={(e) => setSecret(e.target.value)} autoComplete="off" />
        <Button onClick={() => save({ totpSecret: secret }, "Authenticator secret saved")} disabled={!secret.trim()} busy={busy}>Save secret</Button>
        {data?.hasTotpSecret && <Button small kind="ghost" onClick={() => save({ totpSecret: "" }, "Authenticator secret removed")}><X size={13} /> Remove</Button>}
      </div>
    </div>
  );
}

function FieldValues({ value, onChange }: { value: Record<string, string>; onChange: (v: Record<string, string>) => void }) {
  const [keyword, setKeyword] = useState("");
  const [text, setText] = useState("");
  return (
    <div className="card">
      <h3>Fixed values</h3>
      <p className="muted small">Values the site needs in a certain shape, like a UK postcode or an existing customer number. Not for secrets: use Test login for those.</p>
      {Object.entries(value).length > 0 && (
        <ul className="list">
          {Object.entries(value).map(([k, v]) => (
            <li key={k} className="row">Fields matching <strong>{k}</strong> get <span className="mono">{v}</span><span className="grow" />
              <Button small kind="ghost" onClick={() => { const next = { ...value }; delete next[k]; onChange(next); }}><X size={13} /> Remove</Button>
            </li>
          ))}
        </ul>
      )}
      <div className="form-row">
        <input className="input" placeholder="Field word, like postcode" value={keyword} onChange={(e) => setKeyword(e.target.value)} />
        <input className="input" placeholder="Value" value={text} onChange={(e) => setText(e.target.value)} />
        <Button onClick={() => { onChange({ ...value, [keyword.trim().toLowerCase()]: text }); setKeyword(""); setText(""); }} disabled={!keyword.trim() || !text}><Plus size={14} /> Add</Button>
      </div>
    </div>
  );
}

/** A project's test login, test inbox and fixed values, and the accounts the Site analyst met, as one tab. */
export function TestDataTab({ project, testAccounts, onSaved }: { project: Project; testAccounts: [string, number][]; onSaved: () => void }) {
  const { toast } = useApp();
  const saveValues = async (fieldValues: Record<string, string>) => {
    try {
      await api.updateProject(project.id, { name: project.name, url: project.url, environment: project.environment, allowForms: project.allowForms, fieldValues, notes: project.notes });
      onSaved();
      toast("Saved", "pass");
    } catch (e) {
      toast((e as Error).message, "fail");
    }
  };
  return (
    <div className="stack narrow">
      <Logins project={project} onChanged={onSaved} />
      <div className="card">
        <h3><Users size={15} /> Roles</h3>
        <p className="muted small">The kinds of account the Site analyst met on the site, and how often. Testing what each role, like admin, editor or viewer, may see and do needs one login per role: the team signs in with the one test login above for now.</p>
        {testAccounts.length ? (
          <ul className="list">{testAccounts.map(([who, n]) => <li key={who} className="row"><strong>{who}</strong><span className="grow" /><span className="muted small">seen {n} {n === 1 ? "time" : "times"}</span></li>)}</ul>
        ) : <p className="muted small">None met yet.</p>}
      </div>
      <TestInbox project={project} />
      <FieldValues value={project.fieldValues} onChange={saveValues} />
    </div>
  );
}

export function ProjectSettings({ project, onSaved }: { project: Project; onSaved: () => void }) {
  const { reloadProjects, toast } = useApp();
  const navigate = useNavigate();
  const [input, setInput] = useState<ProjectInput>({ name: project.name, url: project.url, environment: project.environment, allowForms: project.allowForms, fieldValues: project.fieldValues, notes: project.notes });
  const [busy, setBusy] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [forgetSite, setForgetSite] = useState(false);
  const save = async (next = input) => {
    setBusy(true);
    try {
      await api.updateProject(project.id, next);
      onSaved();
      reloadProjects();
      toast("Saved", "pass");
    } catch (e) {
      toast((e as Error).message, "fail");
    } finally {
      setBusy(false);
    }
  };
  const remove = async () => {
    try {
      await api.deleteProject(project.id, forgetSite);
      reloadProjects();
      navigate("/clients");
    } catch (e) {
      toast((e as Error).message, "fail");
    }
  };
  return (
    <div className="stack narrow">
      <div className="card">
        <ProjectForm value={input} onChange={setInput} />
        <div className="card-foot"><span className="grow" /><Button kind="primary" onClick={() => save()} busy={busy} disabled={!input.name.trim() || !!urlProblem(input.url)}>Save changes</Button></div>
      </div>
      <div className="card">
        <h3><KeyRound size={15} /> Logins and test data</h3>
        <p className="muted small">The test login, the test inbox and fixed values have their own tab now.</p>
        <div className="card-foot"><span className="grow" /><Button onClick={() => navigate(`/p/${project.id}?tab=data`)}>Open Logins and data</Button></div>
      </div>
      <div className="card card-danger">
        <h3>Remove this project</h3>
        <p className="muted small">Removes the project, its test runs, bug decisions and saved logins.</p>
        <div className="card-foot"><span className="grow" /><Button kind="danger" onClick={() => setDeleting(true)}><Trash2 size={14} /> Remove project</Button></div>
      </div>
      {deleting && (
        <Modal title={`Delete ${project.name}?`} onClose={() => setDeleting(false)} footer={<><Button kind="ghost" onClick={() => setDeleting(false)}>Cancel</Button><Button kind="danger" onClick={remove}>Delete</Button></>}>
          <div className="form">
            <p>This can't be undone.</p>
            <Toggle checked={forgetSite} onChange={setForgetSite} label="Also forget what the team learned about this site" hint="Keep it if another project uses the same site, or you may add it again." />
          </div>
        </Modal>
      )}
      <Field label="Project id" hint="For the command line: ntests run <name or id>"><input className="input mono" readOnly value={project.id} /></Field>
    </div>
  );
}
