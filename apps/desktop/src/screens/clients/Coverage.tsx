import type { ReactNode } from "react";
import { FileCode, Play, Wrench } from "lucide-react";
import type { Finding, ProjectSummary, Run, Understanding } from "../../api/types";
import { RoleBadge } from "../../components/staff";
import { Badge, Button, timeAgo } from "../../components/ui";
import { OPEN_ROLES, roleOf } from "../../words";

type Level = "none" | "some" | "good" | "problems";
const LEVEL: Record<Level, { label: string; tone: string }> = {
  none: { label: "Not covered", tone: "muted" },
  some: { label: "Started", tone: "info" },
  good: { label: "Covered", tone: "pass" },
  problems: { label: "Problems found", tone: "fail" },
};

function Cell({ title, who, level, problems, children, empty, action }: {
  title: string;
  /** The staff member who does it, or the open role that would */
  who: ReactNode;
  level: Level;
  problems?: number;
  children?: ReactNode;
  /** What's missing and who could fill it, when nothing is done */
  empty: ReactNode;
  action?: ReactNode;
}) {
  const l = LEVEL[level];
  return (
    <section className={`card coverage-cell coverage-${level}`} aria-label={`${title}: ${l.label}`}>
      <div className="card-title-row">
        <h3>{title}</h3>
        <Badge tone={l.tone}>{level === "problems" && problems ? `${problems} problem${problems === 1 ? "" : "s"}` : l.label}</Badge>
      </div>
      <div className="coverage-who">{who}</div>
      {level === "none" ? <p className="small muted">{empty}</p> : <div className="coverage-body">{children}</div>}
      {action && <div>{action}</div>}
    </section>
  );
}

function Open({ title }: { title: string }) {
  const role = OPEN_ROLES.find((r) => r.title === title);
  return <span className="small muted">Done by the Site analyst's page checks · <span title={role?.would}>{title}: open role</span></span>;
}

const lastOf = (runs: Run[]) => runs.reduce<Run | undefined>((a, b) => (!a || b.startedAt > a.startedAt ? b : a), undefined);

/**
 * What the team has covered on this client, by kind of testing: what is done, what was found, and for what is missing,
 * who could do it.
 */
