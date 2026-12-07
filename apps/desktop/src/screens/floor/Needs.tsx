import { useState, type ReactNode } from "react";
import { useNavigate } from "react-router";
import { Bug, CheckCheck, ShieldAlert, Wrench, XCircle } from "lucide-react";
import { useApp } from "../../components/Shell";
import { useRole } from "../../components/staff";
import { Button } from "../../components/ui";
import { roleOf } from "../../words";
import type { Need } from "./live";

/** A risky action waiting on you, answered here as in the work order. */
function AskRow({ need }: { need: Extract<Need, { kind: "ask" }> }) {
  const { live, toast, projects } = useApp();
  const navigate = useNavigate();
  const role = useRole();
  const [busy, setBusy] = useState(false);
  const client = projects.find((p) => p.project.id === need.run.projectId)?.project.name ?? "a client";
  const answer = async (allowed: boolean) => {
    setBusy(true);
    try {
      await live.answer(need.run, need.event.id ?? "", allowed);
      toast(`You ${allowed ? "allowed" : "refused"} it. ${role(need.run.agentId).title} is told.`, "pass");
    } catch (e) {
      toast((e as Error).message, "fail");
      setBusy(false);
    }
  };
  return (
    <li className="need need-ask" role="alert">
      <ShieldAlert size={16} className="tone-warn" />
      <div className="grow need-text">
        <button className="link-btn" onClick={() => navigate(`/runs/${need.run.id}`)}>{role(need.run.agentId).title} on {client}</button> asks:{" "}
        <span className="selectable">{need.event.text.replace(/^May the agent /, "May I ")}</span>
        <div className="small muted">No answer in time means no.</div>
      </div>
      <div className="need-actions">
        <Button small kind="primary" busy={busy} onClick={() => answer(true)}>Allow</Button>
        <Button small busy={busy} onClick={() => answer(false)}>Refuse</Button>
      </div>
    </li>
  );
}

export function NeedRow({ need }: { need: Need }) {
  const { projects } = useApp();
  const navigate = useNavigate();
  const role = useRole();
  const client = (id: string) => projects.find((p) => p.project.id === id)?.project.name ?? "a removed client";
  const row = (icon: ReactNode, text: ReactNode, action: string, to: string, tone = "") => (
    <li className={`need${tone ? ` need-${tone}` : ""}`}>
      {icon}
      <div className="grow need-text">{text}</div>
      <div className="need-actions"><Button small onClick={() => navigate(to)}>{action}</Button></div>
    </li>
  );
  switch (need.kind) {
    case "ask": return <AskRow need={need} />;
    case "regression": return row(<XCircle size={16} className="tone-fail" />,
      <>Regression on <strong>{client(need.projectId)}</strong>: <span className="selectable">"{need.finding.title.replace(/^Worked before, broken now:\s*/i, "")}"</span> broke{need.finding.agent && <span className="muted"> · found by the {role(need.finding.agent).title}</span>}</>,
      "Open ticket", `/p/${need.projectId}?tab=findings`, "fail");
    case "tickets": return row(<Bug size={16} className="tone-info" />,
      <>{need.count} new bug ticket{need.count === 1 ? "" : "s"} on <strong>{client(need.projectId)}</strong></>,
      "Review", `/p/${need.projectId}?tab=findings`);
    case "all_tickets": return row(<Bug size={16} className="tone-info" />,
      <>{need.count} new bug ticket{need.count === 1 ? "" : "s"} on {need.clients} clients</>, "See which", "/inbox");
    case "failed": return row(<XCircle size={16} className="tone-fail" />,
      <>The {role(need.run.agentId).title}'s work order on <strong>{client(need.run.projectId)}</strong> failed{need.run.summary && <>: <span className="selectable">{need.run.summary}</span></>}</>,
      "Open", `/runs/${need.run.id}`, "fail");
    case "cant_work": {
      const check = need.agent.checks.find((c) => !c.ok);
      return row(<Wrench size={16} className="tone-fail" />,
        <>The {roleOf(need.agent.id, need.agent.name).title} can't work{check ? <>: {check.name.toLowerCase()} <span className="muted">{check.fix || check.detail}</span></> : need.agent.command.length === 0 ? ": their agent.json can't be read" : ""}</>,
        "See Team", "/team", "fail");
    }
  }
}

export function NeedsList({ needs, empty }: { needs: Need[]; empty: string }) {
  if (needs.length === 0) return <p className="needs-empty muted"><CheckCheck size={15} className="tone-pass" /> {empty}</p>;
  return <ul className="needs">{needs.map((n) => <NeedRow key={n.key} need={n} />)}</ul>;
}
