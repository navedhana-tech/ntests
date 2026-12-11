import { useState } from "react";
import { Check, Copy, Gauge, ShieldAlert, ShieldCheck, ShieldX } from "../../icons";
import { api } from "../../api/client";
import type { GateItem, Project, ReleaseCall, ReleaseVerdict } from "../../api/types";
import { useApp } from "../../components/Shell";
import { useRole } from "../../components/staff";
import { Badge, Button, Empty, ErrorBox, Field, Loading, Modal, Stat, timeAgo, useLoad } from "../../components/ui";

const CALL: Record<ReleaseCall, { label: string; tone: string; icon: typeof ShieldCheck; says: string }> = {
  go: { label: "Go", tone: "pass", icon: ShieldCheck, says: "Nothing found stops this build. Ship it." },
  go_with_risks: { label: "Go with risks", tone: "warn", icon: ShieldAlert, says: "Nothing stops it, but it ships with the risks below. Your call." },
  no_go: { label: "No-go", tone: "fail", icon: ShieldX, says: "Don't ship this build: the reasons below stop it." },
};

const STATUS: Record<GateItem["status"], [string, string]> = {
  failed: ["Failed", "fail"], blocked: ["Blocked", "warn"], flaky: ["Flaky", "warn"], not_covered: ["Not covered", "muted"],
  inconclusive: ["Unclear", "muted"], passed: ["Passed", "pass"],
};
const ORDER = Object.keys(STATUS);

const KIND: Record<string, string> = {
  functional: "Functional", journey: "Journey", discovery: "Discovery", accessibility: "Accessibility", speed: "Speed", visual: "Visual",
  security: "Security", automation: "Automation", api: "API", compatibility: "Browsers", mobile: "Mobile web", localization: "Languages",
};

