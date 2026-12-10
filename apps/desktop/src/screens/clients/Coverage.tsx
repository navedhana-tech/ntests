import type { ReactNode } from "react";
import { FileCode, Play, Wrench } from "lucide-react";
import type { Finding, ProjectSummary, Run, Understanding } from "../../api/types";
import { RoleBadge } from "../../components/staff";
import { Badge, Button, timeAgo } from "../../components/ui";
import { roleOf } from "../../words";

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

/** A specialist's cell: their work orders on this client, and the tickets they opened. */
function Specialist({ id, title, runs, tickets, onStart, extra, empty }: {
  id: string;
  title: string;
  runs: Run[];
  tickets: Finding[];
  onStart: (agent?: string) => void;
  /** What the Site analyst's own page checks add, when they cover some of it */
  extra?: ReactNode;
  empty: string;
}) {
  const mine = runs.filter((r) => r.agentId === id);
  const open = tickets.filter((t) => t.agent === id && t.status === "open");
  const last = lastOf(mine);
  const level: Level = !mine.length && !extra ? "none" : open.length ? "problems" : mine.length ? "good" : "some";
  return (
    <Cell title={title} who={<RoleBadge role={roleOf(id)} small />} level={level} problems={open.length} empty={empty}
      action={<Button small onClick={() => onStart(id)}><Play size={13} /> {mine.length ? "Check again" : "Give a work order"}</Button>}>
      {last && <p className="small">{last.summary || "Done"} <span className="muted">· {timeAgo(last.startedAt)}</span></p>}
      {open.length > 0 && (
        <ul className="list small">
          {open.slice(0, 3).map((t) => <li key={t.id} className="selectable"><Badge tone={t.severity === "high" ? "fail" : t.severity === "medium" ? "warn" : "muted"}>{t.severity}</Badge> {t.title}</li>)}
          {open.length > 3 && <li className="muted">and {open.length - 3} more in Bug tickets</li>}
        </ul>
      )}
      {extra}
    </Cell>
  );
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
  onStart: (agent?: string) => void;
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
  const flowProblems = (o?.flowsBroken ?? 0) + open("broken_flow") + open("regression") + tickets.filter((t) => t.agent === "functional" && t.status === "open").length;
  const lastTest = lastOf(testerRuns);
  const lastAuto = lastOf(automation);

  return (
    <div className="stack">
      <h2 className="section-title">Does it work</h2>
      <div className="coverage-grid">
      <Cell title="Discovery" who={<RoleBadge role={roleOf("learning")} small />}
        level={!o || (o.pages === 0 && o.visits === 0) ? "none" : o.flowsUntried === 0 && o.visits > 1 ? "good" : "some"}
        empty="Nobody has mapped the site yet: give the Site analyst a work order."
        action={!o?.pages && !o?.visits ? <Button small kind="primary" onClick={() => onStart()}><Play size={13} /> New work order</Button> : undefined}>
        {o && <>
          <p><strong>{o.pages}</strong> kinds of page mapped{o.visits > 0 && <> over <strong>{o.visits}</strong> visit{o.visits === 1 ? "" : "s"}</>}</p>
          <p className="small muted">{u?.flows.length ?? 0} flows found, {o.flowsUntried} not tried yet · {u?.journeys.length ?? 0} journeys · {o.rules.length} rules learned</p>
        </>}
      </Cell>
      <Cell title="Functional" who={<><RoleBadge role={roleOf("functional")} small /> <span className="small muted">and the Site analyst's tries</span></>}
        level={tried.length === 0 && !testerRuns.length ? "none" : flowProblems > 0 ? "problems" : testerRuns.length ? "good" : "some"} problems={flowProblems}
        empty="No flow tried yet. The Site analyst tries what each page offers; the Functional tester then runs what worked as test cases.">
        {tried.length > 0 && <p><strong>{o?.flowsWorked ?? 0}</strong> of <strong>{tried.length}</strong> flows tried work{o?.flowsBroken ? <>, <span className="tone-fail">{o.flowsBroken} didn't</span></> : ""}{o?.flowsUnclear ? `, ${o.flowsUnclear} unclear` : ""}</p>}
        <p className="small muted">{lastTest ? `Functional tester: ${testerRuns.length} work order${testerRuns.length === 1 ? "" : "s"}, last ${timeAgo(lastTest.startedAt)}${lastTest.summary ? `: ${lastTest.summary}` : ""}` : "The Functional tester hasn't run them as test cases yet."}</p>
      </Cell>
      <Specialist id="api" title="API" runs={runs} tickets={tickets} onStart={onStart}
        empty="The server's API isn't tested yet. The API tester checks each endpoint's answers, sign-in, bad input and limits." />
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
      </div>
      <h2 className="section-title">Is it good to use</h2>
      <div className="coverage-grid">
        <Specialist id="accessibility" title="Accessibility" runs={runs} tickets={tickets} onStart={onStart}
          empty="No screen audited yet. The Accessibility auditor checks every known screen against WCAG 2.2 A and AA."
          extra={quality.length > 0 && <p className="small muted">Site analyst's page checks: {quality.length} kinds of page, {failingA11y.length} with problems{failingA11y.length ? ` (most common: ${topRule(failingA11y)})` : ""}</p>} />
        <Specialist id="speed" title="Speed" runs={runs} tickets={tickets} onStart={onStart}
          empty="No screen measured yet. The Performance analyst measures Core Web Vitals on each screen, and a light load on a test site."
          extra={quality.length > 0 && <p className="small muted">Site analyst's page checks: {slow.length} of {quality.length} kinds of page past Google's "poor" line</p>} />
        <Specialist id="visual" title="Visual" runs={runs} tickets={tickets} onStart={onStart}
          empty="No picture compared yet. The Visual reviewer compares each screen at desktop and phone size with its approved picture."
          extra={compared.length > 0 && <p className="small muted">Site analyst: {compared.length} kinds of page compared with the visit before</p>} />
        <Specialist id="security" title="Security" runs={runs} tickets={tickets} onStart={onStart}
          empty="Nothing read for security yet. The Security reviewer reads headers, cookies and what pages give away; probes only when you allow it." />
      </div>
      <h2 className="section-title">Does it work everywhere</h2>
      <div className="coverage-grid">
        <Specialist id="compatibility" title="Browsers" runs={runs} tickets={tickets} onStart={onStart}
          empty="Only tried in Chrome so far. The Compatibility tester repeats what works in Edge, Firefox and Safari." />
        <Specialist id="mobile" title="Phones and tablets" runs={runs} tickets={tickets} onStart={onStart}
          empty="Not looked at on small screens yet. The Mobile web tester uses every screen at phone and tablet size." />
        <Specialist id="localization" title="Languages" runs={runs} tickets={tickets} onStart={onStart}
          empty="Only the first language read so far. The Localization tester compares German, Arabic and Japanese with it." />
      </div>
    </div>
  );
}

function topRule(pages: Understanding["quality"]): string {
  const count = new Map<string, number>();
  for (const p of pages) for (const i of p.issues) count.set(i.rule, (count.get(i.rule) ?? 0) + i.count);
  return [...count.entries()].sort((a, b) => b[1] - a[1]).slice(0, 3).map(([rule, n]) => `${rule} (${n})`).join(", ");
}

/** A client's coverage in one line, for its card: discovery, functional, automation, quality, everywhere. */
export function CoverageStrip({ summary, runs }: { summary: ProjectSummary; runs: Run[] }) {
  const o = summary.overview;
  const mine = runs.filter((r) => r.projectId === summary.project.id);
  const tried = o ? o.flowsWorked + o.flowsBroken + o.flowsUnclear : 0;
  const parts: { name: string; level: Level; says: string }[] = [
    { name: "Discovery", level: !o?.pages ? "none" : o.visits > 1 ? "good" : "some", says: o?.pages ? `${o.pages} pages mapped${o.visits ? ` over ${o.visits} visits` : ""}` : "Not mapped yet" },
    { name: "Functional", level: !tried ? "none" : o?.flowsBroken ? "problems" : mine.some((r) => r.agentId === "functional") ? "good" : "some", says: tried ? `${o?.flowsWorked} of ${tried} flows work` : "No flow tried yet" },
    { name: "Automation", level: mine.some((r) => r.agentId === "playwright") ? "good" : "none", says: mine.some((r) => r.agentId === "playwright") ? "Playwright tests written" : "No automation yet" },
    group("Quality", ["accessibility", "speed", "visual", "security"], "accessibility, speed, look and security"),
    group("Everywhere", ["compatibility", "mobile", "localization"], "other browsers, phones and languages"),
  ];
  function group(name: string, ids: string[], what: string): { name: string; level: Level; says: string } {
    const done = ids.filter((id) => mine.some((r) => r.agentId === id && r.status === "completed")).length;
    return { name, level: done === 0 ? "none" : done === ids.length ? "good" : "some", says: `${done} of ${ids.length} checks done: ${what}` };
  }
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
