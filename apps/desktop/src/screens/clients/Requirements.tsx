import { useEffect, useState } from "react";
import { Link, useNavigate } from "react-router";
import { Briefcase, CheckCircle2, FileText, Plus, Radio, Send, ShieldAlert, ShieldCheck, Trash2, Undo2, Upload } from "../../icons";
import { readRequirements } from "./readFile";
import { api } from "../../api/client";
import type { Agent, Project, Question, Requirement, RequirementKind, TestPlan } from "../../api/types";
import { useApp } from "../../components/Shell";
import { RoleBadge } from "../../components/staff";
import { Badge, Button, ErrorBox, Loading, timeAgo, useLoad } from "../../components/ui";
import { MANAGER, roleOf } from "../../words";

const KINDS: { id: RequirementKind; label: string }[] = [
  { id: "functional", label: "Functional" },
  { id: "journey", label: "Journey" },
  { id: "discovery", label: "Discovery" },
  { id: "accessibility", label: "Accessibility" },
  { id: "speed", label: "Speed" },
  { id: "visual", label: "Visual" },
  { id: "security", label: "Security" },
  { id: "automation", label: "Automation" },
  { id: "api", label: "API" },
  { id: "compatibility", label: "Browsers" },
  { id: "mobile", label: "Mobile web" },
  { id: "localization", label: "Languages" },
];
const STATUS: Record<string, [string, string]> = {
  passed: ["Passed", "pass"],
  failed: ["Failed", "fail"],
  blocked: ["Blocked", "warn"],
  not_covered: ["Not covered", "warn"],
};
const EXAMPLE = `- A shopper can search for a product and add it to the cart
- The contact form sends a message and shows a confirmation
- Every page meets WCAG AA
- Pages load in under 3 seconds`;

