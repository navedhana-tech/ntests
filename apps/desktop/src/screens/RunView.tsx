import { useEffect, useMemo, useRef, useState } from "react";
import { useNavigate, useParams } from "react-router";
import { AlertTriangle, ArrowLeft, BookOpen, Bot, Brain, Bug, CheckCircle2, CircleDashed, Compass, FileSearch, HelpCircle, Lightbulb, Route, ShieldAlert, Square, XCircle } from "lucide-react";
import { api, onRunUpdate } from "../api/client";
import type { RunDetail, RunEvent } from "../api/types";
import { PageHeader, useApp } from "../components/Shell";
import { Button, ErrorBox, Loading, RunStatusBadge, Stat, Tabs, duration } from "../components/ui";
import { useRole } from "../components/staff";

interface FlowItem {
  kind: "flow";
  start: RunEvent;
  results: RunEvent[];
}
type Item = FlowItem | { kind: "event"; event: RunEvent };

/** Events in order, with each flow's results, explanations and refusals kept under it. */
function group(events: RunEvent[]): Item[] {
  const items: Item[] = [];
  let flow: FlowItem | null = null;
  for (const e of events) {
    if (e.kind === "summary" || e.kind === "output") continue;
    if (e.kind === "flow_started") {
      flow = { kind: "flow", start: e, results: [] };
      items.push(flow);
    } else if (flow && ["flow_result", "understood", "refused", "surprise", "error"].includes(e.kind)) {
      flow.results.push(e);
    } else {
      if (e.kind !== "note" || !e.text.startsWith("Trying a failed flow")) flow = null;
      items.push({ kind: "event", event: e });
    }
  }
  return items;
}

function nowDoing(e: RunEvent | undefined): string {
  if (!e) return "Getting started";
  switch (e.kind) {
    case "visit": return `${e.text}: opening the site`;
    case "page_opened": return `Opening ${e.text}`;
    case "page_understood": return "Read a page; deciding what to try";
    case "flow_started": return `${e.replay ? "Checking" : "Trying"}: ${e.text}`;
    case "flow_result": return "Judging the result";
    case "understood": return "Explained the result; choosing the next step";
    case "model": return e.text;
    case "overview": return "Writing down what the site is";
    case "experiment": return `Testing a guess: ${plainExperiment(e.text)}`;
    case "journey": return `Journey ${e.text}`;
    case "note": return e.text;
    case "refused": return "Refused an action for safety; choosing another";
    case "finding": return `Found: ${e.text}`;
    default: return "Working";
  }
}

/** "cold: Sign in" as people say it: an experiment's kind is the agent's word for why it runs the flow now. */
function plainExperiment(text: string): string {
  const [kind, ...rest] = text.split(": ");
  const why: Record<string, string> = { cold: "in a fresh visit", confirm: "again to confirm what it needs", setup: "first, to set up the next one" };
  return why[kind] ? `${rest.join(": ")} (${why[kind]})` : text;
}

function FlowRow({ item }: { item: FlowItem }) {
  const verdict = item.results.find((r) => r.verdict)?.verdict;
  const refused = item.results.find((r) => r.kind === "refused");
  const icon = refused ? <ShieldAlert size={15} className="tone-warn" /> :
    verdict === "worked" ? <CheckCircle2 size={15} className="tone-pass" /> :
    verdict === "did_not_work" ? <XCircle size={15} className="tone-fail" /> :
    verdict === "unclear" ? <HelpCircle size={15} className="tone-warn" /> : <CircleDashed size={15} className="muted" />;
  return (
    <li className="tl-flow">
      <div className="tl-head">
        {icon}
        <span className="selectable">{item.results.length ? (item.start.replay ? "Checked" : "Tried") : item.start.replay ? "Checking" : "Trying"}: <strong>{item.start.text}</strong></span>
        <span className="muted small">importance {item.start.importance}</span>
      </div>
      {item.results.map((r, n) => (
        <div key={n} className={`tl-detail tl-${r.kind}`}>
          {r.kind === "understood" ? <><Brain size={13} /> <span className="selectable">{r.text}</span>{r.rule && <div className="obs-rule"><Lightbulb size={13} /> {r.rule}</div>}</> :
            r.kind === "refused" ? <><ShieldAlert size={13} /> Refused by the safety rules: {r.text}</> :
            r.kind === "surprise" ? <><AlertTriangle size={13} /> Behaved differently than before: {r.text.replace(/component:\w+:/g, "").replace(/::/g, ":")}</> :
            <span className="selectable">{r.text}</span>}
        </div>
      ))}
    </li>
  );
}

