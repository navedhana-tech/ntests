import { api } from "../../api/client";
import type { FlakyCase, Project, Understanding, Verdict } from "../../api/types";
import { useApp } from "../../components/Shell";
import { Badge, Button, Loading, Stat, timeAgo, useLoad } from "../../components/ui";

const SAID: Record<string, [string, string]> = { go: ["Go", "pass"], go_with_risks: ["Go with risks", "warn"], no_go: ["No-go", "fail"] };

interface VisitResult { visit: number; worked: number; failed: number; unclear: number }

/** Each visit's flow results, from every flow's history, oldest visit first. */
export function perVisit(u: Understanding): VisitResult[] {
  const by = new Map<number, VisitResult>();
  for (const f of u.flows) {
    for (const [visit, verdict] of f.history) {
      const r = by.get(visit) ?? { visit, worked: 0, failed: 0, unclear: 0 };
      if (verdict === "worked") r.worked++;
      else if (verdict === "did_not_work") r.failed++;
      else r.unclear++;
      by.set(visit, r);
    }
  }
  return [...by.values()].sort((a, b) => a.visit - b.visit);
}

/** Flows whose result flipped between worked and did not work at least twice: not to be trusted on one run. */
export function flakyFlows(u: Understanding) {
  const flips = (h: [number, Verdict][]) => {
    const seen = h.map(([, v]) => v).filter((v) => v === "worked" || v === "did_not_work");
    return seen.slice(1).filter((v, i) => v !== seen[i]).length;
  };
  return u.flows.map((f) => ({ flow: f, flips: flips(f.history) })).filter((x) => x.flips >= 2).sort((a, b) => b.flips - a.flips);
}

/** One bar per visit: how many flows worked, did not work, or were unclear. */
function VisitChart({ rows }: { rows: VisitResult[] }) {
  const most = Math.max(1, ...rows.map((r) => r.worked + r.failed + r.unclear));
  return (
    <div className="trend" role="img" aria-label="Flows that worked and did not, per visit">
      {rows.slice(-30).map((r) => {
        const total = r.worked + r.failed + r.unclear;
        return (
          <div key={r.visit} className="trend-col" title={`Visit ${r.visit}: ${r.worked} worked, ${r.failed} did not, ${r.unclear} unclear`}>
            <div className="trend-bar" style={{ height: `${(total / most) * 100}%` }}>
              <span className="tone-bg-fail" style={{ flex: r.failed }} />
              <span className="tone-bg-muted" style={{ flex: r.unclear }} />
              <span className="tone-bg-pass" style={{ flex: r.worked }} />
            </div>
            <span className="trend-label">{r.visit}</span>
          </div>
        );
      })}
    </div>
  );
}

