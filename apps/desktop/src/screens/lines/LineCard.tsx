import { Fragment } from "react";
import { useNavigate } from "react-router";
import { CalendarClock, ChevronRight, Pencil, Play, Trash2 } from "lucide-react";
import type { Plan, Run, RunOptions } from "../../api/types";
import { useApp } from "../../components/Shell";
import { RoleBadge, StatusLight, useRole } from "../../components/staff";
import { Badge, Button, timeAgo } from "../../components/ui";
import type { StaffState } from "../../words";

const LEARNER = "learning";

/** "daily 02:00" as people say it. */
export function describeSchedule(schedule: string): string {
  const [kind, time] = schedule.split(" ");
  return kind === "hourly" ? "Every hour" : kind === "daily" ? `Every day at ${time}` : kind === "weekdays" ? `Weekdays at ${time}` : "Started by hand";
}

/** A station's options in a few words. */
function options(step: RunOptions): string {
  if ((step.agent || LEARNER) === LEARNER) return `${step.visits} visit${step.visits === 1 ? "" : "s"} × ${step.actions} actions${step.allowForms ? ", sends forms" : ""}`;
  const values = Object.entries(step.values ?? {}).filter(([, v]) => v !== "" && v !== false && v !== null);
  return values.length ? values.map(([k, v]) => (v === true ? k : `${k} ${v}`)).join(", ") : "Default options";
}

/** The line's latest job: one run per station started so far, in order. */
function lastJob(plan: Plan, runs: Run[]): Run[] {
  const mine = runs.filter((r) => r.planId === plan.id);
  if (!mine.length) return [];
  const latest = mine.reduce((a, b) => (a.startedAt > b.startedAt ? a : b));
  return mine.filter((r) => r.groupId === latest.groupId).sort((a, b) => a.startedAt.localeCompare(b.startedAt));
}

function stationState(run: Run | undefined, going: boolean): { state: StaffState; label: string } {
  if (!run) return going ? { state: "waiting_line", label: "Waiting in line" } : { state: "off", label: "Didn't start" };
  switch (run.status) {
    case "running": return { state: "working", label: "Working" };
    case "completed": return { state: "free", label: "Done" };
    case "failed": return { state: "stuck", label: "Failed" };
    default: return { state: "off", label: run.status === "stopped" ? "Stopped" : "Cut off" };
  }
}

/** A line drawn as its stations, in order, each lit by how the latest job went there. */
export function LineCard({ plan, client, busy, confirmDelete, onRun, onEdit, onDelete }: {
  plan: Plan;
  /** The client's name, on the Lines screen that shows every client's */
  client?: string;
  busy?: boolean;
  confirmDelete?: boolean;
  onRun: () => void;
  onEdit?: () => void;
  onDelete?: () => void;
}) {
  const navigate = useNavigate();
  const { live } = useApp();
  const role = useRole();
  const job = lastJob(plan, live.runs ?? []);
  const going = !!plan.running || job.some((r) => r.status === "running");
  return (
    <article className={`card line-card${going ? " line-going" : ""}`}>
      <div className="card-title-row">
        <h3>
          {plan.name}
          {client && <span className="muted"> · {client}</span>}
          {going && <Badge tone="info">Running</Badge>}
        </h3>
        <span className="badges">
          {onEdit && <Button small kind="ghost" onClick={onEdit}><Pencil size={13} /> Edit</Button>}
          {onDelete && <Button small kind={confirmDelete ? "danger" : "ghost"} onClick={onDelete}><Trash2 size={13} /> {confirmDelete ? "Delete?" : "Delete"}</Button>}
          <Button small kind="primary" onClick={onRun} busy={busy} disabled={going}><Play size={13} /> Start now</Button>
        </span>
      </div>
      <p className="small muted line-when">
        <CalendarClock size={13} /> {describeSchedule(plan.schedule)}
        {" · "}{plan.lastStartedAt ? `last started ${timeAgo(plan.lastStartedAt)}` : "not started yet"}
        {plan.stopOnFailure ? " · stops when a station fails" : " · every station works"}
      </p>
      <ol className="stations" aria-label={`Stations of ${plan.name}${job.length ? (going ? ", now" : ", last time") : ""}`}>
        {plan.steps.map((step, n) => {
          const run = job[n];
          const lit = job.length > 0 ? stationState(run, going) : null;
          return (
            <Fragment key={n}>
              {n > 0 && <li className="station-arrow" aria-hidden="true"><ChevronRight size={16} /></li>}
              <li className={`station${lit?.state === "working" ? " station-on" : ""}`}>
                <button className="station-body" disabled={!run} onClick={() => run && navigate(`/runs/${run.id}`)} title={run ? "Open this station's work order" : undefined}>
                  <span className="station-no">{n + 1}</span>
                  <RoleBadge role={role(step.agent || LEARNER)} small />
                  <span className="small muted">{options(step)}</span>
                  {lit && <StatusLight state={lit.state} label={lit.label} />}
                </button>
              </li>
            </Fragment>
          );
        })}
      </ol>
      {job.length > 0 && !going && <span className="small muted">Lights show how the pipeline last went.</span>}
    </article>
  );
}
