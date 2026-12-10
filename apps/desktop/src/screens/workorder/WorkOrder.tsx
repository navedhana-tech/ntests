import { useEffect, useMemo, useRef, useState } from "react";
import { useNavigate, useParams } from "react-router";
import { ArrowLeft, Play, Square, Users } from "lucide-react";
import { api, onRunUpdate } from "../../api/client";
import type { RunDetail, RunEvent } from "../../api/types";
import { PageHeader, useApp } from "../../components/Shell";
import { RoleBadge } from "../../components/staff";
import { Button, ErrorBox, Loading, RunStatusBadge, Stat, Tabs, duration } from "../../components/ui";
import { useRole } from "../../components/staff";
import { nowDoing, thread } from "./say";
import { Thread, together, type Said } from "./Thread";
import { AgentScreen, Composer } from "./Talk";

const QUIET = ["output", "summary", "artifact", "hint"];

/**
 * A work order: one staff member's job on a client, read as their conversation with you. A job of several (started
 * together, or a line's stations) has a tab per staff member and one for everyone.
 */
export function WorkOrder() {
  const { runId = "" } = useParams();
  const navigate = useNavigate();
  const { reloadProjects, toast } = useApp();
  const role = useRole();
  const [detail, setDetail] = useState<RunDetail>();
  const [error, setError] = useState("");
  const [tab, setTab] = useState<"thread" | "raw">("thread");
  const [everyone, setEveryone] = useState(false);
  const [others, setOthers] = useState<Record<string, RunEvent[]>>();
  const [stopping, setStopping] = useState(false);
  const [lastAt, setLastAt] = useState(Date.now());
  const [, tick] = useState(0);
  const listRef = useRef<HTMLDivElement>(null);
  const follow = useRef(true);
  const othersRef = useRef(others);
  othersRef.current = others;

  // The group this run is in, so the tabs can follow the runs started with it, like a line's next station
  const groupId = useRef("");
  useEffect(() => {
    let alive = true;
    setEveryone(false);
    setOthers(undefined);
    const refreshGroup = () => api.getRun(runId).then((d) => alive && setDetail((old) => old && { ...old, group: d.group, plan: d.plan })).catch(() => {});
    // Lines that arrive while the log loads are kept, then joined to it without repeating those the log already has
    let pending: { line: string; event: RunEvent | null }[] | null = [];
    const stop = onRunUpdate((u) => {
      if (u.type === "Line" && u.runId === runId) {
        setLastAt(Date.now());
        if (pending) pending.push({ line: u.line, event: u.event });
        else setDetail((d) => d && { ...d, lines: [...d.lines, u.line], events: u.event ? [...d.events, u.event] : d.events });
      } else if (u.type === "Line" && u.event && othersRef.current?.[u.runId]) {
        // What the others on the job say, while the combined view shows them
        const event = u.event;
        setOthers((o) => o && { ...o, [u.runId]: [...(o[u.runId] ?? []), event] });
      } else if (u.type === "Ended") {
        setDetail((d) => d && { ...d, run: u.run.id === runId ? u.run : d.run, group: d.group.map((r) => (r.id === u.run.id ? u.run : r)) });
        // A line starts its next station as one ends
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

  // The others' threads, fetched when the combined view opens, and again as a line's next station starts
  const groupIds = detail?.group.map((r) => r.id).join(",") ?? "";
  useEffect(() => {
    if (!everyone || !detail) return;
    let alive = true;
    const missing = detail.group.filter((r) => r.id !== runId && !othersRef.current?.[r.id]);
    Promise.all(missing.map((r) => api.getRun(r.id).then((d) => [r.id, d.events] as const)))
      .then((got) => alive && setOthers((o) => ({ ...(o ?? {}), ...Object.fromEntries(got) })))
      .catch((e) => toast((e as Error).message, "fail"));
    return () => {
      alive = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [everyone, groupIds, runId]);

  const said: Said[] = useMemo(() => {
    if (!detail) return [];
    if (!everyone) return thread(detail.events).map((message) => ({ message, agent: detail.run.agentId }));
    return together(detail.group.map((r) => ({ agent: r.agentId, messages: thread(r.id === runId ? detail.events : others?.[r.id] ?? []) })));
  }, [detail, everyone, others, runId]);
  const answeredIds = useMemo(() => {
    const all = [...(detail?.events ?? []), ...Object.values(others ?? {}).flat()];
    return new Set(all.filter((e) => e.kind === "approval_answered").map((e) => e.id ?? ""));
  }, [detail?.events, others]);

  useEffect(() => {
    if (follow.current && listRef.current) listRef.current.scrollTop = listRef.current.scrollHeight;
  }, [said.length, detail?.lines.length, tab]);

  if (error) return <div className="page"><ErrorBox message={error} /></div>;
  if (!detail) return <div className="page"><Loading /></div>;
  const { run, project, events, plan } = detail;
  const running = run.status === "running";
  const count = (pred: (e: RunEvent) => boolean) => events.filter(pred).length;
  const last = [...events].reverse().find((e) => !QUIET.includes(e.kind));
  const quietFor = Math.round((Date.now() - lastAt) / 1000);
  const learner = run.agentId === "learning";
  const findings = events.filter((e) => e.kind === "finding");
  const asking = events.some((e) => e.kind === "approval_needed" && !answeredIds.has(e.id ?? ""));
  // A line's stations not started yet: waiting while one works, else not started because the line stopped early
  const waiting = plan ? plan.steps.slice(detail.group.length) : [];
  const groupRunning = detail.group.some((r) => r.status === "running") || !!plan?.running;
  const job = detail.group.length > 1 || waiting.length > 0;
  const me = role(run.agentId);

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
  // A run that ended early carries on as a new work order: a tester from its unfinished cases, the analyst with its visits left
  const resumable = ["stopped", "interrupted", "failed"].includes(run.status);
  const resume = async () => {
    setStopping(true);
    try {
      const r = await api.resumeRun(run.id);
      reloadProjects();
      navigate(`/runs/${r.id}`);
    } catch (e) {
      toast((e as Error).message, "fail");
    } finally {
      setStopping(false);
    }
  };
  const openTickets = () => navigate(`/p/${project.id}?tab=tickets`);
  const typing = running && !everyone ? {
    agent: run.agentId,
    text: asking ? "Waiting for your OK above" : nowDoing(last),
    quiet: quietFor >= 60 ? `quiet for ${quietFor}s, may be stuck` : quietFor >= 5 ? `${quietFor}s${last?.kind === "flow_result" || last?.kind === "page_understood" ? ", likely waiting for the model" : ""}` : "",
  } : undefined;

  return (
    <div className="page page-run">
      <PageHeader
        title={<><button className="icon-btn" onClick={() => navigate(`/p/${project.id}`)} aria-label="Back to the client"><ArrowLeft size={16} /></button> {project.name} <RunStatusBadge status={run.status} /></>}
        subtitle={<>{plan ? `Line ${plan.name}` : job ? "Job" : "Work order"} · {me.title} · started {new Date(run.startedAt).toLocaleString()} · {duration(run.startedAt, run.endedAt)}</>}
        actions={running ? <Button kind="danger" onClick={stop} busy={stopping}><Square size={13} /> Stop {me.title}</Button> :
          resumable ? <Button onClick={resume} busy={stopping}><Play size={13} /> Resume where it stopped</Button> :
          learner ? <Button onClick={() => navigate(`/p/${project.id}`)}>See what the analyst learned</Button> :
          <Button onClick={openTickets}>See the bug tickets</Button>}
      />
      {job && (
        <div className="lanes" role="tablist" aria-label={plan ? "Stations of the line" : "Staff on this job"}>
          <button role="tab" aria-selected={everyone} className={`lane${everyone ? " on" : ""}`} onClick={() => { setEveryone(true); setTab("thread"); }}>
            <Users size={14} /> Everyone
          </button>
          {detail.group.map((r, n) => (
            <button key={r.id} role="tab" aria-selected={!everyone && r.id === run.id} className={`lane${!everyone && r.id === run.id ? " on" : ""}`}
              onClick={() => (r.id === run.id ? setEveryone(false) : navigate(`/runs/${r.id}`))}>
              {plan && <span className="plan-step-no">{n + 1}</span>} <RoleBadge role={role(r.agentId)} small /> <RunStatusBadge status={r.status} />
            </button>
          ))}
          {waiting.map((step, n) => (
            <span key={n} className="lane waiting">
              <span className="plan-step-no">{detail.group.length + n + 1}</span> <RoleBadge role={role(step.agent || "learning")} small />
              <span className="badge badge-muted">{groupRunning ? "Waiting in line" : "Didn't start"}</span>
            </span>
          ))}
        </div>
      )}
      <div className="workorder">
        <section className="wo-main">
          <Tabs tabs={[{ id: "thread", label: everyone ? "Everyone on the job" : `Conversation with the ${me.title}` }, { id: "raw", label: "Raw log", count: detail.lines.length }]} value={tab} onChange={setTab} />
          <div className="run-scroll" ref={listRef} onScroll={(e) => {
            const el = e.currentTarget;
            follow.current = el.scrollHeight - el.scrollTop - el.clientHeight < 60;
          }}>
            {tab === "thread" ? (
              said.length === 0 && !typing ? <p className="muted pad">{running ? "Waiting for the first word from the team." : "Nothing was recorded."}</p> :
                <Thread said={said} role={role} projectId={project.id} answeredIds={answeredIds} onOpenTickets={openTickets} typing={typing} />
            ) : (
              <pre className="raw selectable">{detail.lines.join("\n")}</pre>
            )}
          </div>
          {running && !everyone && tab === "thread" && <Composer runId={run.id} title={me.title} onError={(m) => toast(m, "fail")} onSent={() => (follow.current = true)} />}
        </section>
        <aside className="wo-side">
          {!running && <div className={`banner banner-${run.status === "completed" ? "pass" : run.status === "failed" ? "fail" : "info"} selectable`}>{run.summary || run.status}</div>}
          <AgentScreen runId={run.id} events={events} running={running} />
          <div className="card wo-brief">
            <h3>The brief</h3>
            <dl>
              <dt>Client</dt><dd className="truncate">{project.name}</dd>
              <dt>Address</dt><dd className="mono small truncate" title={project.url}>{project.url}</dd>
              {learner && <><dt>Visits</dt><dd>{run.visits}, up to {run.actions} actions each</dd></>}
              <dt>Browser</dt><dd>{run.headless ? "Hidden" : "Visible"}</dd>
              <dt>Forms</dt><dd>{run.allowForms ? "May send, with test data" : "Fills, never sends"}</dd>
              {plan && <><dt>Line</dt><dd>{plan.name}, station {detail.group.findIndex((r) => r.id === run.id) + 1} of {plan.steps.length}</dd></>}
            </dl>
          </div>
          <div className="card">
            <h3>Progress</h3>
            <div className="wo-stats">
              {learner ? <>
                <Stat label="Visit" value={`${count((e) => e.kind === "visit")} / ${run.visits}`} />
                <Stat label="Pages read" value={count((e) => e.kind === "page_understood")} />
                <Stat label="Flows tried" value={count((e) => e.kind === "flow_started")} />
                <Stat label="Worked" value={count((e) => e.verdict === "worked" && e.kind === "flow_result")} tone="pass" />
                <Stat label="Didn't work" value={count((e) => e.verdict === "did_not_work" && e.kind === "flow_result")} tone="fail" />
                <Stat label="Held back" hint="Actions the safety rules refused, like paying or deleting" value={count((e) => e.kind === "refused")} tone="warn" />
                <Stat label="Rules learned" value={count((e) => e.kind === "understood" && !!e.rule)} />
                <Stat label="Tickets filed" value={findings.length} tone={findings.length ? "fail" : undefined} />
              </> : <>
                <Stat label="Pages checked" value={count((e) => e.kind === "page_understood")} />
                <Stat label="Tickets filed" value={findings.length} tone={findings.length ? "fail" : undefined} />
                <Stat label="High" value={findings.filter((e) => e.severity === "high").length} tone="fail" />
                <Stat label="Medium" value={findings.filter((e) => e.severity === "medium" || !e.severity).length} tone="warn" />
                <Stat label="Low" value={findings.filter((e) => e.severity === "low").length} />
              </>}
            </div>
          </div>
        </aside>
      </div>
    </div>
  );
}