/** A project's builds and how its testing is trending: the gate's verdicts, each visit's results, what broke and got fixed, flaky flows. */
export function Builds({ project, u }: { project: Project; u: Understanding | null | undefined }) {
  const { toast } = useApp();
  const builds = useLoad(() => api.releaseGates(project.id), [project.id]);
  const flaky = useLoad(() => api.quarantine(project.id), [project.id]);
  const decide = async (id: string, decision: FlakyCase["decision"]) => {
    try {
      await api.decideQuarantine(project.id, id, decision);
      flaky.reload();
    } catch (e) {
      toast((e as Error).message, "fail");
    }
  };
  if (builds.loading && !builds.data) return <Loading />;
  const cases = Object.entries(flaky.data ?? {});
  const visits = u ? perVisit(u) : [];
  const last = visits[visits.length - 1];
  const rate = (r?: VisitResult) => (r && r.worked + r.failed ? Math.round((100 * r.worked) / (r.worked + r.failed)) : null);
  const now = rate(last), before = rate(visits[visits.length - 2]);
  const broke = u?.changes.filter((c) => c.kind === "broke").length ?? 0;
  const fixed = u?.changes.filter((c) => c.kind === "fixed").length ?? 0;
  const shaky = u ? flakyFlows(u) : [];
  const latest = builds.data?.[0];
  return (
    <div className="stack">
      <div className="stats">
        <Stat label="Latest build" value={latest ? `${latest.build}: ${SAID[latest.verdict]?.[0] ?? latest.verdict}` : "None judged"}
          tone={latest ? SAID[latest.verdict]?.[1] as "pass" | "warn" | "fail" : undefined} />
        <Stat label="Flows working, last visit" value={now === null ? "–" : `${now}%`}
          hint={before === null || now === null ? undefined : `${now >= before ? "+" : ""}${now - before} points since the visit before`} tone={now === null ? undefined : now >= 90 ? "pass" : now >= 70 ? "warn" : "fail"} />
        <Stat label="Broke between visits" value={broke} tone={broke ? "fail" : undefined} />
        <Stat label="Fixed between visits" value={fixed} tone={fixed ? "pass" : undefined} />
        <Stat label="Flaky flows" value={shaky.length} tone={shaky.length ? "warn" : undefined} hint="Flipped between working and not at least twice" />
      </div>
      <div className="two-col">
        <section className="card">
          <div className="card-title-row"><h3>Flows per visit</h3><span className="small muted"><span className="dot tone-bg-pass" /> worked <span className="dot tone-bg-fail" /> did not <span className="dot tone-bg-muted" /> unclear</span></div>
          {visits.length ? <VisitChart rows={visits} /> : <p className="muted">No visit yet. The Site analyst's first test run starts the history.</p>}
        </section>
        <section className="card">
          <h3>Flaky flows</h3>
          {!shaky.length ? <p className="muted">None: every flow has kept its result between visits.</p> : (
            <ul className="list">
              {shaky.slice(0, 8).map(({ flow, flips }) => (
                <li key={flow.id}><Badge tone="warn">{flips} flips</Badge> {flow.goal} <span className="mono muted small">{flow.page}</span></li>
              ))}
            </ul>
          )}
        </section>
      </div>
      <section className="card">
        <h3>Build history</h3>
        {!builds.data?.length ? <p className="muted">No build judged yet. Use Judge a build on the Release tab, or turn on "Judge the build when the pipeline ends" on a pipeline.</p> : (
          <table className="table">
            <thead><tr><th>Build</th><th>Verdict</th><th>Flaky rate</th><th>Why</th><th>When</th></tr></thead>
            <tbody>
              {builds.data.slice(0, 30).map((v) => {
                const [label, tone] = SAID[v.verdict] ?? [v.verdict, "muted"];
                return (
                  <tr key={`${v.build}-${v.at}`}>
                    <td className="mono selectable">{v.build}</td>
                    <td><Badge tone={tone}>{label}</Badge></td>
                    <td className="mono">{Math.round(v.flakyRate * 100)}%</td>
                    <td className="muted small">{[...v.reasons, ...v.risks].slice(0, 2).join("; ") || "Everything passed"}</td>
                    <td className="muted small">{timeAgo(v.at)}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        )}
      </section>
      <section className="card">
        <h3>Flaky cases the gate found</h3>
        {!cases.length ? <p className="muted">None. A case that fails, then passes on its clean re-run, is listed here for you to decide on.</p> : (
          <table className="table">
            <thead><tr><th>Case</th><th>Your decision</th><th /></tr></thead>
            <tbody>
              {cases.map(([id, c]) => (
                <tr key={id}>
                  <td className="selectable">{c.title}</td>
                  <td><Badge tone={c.decision === "quarantined" ? "warn" : c.decision === "kept" ? "pass" : "muted"}>
                    {c.decision === "quarantined" ? "Quarantined: a risk only" : c.decision === "kept" ? "Kept: counts" : "Waiting for you"}</Badge></td>
                  <td className="row-actions">
                    {c.decision !== "quarantined" && <Button small onClick={() => decide(id, "quarantined")}>Quarantine</Button>}
                    {c.decision !== "kept" && <Button small onClick={() => decide(id, "kept")}>Keep counting it</Button>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>
    </div>
  );
}