/** A risky action the agent is waiting on (run with --ask-before-risky): Allow or Refuse here, or it is refused when time runs out. */
function ApprovalRow({ e, projectId, answered }: { e: RunEvent; projectId: string; answered: boolean }) {
  const [sent, setSent] = useState<boolean>();
  const [error, setError] = useState("");
  const answer = (allowed: boolean) => api.answerApproval(projectId, e.id ?? "", allowed).then(() => setSent(allowed), (err) => setError(String(err?.message ?? err)));
  return (
    <li className="tl-event tl-approval">
      <ShieldAlert size={14} className="tone-warn" /> <span className="selectable">{e.text}</span>
      {!answered && sent === undefined && !error && (
        <div className="tl-detail">
          <Button onClick={() => answer(true)}>Allow</Button> <Button onClick={() => answer(false)}>Refuse</Button>
        </div>
      )}
      {sent !== undefined && !answered && <div className="tl-detail muted">{sent ? "Allowed" : "Refused"}, passing it on…</div>}
      {error && <div className="tl-detail tone-fail">{error}</div>}
    </li>
  );
}

function EventRow({ e }: { e: RunEvent }) {
  const icon = {
    visit: <Compass size={15} />, page_opened: <FileSearch size={14} className="muted" />, page_understood: <BookOpen size={14} className="muted" />,
    journey: <Route size={14} />, experiment: <FileSearch size={14} />, overview: <BookOpen size={14} />, fatal: <XCircle size={14} className="tone-fail" />,
    error: <AlertTriangle size={14} className="tone-fail" />,
  }[e.kind];
  const label = {
    page_opened: "Opened", page_understood: "Read", journey: "Journey", experiment: "Testing a guess:", overview: "The site:", fatal: "Stopped:", error: "Problem:",
  }[e.kind];
  if (e.kind === "visit") return <li className="tl-visit">{icon} {e.text}</li>;
  if (e.kind === "finding") {
    return (
      <li className="tl-event tl-finding">
        <Bug size={14} className={e.severity === "high" ? "tone-fail" : e.severity === "low" ? "muted" : "tone-warn"} />
        <span className="muted">Filed a bug ticket{e.severity ? ` (${e.severity})` : ""}:</span> <span className="selectable">{e.text}</span>
        {e.page && <> <span className="mono muted small">{e.page}</span></>}
        {e.evidence && <div className="tl-detail selectable">{e.evidence}</div>}
      </li>
    );
  }
  if (e.kind === "done") {
    // The learner names the folder it saved to, which means nothing to a person; other agents say what they did
    const text = e.text.includes("website_knowledge") ? "Saved what I learned. It shows on the client's page." : e.text || "Done";
    return <li className="tl-event"><CheckCircle2 size={14} className="tone-pass" /> {text}</li>;
  }
  return (
    <li className={`tl-event tl-${e.kind}`}>
      {icon} {label && <span className="muted">{label}</span>} <span className="selectable">{e.kind === "experiment" ? plainExperiment(e.text) : e.text}</span>
    </li>
  );
}