/** Hand the client's requirements to the Project manager, check the test plan they write, answer them, and sign it off. */
export function Requirements({ project }: { project: Project }) {
  const navigate = useNavigate();
  const { toast } = useApp();
  const loaded = useLoad(() => api.getTestPlan(project.id), [project.id]);
  const staff = useLoad(() => api.listAgents(true), []);
  const [plan, setPlan] = useState<TestPlan | null>();
  const [draft, setDraft] = useState<TestPlan>();
  const [text, setText] = useState("");
  const [dragging, setDragging] = useState(false);
  const [reading, setReading] = useState("");
  const takeFile = async (file: File) => {
    setReading(file.name);
    try {
      const read = await readRequirements(file);
      setText((t) => (t.trim() ? `${t.trim()}\n\n${read}` : read).slice(0, 20000));
      toast(`Read ${file.name}: check the text, then hand it over`, "pass");
    } catch (e) {
      toast((e as Error).message, "fail");
    } finally {
      setReading("");
    }
  };
  const [writing, setWriting] = useState(false);
  const [busy, setBusy] = useState<"" | "plan" | "save" | "sign">("");

  // While the team works, look again now and then: the Project manager reports back when the job ends
  const working = plan?.status === "signed_off" && !plan.endedAt;
  useEffect(() => {
    if (!working) return;
    const timer = window.setInterval(loaded.reload, 10_000);
    return () => window.clearInterval(timer);
  }, [working, loaded.reload]);

  useEffect(() => {
    if (loaded.data !== undefined) {
      setPlan(loaded.data);
      setDraft(undefined);
      setWriting(!loaded.data);
    }
  }, [loaded.data]);

  const act = async <T,>(what: typeof busy, run: () => Promise<T>) => {
    setBusy(what);
    try {
      return await run();
    } catch (e) {
      toast((e as Error).message, "fail");
    } finally {
      setBusy("");
    }
  };
  const handOver = () => act("plan", async () => {
    const made = await api.planTests(project.id, text);
    setPlan(made);
    setDraft(undefined);
    setWriting(false);
  });
  const save = (changed: TestPlan) => act("save", async () => {
    const saved = await api.updateTestPlan(changed);
    setPlan(saved);
    setDraft(undefined);
    return saved;
  });
  const answer = (q: Question, value: string) => {
    const base = draft ?? plan!;
    save({ ...base, questions: base.questions.map((x) => (x.id === q.id ? { ...x, answer: value } : x)) });
  };
  const signOff = () => act("sign", async () => {
    let current = plan!;
    if (draft) current = (await api.updateTestPlan(draft)) ?? current;
    const signed = await api.signOff(current.id);
    setPlan(signed);
    setDraft(undefined);
    toast("Signed off: the team is starting", "pass");
    navigate(`/runs/${signed.groupId}`);
  });

  if (loaded.error) return <ErrorBox message={loaded.error} onRetry={loaded.reload} />;
  if (plan === undefined) return <Loading />;

  if (writing || !plan) {
    return (
      <div className="card stack requirements-intake">
        <div className="card-title-row">
          <RoleBadge role={MANAGER} />
          {plan && <Button small kind="ghost" onClick={() => setWriting(false)}><Undo2 size={13} /> Back to the plan</Button>}
        </div>
        <p>What does the client want tested? Paste their user stories, acceptance criteria or release notes, one requirement per line if you can. I'll plan who tests what and ask what I need to know. Nothing starts before you sign the plan off.</p>
        <div className={`drop-zone${dragging ? " dragging" : ""}`} onDragOver={(e) => { e.preventDefault(); setDragging(true); }} onDragLeave={() => setDragging(false)}
          onDrop={(e) => { e.preventDefault(); setDragging(false); const f = e.dataTransfer.files[0]; if (f) void takeFile(f); }}>
          <textarea className="input" rows={10} value={text} placeholder={EXAMPLE} maxLength={20000} onChange={(e) => setText(e.target.value)} aria-label="The client's requirements" />
          <div className="drop-bar small muted">
            <Upload size={13} /> Or drop a Word, PDF, Markdown or text file here, or
            <label className="link">choose one<input type="file" hidden accept=".docx,.pdf,.md,.markdown,.txt,.csv" onChange={(e) => { const f = e.target.files?.[0]; if (f) void takeFile(f); e.target.value = ""; }} /></label>
            {reading && <span>· reading {reading}…</span>}
          </div>
        </div>
        <div className="toolbar">
          <span className="small muted grow">I read them with the local model, which can take a minute.</span>
          <Button kind="primary" busy={busy === "plan"} disabled={!text.trim()} onClick={handOver}><Send size={14} /> Hand to the Project manager</Button>
        </div>
        {busy === "plan" && <p className="small muted"><span className="status-dot status-live-dot" aria-hidden="true" /> Reading your requirements and planning who takes each one…</p>}
      </div>
    );
  }

  const shown = draft ?? plan;
  const editable = plan.status === "draft";
  const agents = staff.data ?? [];
  const change = (id: string, patch: Partial<Requirement>) =>
    setDraft({ ...shown, requirements: shown.requirements.map((r) => (r.id === id ? { ...r, ...patch } : r)) });
  const add = () => {
    const n = Math.max(0, ...shown.requirements.map((r) => Number(r.id.replace(/\D/g, "")) || 0)) + 1;
    setDraft({ ...shown, requirements: [...shown.requirements, { id: `R${n}`, text: "", kind: "functional", agent: "functional", openRole: "", partial: false, passing: "", needs: [], note: "", status: "", evidence: [], retested: false }] });
  };
  const open = shown.questions.filter((q) => !q.answer);
  const team = shown.requirements.filter((r) => r.agent);

  return (
    <div className="stack">
      <div className="card manager-says">
        <div className="card-title-row">
          <RoleBadge role={MANAGER} />
          <span className="small muted">{plan.status === "signed_off" ? `Signed off ${timeAgo(plan.signedAt)}` : `Draft, ${timeAgo(plan.createdAt)}`}</span>
        </div>
        <p className="selectable">{plan.said}</p>
        {plan.status === "signed_off" && !plan.endedAt && (
          <div className="banner banner-info">
            <Radio size={15} /> The team is on it, as a pipeline on the Pipelines tab. I'll mark each requirement when their work comes back. <button className="link" onClick={() => navigate(`/runs/${plan.groupId}`)}>Watch the job</button>
          </div>
        )}
        {plan.endedAt && (
          <div className={`banner ${plan.requirements.some((r) => r.status === "failed") ? "banner-warn" : "banner-info"}`}>
            <FileText size={15} /> I reported back {timeAgo(plan.endedAt)}: each requirement below shows what it rests on. <Link className="link" to={`/p/${project.id}?tab=report`}>The client report</Link> starts with it. <button className="link" onClick={() => navigate(`/runs/${plan.groupId}`)}>The job</button>
          </div>
        )}
        {plan.gate && (
          <div className={`banner ${plan.gate.startsWith("No-go") ? "banner-warn" : "banner-info"}`}>
            <ShieldCheck size={15} /> Release gate: <strong>{plan.gate}</strong>{plan.gateReasons?.length ? `. ${plan.gateReasons.join("; ")}` : ""}
          </div>
        )}
      </div>

      {shown.questions.length > 0 && (
        <div className="stack">
          {shown.questions.map((q) => (
            <div key={q.id} className={`msg-card ask-card${q.answer ? "" : " ask-open"}`}>
              <div className="msg-card-head"><ShieldAlert size={14} className="tone-warn" /> <span className="grow">{q.answer ? "You answered" : "I need to know"}</span>
                {q.answer && <Badge tone="info">{q.answer === "yes" ? "Yes" : q.answer === "no" ? "No" : q.answer === "added" ? "Login added" : "Later"}</Badge>}
              </div>
              <p className="selectable">{q.text}</p>
              {editable && (
                <div className="ask-actions">
                  {(q.about === "forms" ? [["yes", "Yes, with test data"], ["no", "No"]] : [["added", "I added a login"], ["later", "Later"]]).map(([value, label]) => (
                    <Button key={value} small kind={q.answer === value ? "primary" : undefined} busy={busy === "save"} onClick={() => answer(q, value)}>{label}</Button>
                  ))}
                </div>
              )}
            </div>
          ))}
        </div>
      )}

      <section className="card">
        <div className="card-title-row">
          <h3><Briefcase size={15} /> Test plan</h3>
          <span className="small muted">{shown.requirements.length} requirements · {team.length} for the team{plan.source === "rules" ? " · split by line, not by the model" : ""}</span>
        </div>
        <ol className="req-list">
          {shown.requirements.map((r) => (
            <RequirementRow key={r.id} r={r} agents={agents} editable={editable} projectId={project.id} onChange={(patch) => change(r.id, patch)}
              onRemove={() => setDraft({ ...shown, requirements: shown.requirements.filter((x) => x.id !== r.id) })} />
          ))}
        </ol>
        {editable && <div><Button small kind="ghost" onClick={add}><Plus size={13} /> Add a requirement</Button></div>}
      </section>

      <div className="toolbar">
        <Button kind="ghost" onClick={() => { setText(plan.text); setWriting(true); }}>New requirements</Button>
        <span className="grow" />
        {editable && draft && <Button onClick={() => setDraft(undefined)}>Undo changes</Button>}
        {editable && draft && <Button busy={busy === "save"} onClick={() => save(draft)}>Save changes</Button>}
        {editable && (
          <Button kind="primary" busy={busy === "sign"} disabled={open.length > 0 || team.length === 0}
            title={open.length ? "Answer the questions above first" : team.length === 0 ? "Nothing in the plan is for the team" : undefined} onClick={signOff}>
            <CheckCircle2 size={14} /> Sign off and start
          </Button>
        )}
      </div>
      <details className="small">
        <summary className="muted">What you gave the Project manager</summary>
        <pre className="evidence selectable">{plan.text}</pre>
      </details>
    </div>
  );
}

