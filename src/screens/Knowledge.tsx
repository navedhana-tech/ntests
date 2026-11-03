import { Fragment, useMemo, useState } from "react";
import { ArrowRight, ChevronDown, ChevronRight, Lightbulb } from "lucide-react";
import { api } from "../api/client";
import type { Flow, Project, Understanding } from "../api/types";
import { Badge, Button, Empty, ErrorBox, Loading, VerdictBadge, useLoad } from "../components/ui";

/** A state fact in plain words: what the browser keeps, what the server accepted, or being signed in. */
export function describeFact(fact: string): string {
  if (fact === "signed_in") return "signed in";
  const [kind, ...rest] = fact.split(":");
  const name = rest.join(":");
  return ({ local: `browser keeps "${name}"`, session: `tab keeps "${name}"`, cookie: `cookie "${name}"`, accepted: `server accepted ${name}` } as Record<string, string>)[kind] ?? fact;
}

type FlowFilter ="tried" | "worked" | "did_not_work" | "unclear" | "untried" | "needs_login";

function flowMatches(f: Flow, filter: FlowFilter): boolean {
  switch (filter) {
    case "tried": return f.timesDone > 0;
    case "untried": return f.timesDone === 0 && f.status !== "needs_login";
    case "needs_login": return f.status === "needs_login";
    default: return f.verdict === filter;
  }
}