export function RunView() {
  const { runId = "" } = useParams();
  const navigate = useNavigate();
  const { reloadProjects, toast } = useApp();
  const role = useRole();
  const [detail, setDetail] = useState<RunDetail>();
  const [error, setError] = useState("");
  const [tab, setTab] = useState<"timeline" | "output">("timeline");
  const [stopping, setStopping] = useState(false);
  const [lastAt, setLastAt] = useState(Date.now());
  const [, tick] = useState(0);
  const listRef = useRef<HTMLDivElement>(null);
  const follow = useRef(true);

  // The group this run is in, so the lanes can follow the runs started with it, like a plan's next step
  const groupId = useRef("");
  useEffect(() => {
    let alive = true;
    const refreshGroup = () => api.getRun(runId).then((d) => alive && setDetail((old) => old && { ...old, group: d.group, plan: d.plan })).catch(() => {});
    // Lines that arrive while the log loads are kept, then joined to it without repeating those the log already has
    let pending: { line: string; event: RunEvent | null }[] | null = [];
    const stop = onRunUpdate((u) => {
      if (u.type === "Line" && u.runId === runId) {
        setLastAt(Date.now());
        if (pending) pending.push({ line: u.line, event: u.event });
        else setDetail((d) => d && { ...d, lines: [...d.lines, u.line], events: u.event ? [...d.events, u.event] : d.events });
      } else if (u.type === "Ended") {
        // This run, or one started with it whose lane shows its status
        setDetail((d) => d && { ...d, run: u.run.id === runId ? u.run : d.run, group: d.group.map((r) => (r.id === u.run.id ? u.run : r)) });
        // A plan starts its next step as one ends
        if (u.run.groupId === groupId.current && u.run.planId) setTimeout(refreshGroup, 1500);
      } else if (u.type === "PlanEnded" && u.groupId === groupId.current) {
        refreshGroup();
      }
    });
    api.getRun(runId).then((d) => {
      if (!alive) return;
      groupId.current = d.run.groupId;
      const early = pending ?? [];
      pending = null;
      let overlap = Math.min(early.length, d.lines.length);
      while (overlap > 0 && early.slice(0, overlap).some((p, n) => p.line !== d.lines[d.lines.length - overlap + n])) overlap--;
      const fresh = early.slice(overlap);
      setDetail({ ...d, lines: [...d.lines, ...fresh.map((p) => p.line)], events: [...d.events, ...fresh.flatMap((p) => (p.event ? [p.event] : []))] });
    }).catch((e) => setError(e.message));
    const timer = setInterval(() => tick((n) => n + 1), 1000);
    return () => {
      alive = false;
      stop();
      clearInterval(timer);
    };
  }, [runId]);

  const items = useMemo(() => group(detail?.events ?? []), [detail?.events]);
  const answeredIds = useMemo(() => new Set((detail?.events ?? []).filter((e) => e.kind === "approval_answered").map((e) => e.id ?? "")), [detail?.events]);
  useEffect(() => {
    if (follow.current && listRef.current) listRef.current.scrollTop = listRef.current.scrollHeight;
  }, [items.length, detail?.lines.length, tab]);

  if (error) return <div className="page"><ErrorBox message={error} /></div>;
  if (!detail) return <div className="page"><Loading /></div>;
  const { run, project, events } = detail;
  const running = run.status === "running";
  const count = (pred: (e: RunEvent) => boolean) => events.filter(pred).length;
  const last = [...events].reverse().find((e) => !["summary", "output"].includes(e.kind));
  const quietFor = Math.round((Date.now() - lastAt) / 1000);
  const learner = run.agentId === "learning";
  const findings = events.filter((e) => e.kind === "finding");
  const plan = detail.plan;
  // A plan's steps not started yet: waiting while one runs, else not run because the plan stopped early
  const waiting = plan ? plan.steps.slice(detail.group.length) : [];
  // Between two steps no run is going, but the plan still is
  const groupRunning = detail.group.some((r) => r.status === "running") || !!plan?.running;

  const stop = async () => {
    setStopping(true);
    try {
      const r = await api.stopRun(run.id);
      setDetail({ ...detail, run: r });
      reloadProjects();
    } catch (e) {
      toast((e as Error).message, "fail");
    } finally {
      setStopping(false);
    }
  };

  return (
    <div className="page page-run">
      <PageHeader
        title={<><button className="icon-btn" onClick={() => navigate(`/p/${project.id}`)} aria-label="Back to the client"><ArrowLeft size={16} /></button> {project.name} <RunStatusBadge status={run.status} /></>}
        subtitle={learner
          ? <>{plan && `Line ${plan.name} · `}{detail.group.length > 1 && "Site analyst · "}{run.visits} visits, up to {run.actions} actions each · {run.headless ? "hidden browser" : "visible browser"}{run.allowForms ? " · forms on" : ""} · {duration(run.startedAt, run.endedAt)}</>
          : <>{plan && `Line ${plan.name} · `}{role(run.agentId).title} · {duration(run.startedAt, run.endedAt)}</>}
        actions={running ? <Button kind="danger" onClick={stop} busy={stopping}><Square size={13} /> Stop</Button> :
          learner ? <Button onClick={() => navigate(`/p/${project.id}`)}>See what the analyst learned</Button> :
          <Button onClick={() => navigate(`/p/${project.id}?tab=findings`)}>See the bug tickets</Button>}
      />
      {(detail.group.length > 1 || waiting.length > 0) && (
        <div className="lanes" role="tablist" aria-label={plan ? "Stations of the line" : "Staff on this job"}>
          {detail.group.map((r, n) => (
            <button key={r.id} role="tab" aria-selected={r.id === run.id} className={`lane${r.id === run.id ? " on" : ""}`} onClick={() => navigate(`/runs/${r.id}`)}>
              {plan ? <span className="plan-step-no">{n + 1}</span> : <Bot size={14} />} {role(r.agentId).title} <RunStatusBadge status={r.status} />
            </button>
          ))}
          {waiting.map((step, n) => (
            <span key={n} className="lane waiting">
              <span className="plan-step-no">{detail.group.length + n + 1}</span> {role(step.agent || "learning").title} <span className="badge badge-muted">{groupRunning ? "Waiting in line" : "Didn't start"}</span>
            </span>
          ))}
        </div>
      )}
      {running ? (
        <div className="now">
          <span className="now-dot" />
          <span className="grow selectable">{nowDoing(last)}</span>
          {quietFor >= 5 && <span className="muted small">{quietFor}s{last?.kind === "flow_result" || last?.kind === "page_understood" ? ", likely waiting for the model" : ""}</span>}
        </div>
      ) : (
        <div className={`banner banner-${run.status === "completed" ? "pass" : run.status === "failed" ? "fail" : "info"} selectable`}>{run.summary || run.status}</div>
      )}
      {learner ? <div className="stats">
        <Stat label="Visit" value={`${count((e) => e.kind === "visit")} / ${run.visits}`} />
        <Stat label="Pages read" value={count((e) => e.kind === "page_understood")} />
        <Stat label="Flows tried" value={count((e) => e.kind === "flow_started")} />
        <Stat label="Worked" value={count((e) => e.verdict === "worked" && e.kind === "flow_result")} tone="pass" />
        <Stat label="Did not work" value={count((e) => e.verdict === "did_not_work" && e.kind === "flow_result")} tone="fail" />
        <Stat label="Refused" hint="Actions the safety rules refused, like paying or deleting" value={count((e) => e.kind === "refused")} tone="warn" />
        <Stat label="Rules learned" value={count((e) => e.kind === "understood" && !!e.rule)} />
        {findings.length > 0 && <Stat label="Tickets filed" value={findings.length} tone="fail" />}
      </div> : <div className="stats">
        <Stat label="Pages checked" value={count((e) => e.kind === "page_understood")} />
        <Stat label="Tickets filed" value={findings.length} tone={findings.length ? "fail" : undefined} />
        <Stat label="High" value={findings.filter((e) => e.severity === "high").length} tone="fail" />
        <Stat label="Medium" value={findings.filter((e) => e.severity === "medium" || !e.severity).length} tone="warn" />
        <Stat label="Low" value={findings.filter((e) => e.severity === "low").length} />
      </div>}
      <Tabs tabs={[{ id: "timeline", label: "What happened" }, { id: "output", label: "Raw output", count: detail.lines.length }]} value={tab} onChange={setTab} />
      <div className="run-scroll" ref={listRef} onScroll={(e) => {
        const el = e.currentTarget;
        follow.current = el.scrollHeight - el.scrollTop - el.clientHeight < 60;
      }}>
        {tab === "timeline" ? (
          items.length === 0 ? <p className="muted pad">{running ? "Waiting for the first word from the team." : "Nothing was recorded."}</p> : (
            <ul className="timeline">
              {items.map((item, n) => item.kind === "flow" ? <FlowRow key={n} item={item} />
                : item.event.kind === "approval_needed" ? <ApprovalRow key={n} e={item.event} projectId={detail.project.id} answered={answeredIds.has(item.event.id ?? "")} />
                : <EventRow key={n} e={item.event} />)}
            </ul>
          )
        ) : (
          <pre className="raw selectable">{detail.lines.join("\n")}</pre>
        )}
      </div>
    </div>
  );
}
