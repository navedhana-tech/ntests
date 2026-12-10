import { useEffect } from "react";
import { useNavigate } from "react-router";
import { Trash2 } from "lucide-react";
import { PageHeader, useApp } from "../../components/Shell";
import { Button, timeAgo } from "../../components/ui";
import { NeedsList } from "../floor/Needs";

/** Everything waiting on you, then what happened lately: today's notification centre, as a screen. */
export function Inbox() {
  const { live } = useApp();
  const navigate = useNavigate();
  const { unread, markRead } = live;
  // Opening the Inbox reads what's new, as opening the bell did
  useEffect(() => {
    if (!unread) return;
    const timer = setTimeout(markRead, 1500);
    return () => clearTimeout(timer);
  }, [unread, markRead]);

  return (
    <div className="page">
      <PageHeader title="Inbox" subtitle="What waits on you first, then what happened lately." />
      <section aria-labelledby="waiting">
        <h2 className="section-title" id="waiting">Waiting on you</h2>
        <NeedsList needs={live.needs} empty="Nothing waits on you. Approvals, regressions, new tickets and failed work orders show here." />
      </section>
      <section aria-labelledby="lately">
        <div className="card-title-row">
          <h2 className="section-title" id="lately">Lately</h2>
          {live.notifications.length > 0 && <Button small kind="ghost" onClick={live.clearNotifications}><Trash2 size={13} /> Clear</Button>}
        </div>
        {live.notifications.length === 0 ? <p className="muted">Nothing yet. Work orders that end, pipelines and regressions show here.</p> : (
          <ul className="bell-list inbox-list">
            {live.notifications.map((n) => (
              <li key={n.id}>
                <button className={`bell-item tone-border-${n.tone}${n.read ? "" : " unread"}`}
                  onClick={() => (n.runId ? navigate(`/runs/${n.runId}`) : n.projectId ? navigate(`/p/${n.projectId}`) : undefined)}>
                  <span className="bell-title">{n.title}</span>
                  {n.body && <span className="bell-body selectable">{n.body}</span>}
                  <span className="muted small">{timeAgo(n.at)}</span>
                </button>
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  );
}
