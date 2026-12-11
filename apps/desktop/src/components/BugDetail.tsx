// What a bug's window adds to its card: the steps of the flow that broke, and Retest, Copy as issue and Open the page.

import { useState } from "react";
import { useNavigate } from "react-router";
import { api } from "../api/client";
import { openExternal } from "../screens/util";
import type { Finding } from "../api/types";
import { Copy, ExternalLink, RefreshCw, Send } from "../icons";
import { useApp } from "./Shell";
import { Button, useLoad } from "./ui";

/** The bug as a GitHub or Jira issue, in Markdown: what, where, how to see it, and the evidence. */
export function asIssue(f: Finding, project: { name: string; url: string } | undefined, steps: string[], filedBy: string): string {
  const page = project && f.page ? new URL(f.page, project.url).href : f.page;
  return [
    `## ${f.title}`,
    "",
    `**Severity:** ${f.severity} · **Kind:** ${f.kind} · **Found by:** ${filedBy} (ntests)${project ? ` · **Site:** ${project.name}` : ""}`,
    page ? `**Page:** ${page}` : "",
    "",
    steps.length ? "### Steps to reproduce\n" + steps.map((s, i) => `${i + 1}. ${s}`).join("\n") + "\n" : "",
    f.nextStep ? `### To confirm\n${f.nextStep}\n` : "",
    f.evidence ? "### Evidence\n```\n" + f.evidence + "\n```" : "",
    f.note ? `\n### Note\n${f.note}` : "",
  ].filter((l, i, all) => l !== "" || all[i - 1] !== "").join("\n").trim() + "\n";
}

/** The flow's steps, Retest (the agent that filed it tries that flow again), Copy as issue and Open the page. */
export function BugDetail({ finding, projectId, filedBy, agentId }: { finding: Finding; projectId: string; filedBy: string; agentId: string }) {
  const { projects, toast } = useApp();
  const navigate = useNavigate();
  const project = projects.find((p) => p.project.id === projectId)?.project;
  const u = useLoad(() => api.understanding(projectId), [projectId]);
  const flow = u.data?.flows.find((f) => f.id === finding.flow);
  const steps = flow?.steps ?? [];
  const [busy, setBusy] = useState(false);
  const tracker = useLoad(() => api.issueTracker(projectId), [projectId]);
  const sent = tracker.data?.sent[finding.id];
  const where = tracker.data?.kind === "github" ? `GitHub (${tracker.data.repo})` : tracker.data?.kind === "jira" ? `Jira (${tracker.data.projectKey})` : "";
  const [sending, setSending] = useState<"ask" | "busy">();
  const send = async () => {
    setSending("busy");
    try {
      const issue = await api.sendIssue(projectId, finding.id, finding.title, asIssue(finding, project, steps, filedBy), finding.severity);
      toast(`Sent to ${where} as ${issue.key}`, "pass");
      tracker.reload();
    } catch (e) {
      toast((e as Error).message, "fail");
    } finally {
      setSending(undefined);
    }
  };
  const retest = async () => {
    if (!project) return;
    setBusy(true);
    try {
      const run = await api.startRun(projectId, {
        visits: 1, actions: 30, headless: true, allowForms: project.allowForms, vision: false, agent: agentId === "learning" ? "" : agentId,
        focus: `Retest this bug and say whether it is still there: "${finding.title}" on ${finding.page || "the site"}.${steps.length ? ` Steps: ${steps.join("; ")}.` : ""} To confirm: ${finding.nextStep}`,
      });
      navigate(`/runs/${run.id}`);
    } catch (e) {
      toast((e as Error).message, "fail");
    } finally {
      setBusy(false);
    }
  };
  const copy = () => navigator.clipboard.writeText(asIssue(finding, project, steps, filedBy)).then(() => toast("Copied as an issue: paste it into GitHub or Jira", "pass"));
  return (
    <div className="bug-detail">
      {flow && (
        <section>
          <div className="label">How it broke{flow.lastRun ? `, visit ${flow.lastRun}` : ""}</div>
          <p className="small"><strong>{flow.goal}</strong> <span className="muted">· {flow.lastResult || "no result written"}</span></p>
          {steps.length > 0 && <ol className="steps-replay selectable">{steps.map((s, i) => <li key={i}>{s}</li>)}</ol>}
          {flow.history.length > 1 && (
            <p className="small muted">Results by visit: {flow.history.map(([v, r]) => `${v} ${r === "worked" ? "✓" : r === "did_not_work" ? "✗" : "?"}`).join(" · ")}</p>
          )}
        </section>
      )}
      <div className="toolbar">
        <Button onClick={retest} busy={busy} disabled={!project}><RefreshCw size={14} /> Retest</Button>
        <Button onClick={copy}><Copy size={14} /> Copy as issue</Button>
        {sent ? <Button onClick={() => openExternal(sent.url)}><ExternalLink size={14} /> Open {sent.key} in {tracker.data?.kind === "github" ? "GitHub" : "Jira"}</Button>
          : where && tracker.data?.hasToken ? <Button onClick={() => setSending("ask")} busy={sending === "busy"}><Send size={14} /> Send to {tracker.data.kind === "github" ? "GitHub" : "Jira"}</Button>
          : <Button kind="ghost" onClick={() => navigate(`/p/${projectId}?tab=data`)}><Send size={14} /> Set up GitHub or Jira</Button>}
        {project && finding.page && <Button kind="ghost" onClick={() => openExternal(new URL(finding.page, project.url).href)}><ExternalLink size={14} /> Open the page</Button>}
      </div>
      {sending === "ask" && (
        <div className="confirm-row">
          <span className="small grow">Create an issue in {where} titled <strong>{finding.title}</strong>, with the steps and evidence above? Anyone with access to it will see it.</span>
          <Button kind="ghost" small onClick={() => setSending(undefined)}>Cancel</Button>
          <Button kind="primary" small onClick={send}><Send size={13} /> Send</Button>
        </div>
      )}
    </div>
  );
}