function Verdict({ v }: { v: ReleaseVerdict }) {
  const c = CALL[v.verdict];
  const Icon = c.icon;
  const p0 = v.items.filter((i) => i.priority === "P0");
  const high = v.tickets.filter((t) => t.severity === "high" || t.severity === "critical");
  const items = [...v.items].sort((a, b) => ORDER.indexOf(a.status) - ORDER.indexOf(b.status) || a.priority.localeCompare(b.priority));
  return (
    <div className="stack">
      <section className={`card release-call release-${c.tone}`} aria-label={`Build ${v.build}: ${c.label}`}>
        <Icon size={22} className={`tone-${c.tone}`} />
        <div className="grow">
          <div className="label release-eyebrow">Release gate</div>
          <div className="release-word">{c.label} <span className="muted">· build {v.build}</span></div>
          <p className="muted">{c.says}</p>
          <p className="small muted">Decided {timeAgo(v.at)}{v.comparedWith ? ` · compared with build ${v.comparedWith}, the last that passed` : " · no earlier build passed to compare with"}</p>
        </div>
      </section>
      <div className="stats">
        <Stat label="P0 requirements passed" value={`${p0.filter((i) => i.status === "passed").length} of ${p0.length}`} tone={p0.every((i) => i.status === "passed") ? "pass" : "fail"} />
        <Stat label="High bugs" value={high.length} tone={high.length ? "fail" : "pass"} hint="Confirmed high or critical bugs found on this build" />
        <Stat label="Flaky rate" value={`${Math.round(v.flakyRate * 100)}%`} tone={v.flakyRate >= 0.05 ? "warn" : undefined} hint="Failures that passed on their clean re-run. The limit is 5%" />
        <Stat label="Not covered" value={v.notCovered.length} tone={v.notCovered.length ? "warn" : undefined} />
      </div>
      {(v.reasons.length > 0 || v.risks.length > 0) && (
        <div className="two-col">
          {v.reasons.length > 0 && (
            <div className="card tone-edge-fail release-list">
              <h3>Why it stops</h3>
              <ul className="list selectable">{v.reasons.map((r) => <li key={r}>{r}</li>)}</ul>
            </div>
          )}
          {v.risks.length > 0 && (
            <div className="card tone-edge-warn release-list">
              <h3>Risks it would ship with</h3>
              <ul className="list selectable">{v.risks.map((r) => <li key={r}>{r}</li>)}</ul>
            </div>
          )}
        </div>
      )}
      {v.notCovered.length > 0 && (
        <div className="card release-list">
          <h3>Nobody checked</h3>
          <ul className="list selectable">{v.notCovered.map((r) => <li key={r}>{r}</li>)}</ul>
        </div>
      )}
      <h2 className="section-title">What was checked on build {v.build}</h2>
      {items.length === 0 ? <p className="muted">No requirement or test case was tagged with this build.</p> : (
        <table className="table">
          <thead><tr><th>Result</th><th>Priority</th><th>What</th><th>Kind</th><th>Detail</th></tr></thead>
          <tbody>
            {items.map((i) => (
              <tr key={i.id}>
                <td><Badge tone={STATUS[i.status][1]}>{STATUS[i.status][0]}</Badge></td>
                <td><Badge tone={i.priority === "P0" ? "info" : "muted"}>{i.priority}</Badge></td>
                <td className="selectable">{i.title}</td>
                <td className="muted">{KIND[i.kind] ?? (i.kind || "–")}</td>
                <td className="small muted selectable">{i.detail}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {v.tickets.length > 0 && (
        <>
          <h2 className="section-title">Bugs on this build</h2>
          <ul className="card list">
            {v.tickets.map((t) => (
              <li key={t.id} className="selectable">
                <Badge tone={t.severity === "high" || t.severity === "critical" ? "fail" : t.severity === "medium" ? "warn" : "muted"}>{t.severity}</Badge>{" "}
                {t.priority && <Badge tone="info">{t.priority}</Badge>} {t.title} <span className="small muted">· {KIND[t.kind] ?? t.kind} · {t.status}</span>
              </li>
            ))}
          </ul>
        </>
      )}
    </div>
  );
}

/** Judges a build from here: the build's name and the test run it is judged on, newest finished first. */
function JudgeBuild({ project, onClose, onJudged }: { project: Project; onClose: () => void; onJudged: () => void }) {
  const { toast } = useApp();
  const runs = useLoad(() => api.listRuns(project.id, 30), [project.id]);
  const role = useRole();
  // Testers' finished runs first: the Site analyst's visits leave nothing the gate can weigh
  const done = (runs.data ?? []).filter((r) => r.status !== "running")
    .sort((a, b) => Number(!a.agentId || a.agentId === "learning") - Number(!b.agentId || b.agentId === "learning") || Number(a.status !== "completed") - Number(b.status !== "completed"));
  const [build, setBuild] = useState("");
  const [runId, setRunId] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const run = runId || done[0]?.id || "";
  const judge = async () => {
    setBusy(true);
    setError("");
    try {
      const v = await api.judgeBuild(project.id, build.trim(), run);
      toast(`Build ${v.build}: ${CALL[v.verdict].label}`, v.verdict === "go" ? "pass" : v.verdict === "no_go" ? "fail" : "info");
      onJudged();
      onClose();
    } catch (e) {
      const said = (e as Error).message;
      setError(said.startsWith("No results for build") ? "That test run left no results the gate can weigh. Pick a run by a tester, like the Functional tester, or one a pipeline ran from the test plan." : said);
    } finally {
      setBusy(false);
    }
  };
  return (
    <Modal title="Judge this build" onClose={onClose} footer={<>
      <Button kind="ghost" onClick={onClose}>Cancel</Button>
      <Button kind="primary" onClick={judge} busy={busy} disabled={!build.trim() || !run}><Gauge size={14} /> Judge it</Button>
    </>}>
      <div className="stack">
        <p className="muted">The release gate weighs what the team found on this build: every P0 requirement passed, no confirmed high bug, no new regression, few flaky tests. The verdict is kept in the build history.</p>
        <Field label="Build" hint="The version or commit you are about to ship, like 1.4.2 or a1b2c3d.">
          <input className="input mono" value={build} onChange={(e) => setBuild(e.target.value)} placeholder="1.4.2" autoFocus />
        </Field>
        <Field label="Judged on the test run" hint="Its results are tagged with the build.">
          <select className="input" value={run} onChange={(e) => setRunId(e.target.value)} disabled={!done.length}>
            {!done.length && <option>No finished test run yet</option>}
            {done.map((r) => <option key={r.id} value={r.id}>{new Date(r.startedAt).toLocaleString()} · {role(r.agentId || "learning").title} · {r.status}</option>)}
          </select>
        </Field>
        {error && <p className="tone-fail selectable">{error}</p>}
      </div>
    </Modal>
  );
}

/** How to get a verdict: from here, or from the command line on work tagged with a build. */
function HowTo({ project, onJudge }: { project: Project; onJudge: () => void }) {
  const { toast } = useApp();
  const command = `ntests gate "${project.name}" --build <build id>`;
  return (
    <Empty icon={<ShieldCheck size={28} />} title="No build judged yet" action={
      <>
        <Button kind="primary" onClick={onJudge}><Gauge size={14} /> Judge this build</Button>
        <p>Or from your pipeline: tag the team's work with the build (<span className="mono">ntests run --build</span>), then ask for the verdict from your pipeline:</p>
        <button className="code-copy mono" onClick={() => navigator.clipboard.writeText(command).then(() => toast("Copied", "pass"))}>
          {command} <Copy size={13} />
        </button>
      </>
    }>
      The release gate says Go, Go with risks or No-go on a build, from what the team found on it: every P0 requirement
      passed, no confirmed high bug, no new regression, few flaky tests.
    </Empty>
  );
}

/** A client's builds and the release gate's verdict on each: may this build ship? */
export function Release({ project }: { project: Project }) {
  const { data, error, loading, reload } = useLoad(() => api.releaseGates(project.id), [project.id]);
  const [picked, setPicked] = useState(0);
  const [judging, setJudging] = useState(false);
  const judge = judging && <JudgeBuild project={project} onClose={() => setJudging(false)} onJudged={() => { setPicked(0); reload(); }} />;
  if (error) return <ErrorBox message={error} onRetry={reload} />;
  if (loading && !data) return <Loading />;
  if (!data?.length) return <><HowTo project={project} onJudge={() => setJudging(true)} />{judge}</>;
  const v = data[Math.min(picked, data.length - 1)];
  return (
    <div className="release">
      {judge}
      <Verdict v={v} />
      <aside className="card release-builds" aria-label="Builds">
        <div className="card-title-row"><h3>Builds</h3><Button small kind="primary" onClick={() => setJudging(true)}><Gauge size={13} /> Judge a build</Button></div>
        <ul>
          {data.map((b, i) => (
            <li key={`${b.build}-${b.at}`}>
              <button className={`release-build${i === picked ? " active" : ""}`} onClick={() => setPicked(i)} aria-current={i === picked}>
                <span className="mono">{b.build}</span>
                <Badge tone={CALL[b.verdict].tone}>{b.verdict === "go" && <Check size={11} />} {CALL[b.verdict].label}</Badge>
                <span className="small muted">{timeAgo(b.at)}</span>
              </button>
            </li>
          ))}
        </ul>
      </aside>
    </div>
  );
}

/** The latest build's verdict, for a client's card: nothing until a build was judged. */
export function LatestRelease({ projectId }: { projectId: string }) {
  const { data } = useLoad(() => api.releaseGates(projectId), [projectId]);
  const v = data?.[0];
  if (!v) return null;
  return <span title={`Release gate on build ${v.build}, ${timeAgo(v.at)}`}><Badge tone={CALL[v.verdict].tone}>Build {v.build}: {CALL[v.verdict].label}</Badge></span>;
}