export function FlowsTab({ u }: { u: Understanding }) {
  const [filter, setFilter] = useState<FlowFilter>("tried");
  const [intent, setIntent] = useState<"all" | "normal" | "negative">("all");
  const [query, setQuery] = useState("");
  const [open, setOpen] = useState<string | null>(null);
  const filters: { id: FlowFilter; label: string }[] = [
    { id: "tried", label: "Tried" }, { id: "worked", label: "Works" }, { id: "did_not_work", label: "Did not work" },
    { id: "unclear", label: "Unclear" }, { id: "untried", label: "Not tried yet" }, { id: "needs_login", label: "Needs login" },
  ];
  const shown = useMemo(() => {
    const q = query.trim().toLowerCase();
    return u.flows.filter((f) => flowMatches(f, filter) && (intent === "all" || f.intent === intent) && (!q || `${f.goal} ${f.page}`.toLowerCase().includes(q)));
  }, [u.flows, filter, intent, query]);
  return (
    <div className="stack">
      <p className="muted">A flow is a few steps on one page with a goal, like signing in. <strong>Normal</strong> flows use a feature properly; <strong>negative</strong> ones break one thing on purpose, like leaving a required field empty, and should be refused by the site.</p>
      <div className="toolbar">
        <div className="segmented">
          {filters.map((f) => (
            <button key={f.id} className={filter === f.id ? "active" : ""} onClick={() => setFilter(f.id)}>
              {f.label} <span className="tab-count">{u.flows.filter((x) => flowMatches(x, f.id)).length}</span>
            </button>
          ))}
        </div>
        <select className="input input-small" value={intent} onChange={(e) => setIntent(e.target.value as typeof intent)} aria-label="Kind of flow">
          <option value="all">Normal and negative</option>
          <option value="normal">Normal only</option>
          <option value="negative">Negative only</option>
        </select>
        <input className="input input-small grow" placeholder="Search flows or pages" value={query} onChange={(e) => setQuery(e.target.value)} />
      </div>
      {shown.length === 0 ? <Empty title="No flows here" /> : (
        <table className="table">
          <thead><tr><th /><th>Flow</th><th>Page</th><th>Kind</th><th>Result</th><th title="Its result on each visit, oldest first">By visit</th></tr></thead>
          <tbody>
            {shown.map((f) => (
              <Fragment key={f.id}>
                <tr className="clickable" onClick={() => setOpen(open === f.id ? null : f.id)} aria-expanded={open === f.id}>
                  <td className="w-icon">{open === f.id ? <ChevronDown size={14} /> : <ChevronRight size={14} />}</td>
                  <td className="selectable">{f.goal}</td>
                  <td className="mono small">{f.page}</td>
                  <td><Badge tone={f.intent === "negative" ? "info" : "muted"}>{f.intent}</Badge></td>
                  <td>{f.status === "needs_login" ? <Badge tone="warn">Needs a login</Badge> : f.timesDone ? <VerdictBadge verdict={f.verdict} intent={f.intent} /> : <Badge>Not tried</Badge>}</td>
                  <td><History visits={f.history} /></td>
                </tr>
                {open === f.id && (
                  <tr className="detail-row">
                    <td />
                    <td colSpan={5}>
                      <div className="detail selectable">
                        <div><span className="muted">Steps:</span> {f.steps.join(" → ") || "none"}</div>
                        {f.lastResult && <div><span className="muted">Last result (visit {f.lastRun}):</span> {f.lastResult}</div>}
                        {f.requires.length > 0 && <div><span className="muted">Needs first:</span> {f.requires.map(describeFact).join(", ")}</div>}
                        {f.produces.length > 0 && <div><span className="muted">Leaves behind:</span> {f.produces.map(describeFact).join(", ")}</div>}
                      </div>
                    </td>
                  </tr>
                )}
              </Fragment>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}

export function PagesTab({ u }: { u: Understanding }) {
  if (u.pages.length === 0) return <Empty title="No pages understood yet" />;
  return (
    <table className="table">
      <thead><tr><th>Page</th><th>What it is for</th><th>Flows</th><th>Confidence</th></tr></thead>
      <tbody>
        {u.pages.map((p) => {
          const total = p.support + p.doubts;
          return (
            <tr key={p.page}>
              <td className="mono small">{p.page}</td>
              <td className="selectable">{p.purpose || <span className="muted">Not described</span>}</td>
              <td>{p.flows}</td>
              <td>{total === 0 ? <span className="muted small">Not tested yet</span> : <Badge tone={p.support >= p.doubts ? "pass" : "warn"}>{p.support} of {total} results agree</Badge>}</td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}

export function JourneysTab({ u }: { u: Understanding }) {
  return (
    <div className="stack">
      <p className="muted">A journey is several flows in order that reach a goal, like registering and then signing in. The agents chain them from evidence: what each flow needs and what the one before it made. One journey runs end to end each visit.</p>
      {u.journeys.length === 0 ? <Empty title="No journeys yet">They appear once a flow has been seen to need another one first.</Empty> : u.journeys.map((j) => (
        <div key={j.steps.join(">")} className="card">
          <div className="journey">
            {j.steps.map((s, n) => (
              <Fragment key={n}>
                {n > 0 && <ArrowRight size={14} className="muted" />}
                <span className={`journey-step${j.failedAt === s ? " failed" : ""}`}>{s}</span>
              </Fragment>
            ))}
          </div>
          <div className="card-foot">
            {j.verdict ? <VerdictBadge verdict={j.verdict} /> : <Badge>Not run end to end yet</Badge>}
            {j.timesRun > 0 && <span className="muted small">Run {j.timesRun === 1 ? "once" : `${j.timesRun} times`}, last on visit {j.lastRun}</span>}
            {j.failedAt && <span className="tone-fail small">Stopped at: {j.failedAt}</span>}
          </div>
        </div>
      ))}
      {u.overview.journeys.length > 0 && (
        <div className="card">
          <h3>Journeys the model expects</h3>
          <p className="muted small">From the agents' picture of the whole site, not yet proven by runs.</p>
          <ul className="list selectable">{u.overview.journeys.map((j) => <li key={j}>{j}</li>)}</ul>
        </div>
      )}
    </div>
  );
}

const PAGE = 30;

export function LearnedTab({ project, u }: { project: Project; u: Understanding }) {
  const [limit, setLimit] = useState(PAGE);
  const observations = useLoad(() => api.observations(project.id, limit, 0), [project.id, limit]);
  const [onlyExplained, setOnlyExplained] = useState(true);
  const rows = (observations.data ?? []).filter((o) => !onlyExplained || o.explanation);
  return (
    <div className="stack">
      <div className="two-col">
        <div className="card">
          <h3>Field rules</h3>
          <p className="muted small">What the site said each field must hold, turned into rules the agents fill by.</p>
          {u.fieldRules.length === 0 ? <p className="muted">None yet.</p> : (
            <ul className="list">{u.fieldRules.map((r) => <li key={`${r.field}${r.rule}`}><strong>{r.field}</strong>: {r.rule.replace("_", " ")} {r.value.replace(/[{}]/g, "")}</li>)}</ul>
          )}
        </div>
        <div className="card">
          <h3>Test accounts the agents made</h3>
          <p className="muted small">Their passwords are never stored by the app.</p>
          {u.testAccounts.length === 0 ? <p className="muted">None yet.</p> : (
            <ul className="list mono small selectable">{u.testAccounts.map(([email, visit]) => <li key={email}>{email} <span className="muted">(visit {visit})</span></li>)}</ul>
          )}
        </div>
      </div>
      {u.dataFlow.length > 0 && (
        <div className="card">
          <h3>Data that travels between pages</h3>
          <ul className="list">{u.dataFlow.map((d) => <li key={`${d.field}${d.fromPage}${d.toPage}`}><strong>{d.field}</strong> typed on <span className="mono">{d.fromPage}</span> shows on <span className="mono">{d.toPage}</span> ({d.seen}x)</li>)}</ul>
        </div>
      )}
      {u.dataChecks.length > 0 && (
        <div className="card">
          <h3>Data checks</h3>
          <ul className="list">{u.dataChecks.map((c) => <li key={`${c.flow}${c.kind}`}><Badge tone={c.passed ? "pass" : "fail"}>{c.passed ? "Passed" : "Failed"}</Badge> {c.kind}: {c.flow} <span className="muted small">{c.detail}</span></li>)}</ul>
        </div>
      )}
      <div className="card">
        <div className="card-title-row">
          <h3>Every result, read in context</h3>
          <label className="small muted"><input type="checkbox" checked={onlyExplained} onChange={(e) => setOnlyExplained(e.target.checked)} /> Only those the model explained</label>
        </div>
        <p className="muted small">After each flow, the model reads the result with the steps that led to it, and names the rule it shows.</p>
        {observations.error ? <ErrorBox message={observations.error} onRetry={observations.reload} /> : !observations.data ? <Loading /> : rows.length === 0 ? <p className="muted">Nothing here yet.</p> : (
          <ul className="observations">
            {rows.map((o) => (
              <li key={o.id}>
                <div className="obs-head">
                  <VerdictBadge verdict={o.verdict} intent={o.intent} />
                  <strong className="selectable">{o.goal}</strong>
                  <span className="mono muted small">{o.page} → {o.wentTo}</span>
                  <span className="muted small">visit {o.run}</span>
                </div>
                {o.reply.length > 0 && <div className="small selectable"><span className="muted">Site said{o.tone ? ` (${o.tone})` : ""}:</span> {o.reply.join("; ")}</div>}
                {o.calls.length > 0 && <div className="small mono muted selectable">{o.calls.join(", ")}</div>}
                {o.explanation && <div className="obs-explain selectable">{o.explanation}</div>}
                {o.belief && <div className="obs-rule selectable"><Lightbulb size={13} /> {o.belief}</div>}
              </li>
            ))}
          </ul>
        )}
        {(observations.data?.length ?? 0) >= limit && <Button small onClick={() => setLimit(limit + PAGE)}>Show more</Button>}
      </div>
    </div>
  );
}

const VERDICT_WORDS: Record<string, string> = { worked: "worked", did_not_work: "did not work", unclear: "unclear", "": "not judged" };

/** One square per visit that ran the flow: a flaky flow and the visit something broke on show at a glance. */
function History({ visits }: { visits: [number, string][] }) {
  if (visits.length === 0) return <span className="muted small">none</span>;
  const shown = visits.slice(-12);
  return (
    <span className="history" aria-label={shown.map(([v, d]) => `visit ${v}: ${VERDICT_WORDS[d] ?? d}`).join(", ")}>
      {shown.map(([visit, verdict]) => <span key={visit} className={`h-${verdict}`} title={`Visit ${visit}: ${VERDICT_WORDS[verdict] ?? verdict}`} />)}
    </span>
  );
}