function RequirementRow({ r, agents, editable, projectId, onChange, onRemove }: {
  r: Requirement;
  projectId: string;
  agents: Agent[];
  editable: boolean;
  onChange: (patch: Partial<Requirement>) => void;
  onRemove: () => void;
}) {
  const who = r.agent ? roleOf(agents.find((a) => a.id === r.agent) ?? r.agent) : undefined;
  return (
    <li className={`req${r.agent ? "" : " req-nobody"}`}>
      <span className="req-id mono small muted">{r.id}</span>
      <div className="req-body">
        {editable ? (
          <input className="input" value={r.text} onChange={(e) => onChange({ text: e.target.value })} aria-label={`${r.id}: requirement`} placeholder="What should work" />
        ) : <strong className="selectable">{r.text}</strong>}
        <div className="req-meta">
          {editable ? (
            <>
              <select className="input input-small" value={r.kind} onChange={(e) => onChange({ kind: e.target.value as RequirementKind })} aria-label={`${r.id}: kind`}>
                {KINDS.map((k) => <option key={k.id} value={k.id}>{k.label}</option>)}
              </select>
              <select className="input input-small" value={r.agent} onChange={(e) => onChange({ agent: e.target.value })} aria-label={`${r.id}: who takes it`}>
                {agents.map((a) => <option key={a.id} value={a.id}>{roleOf(a).title}</option>)}
                <option value="">Nobody (leave it out)</option>
              </select>
            </>
          ) : (
            <>
              {r.status && <Badge tone={STATUS[r.status][1]}>{STATUS[r.status][0]}</Badge>}
              <Badge>{KINDS.find((k) => k.id === r.kind)?.label ?? r.kind}</Badge>
              {who ? <RoleBadge role={who} small /> : <Badge tone="warn">Not covered</Badge>}
            </>
          )}
          {r.partial && <Badge tone="info">Partly</Badge>}
          {r.retested && <Badge tone="muted">Second try</Badge>}
          {!r.agent && r.openRole && <Badge tone="warn">Open role: {r.openRole}</Badge>}
          {r.needs.map((n) => <Badge key={n} tone="muted">Needs {n === "forms" ? "forms sent" : "a login"}</Badge>)}
        </div>
        {editable ? (
          <input className="input input-small" value={r.passing} onChange={(e) => onChange({ passing: e.target.value })} aria-label={`${r.id}: what passing means`} placeholder="Passes when…" />
        ) : <span className="small"><span className="muted">Passes when:</span> {r.passing}</span>}
        {r.note && !r.status && <span className="small muted">{r.note}</span>}
        {r.evidence.length > 0 && (
          <ul className="req-evidence small">
            {r.evidence.map((e, n) => (
              <li key={n} className="selectable">
                {e.text}
                {e.findingId ? <> <Link className="link" to={`/p/${projectId}?tab=tickets`}>Ticket</Link></>
                  : e.runId ? <> <Link className="link" to={`/runs/${e.runId}`}>Test run</Link></> : null}
              </li>
            ))}
          </ul>
        )}
      </div>
      {editable && <button className="icon-btn" onClick={onRemove} aria-label={`Remove ${r.id}`}><Trash2 size={14} /></button>}
    </li>
  );
}