export function Coverage({ u, runs, tickets, onStart, onTests, testsBusy }: {
  u: Understanding | null | undefined;
  runs: Run[];
  tickets: Finding[];
  onStart: () => void;
  onTests: (repair: boolean) => void;
  testsBusy: string;
}) {
  const o = u?.overview;
  const open = (kind: string) => tickets.filter((t) => t.kind === kind && t.status === "open").length;
  const tried = u?.flows.filter((f) => f.timesDone > 0) ?? [];
  const testerRuns = runs.filter((r) => r.agentId === "functional");
  const automation = runs.filter((r) => r.agentId === "playwright");
  const quality = u?.quality ?? [];
  const failingA11y = quality.filter((q) => q.issues.length > 0);
  const slow = quality.filter((q) => q.slow.length > 0);
  const compared = quality.filter((q) => q.looksChanged !== null);
  const flowProblems = (o?.flowsBroken ?? 0) + open("broken_flow") + open("regression");
  const lastTest = lastOf(testerRuns);
  const lastAuto = lastOf(automation);

  return (
    <div className="coverage-grid">
      <Cell title="Discovery" who={<RoleBadge role={roleOf("learning")} small />}
        level={!o || (o.pages === 0 && o.visits === 0) ? "none" : o.flowsUntried === 0 && o.visits > 1 ? "good" : "some"}
        empty="Nobody has mapped the site yet: give the Site analyst a work order."
        action={!o?.pages && !o?.visits ? <Button small kind="primary" onClick={onStart}><Play size={13} /> New work order</Button> : undefined}>
        {o && <>
          <p><strong>{o.pages}</strong> kinds of page mapped{o.visits > 0 && <> over <strong>{o.visits}</strong> visit{o.visits === 1 ? "" : "s"}</>}</p>
          <p className="small muted">{u?.flows.length ?? 0} flows found, {o.flowsUntried} not tried yet · {u?.journeys.length ?? 0} journeys · {o.rules.length} rules learned</p>
        </>}
      </Cell>
      <Cell title="Functional" who={<><RoleBadge role={roleOf("functional")} small /> <span className="small muted">and the Site analyst's tries</span></>}
        level={tried.length === 0 ? "none" : flowProblems > 0 ? "problems" : testerRuns.length ? "good" : "some"} problems={flowProblems}
        empty="No flow tried yet. The Site analyst tries what each page offers; the Functional tester then runs what worked as test cases.">
        <p><strong>{o?.flowsWorked ?? 0}</strong> of <strong>{tried.length}</strong> flows tried work{o?.flowsBroken ? <>, <span className="tone-fail">{o.flowsBroken} didn't</span></> : ""}{o?.flowsUnclear ? `, ${o.flowsUnclear} unclear` : ""}</p>
        <p className="small muted">{lastTest ? `Functional tester: ${testerRuns.length} work order${testerRuns.length === 1 ? "" : "s"}, last ${timeAgo(lastTest.startedAt)}${lastTest.summary ? `: ${lastTest.summary}` : ""}` : "The Functional tester hasn't run them as test cases yet."}</p>
      </Cell>
      <Cell title="Automation" who={<RoleBadge role={roleOf("playwright")} small />}
        level={automation.length === 0 ? "none" : lastAuto?.status === "failed" ? "problems" : "good"}
        empty={<>No automation yet: ask the Automation engineer to write the flows that work as Playwright tests.</>}
        action={o?.pages ? (
          <span className="badges">
            <Button small onClick={() => onTests(false)} busy={testsBusy === "export"} disabled={!!testsBusy}><FileCode size={13} /> Export tests</Button>
            {automation.length > 0 && <Button small onClick={() => onTests(true)} busy={testsBusy === "repair"} disabled={!!testsBusy}><Wrench size={13} /> Repair tests</Button>}
          </span>
        ) : undefined}>
        {lastAuto && <p className="small">{automation.length} work order{automation.length === 1 ? "" : "s"}, last {timeAgo(lastAuto.startedAt)}{lastAuto.summary ? `: ${lastAuto.summary}` : ""}</p>}
      </Cell>
      <Cell title="Accessibility" who={<Open title="Accessibility auditor" />}
        level={quality.length === 0 ? "none" : failingA11y.length || open("accessibility") ? "problems" : "good"} problems={failingA11y.length || open("accessibility")}
        empty="No page checked yet. The Site analyst checks accessibility on each page they read.">
        <p><strong>{quality.length}</strong> kinds of page checked, <strong>{failingA11y.length}</strong> with problems</p>
        {failingA11y.length > 0 && <p className="small muted selectable">Most common: {topRule(failingA11y)}</p>}
      </Cell>
      <Cell title="Speed" who={<Open title="Performance analyst" />}
        level={quality.length === 0 ? "none" : slow.length || open("slow_page") ? "problems" : "good"} problems={slow.length || open("slow_page")}
        empty="No page timed yet. The Site analyst measures load speed on each page they read.">
        <p><strong>{quality.length}</strong> kinds of page timed, <strong>{slow.length}</strong> slower than Google's "poor" line</p>
        {slow.length > 0 && <p className="small muted selectable">{slow.slice(0, 3).map((q) => `${q.page}: ${q.slow.join(", ")}`).join(" · ")}</p>}
      </Cell>
      <Cell title="Visual" who={<Open title="Visual reviewer" />}
        level={compared.length === 0 ? "none" : open("looks_different") ? "problems" : "good"} problems={open("looks_different")}
        empty="No look compared yet. From the second visit, the Site analyst compares each page with how it looked before.">
        <p><strong>{compared.length}</strong> kinds of page compared with the visit before{open("looks_different") ? <>, <span className="tone-fail">{open("looks_different")} look different</span></> : ""}</p>
      </Cell>
    </div>
  );
}

function topRule(pages: Understanding["quality"]): string {
  const count = new Map<string, number>();
  for (const p of pages) for (const i of p.issues) count.set(i.rule, (count.get(i.rule) ?? 0) + i.count);
  return [...count.entries()].sort((a, b) => b[1] - a[1]).slice(0, 3).map(([rule, n]) => `${rule} (${n})`).join(", ");
}

/** A client's coverage in one line, for its card: discovery, functional, automation. */
export function CoverageStrip({ summary, runs }: { summary: ProjectSummary; runs: Run[] }) {
  const o = summary.overview;
  const mine = runs.filter((r) => r.projectId === summary.project.id);
  const tried = o ? o.flowsWorked + o.flowsBroken + o.flowsUnclear : 0;
  const parts: { name: string; level: Level; says: string }[] = [
    { name: "Discovery", level: !o?.pages ? "none" : o.visits > 1 ? "good" : "some", says: o?.pages ? `${o.pages} pages mapped${o.visits ? ` over ${o.visits} visits` : ""}` : "Not mapped yet" },
    { name: "Functional", level: !tried ? "none" : o?.flowsBroken ? "problems" : mine.some((r) => r.agentId === "functional") ? "good" : "some", says: tried ? `${o?.flowsWorked} of ${tried} flows work` : "No flow tried yet" },
    { name: "Automation", level: mine.some((r) => r.agentId === "playwright") ? "good" : "none", says: mine.some((r) => r.agentId === "playwright") ? "Playwright tests written" : "No automation yet" },
  ];
  return (
    <div className="coverage-strip" role="list" aria-label="Coverage">
      {parts.map((p) => (
        <span key={p.name} role="listitem" className={`strip-part strip-${LEVEL[p.level].tone}`} title={`${p.name}: ${p.says}`}>
          <span className="strip-bar" aria-hidden="true" />
          <span className="small">{p.name}</span>
          <span className="visually-hidden">: {p.says}</span>
        </span>
      ))}
    </div>
  );
}
