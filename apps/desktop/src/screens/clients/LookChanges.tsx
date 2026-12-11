// The visual reviewer's changed screenshots: the approved picture beside the new one, for a person to approve or keep as a bug.
import { useState } from "react";
import { api } from "../../api/client";
import { useApp } from "../../components/Shell";
import { Button, Empty, ErrorBox, Loading, timeAgo, useLoad } from "../../components/ui";
import { CheckCircle2, X } from "../../icons";

export function LookChanges({ projectId }: { projectId: string }) {
  const { toast } = useApp();
  const loaded = useLoad(() => api.baselines(projectId), [projectId]);
  const [busy, setBusy] = useState("");
  const decide = async (key: string, allowed: boolean) => {
    setBusy(key);
    try {
      await api.decideBaseline(projectId, key, allowed, "you");
      toast(allowed ? "Approved: it's the new baseline" : "Kept as a bug: the old picture stays the baseline", "pass");
      loaded.reload();
    } catch (e) {
      toast((e as Error).message, "fail");
    } finally {
      setBusy("");
    }
  };
  if (loaded.error) return <ErrorBox message={loaded.error} onRetry={loaded.reload} />;
  if (!loaded.data) return <Loading />;
  if (!loaded.data.length) return <Empty title="No changed screenshots waiting">The Visual reviewer compares each screen with its approved picture. A changed one waits here for you to approve it as the new baseline or keep it as a bug.</Empty>;
  return (
    <div className="stack">
      {loaded.data.map((c) => (
        <div key={c.key} className="card look-change">
          <div className="card-title-row">
            <h3 className="mono">/{c.page.replace(/_/g, "/")}</h3>
            <span className="muted small">{c.viewport} · {(c.change * 100).toFixed(1)}% changed{c.build ? ` · build ${c.build}` : ""}{c.at ? ` · ${timeAgo(c.at)}` : ""}</span>
            <span className="grow" />
            <Button kind="ghost" busy={busy === c.key} onClick={() => decide(c.key, false)}><X size={14} /> Keep as a bug</Button>
            <Button kind="primary" busy={busy === c.key} onClick={() => decide(c.key, true)}><CheckCircle2 size={14} /> Approve new look</Button>
          </div>
          <div className="look-pair">
            <figure><figcaption className="label">Approved</figcaption>{c.approved ? <img src={c.approved} alt={`Approved look of ${c.page}`} /> : <p className="muted small">No approved picture</p>}</figure>
            <figure><figcaption className="label">New</figcaption>{c.candidate ? <img src={c.candidate} alt={`New look of ${c.page}`} /> : <p className="muted small">Picture too big to show</p>}</figure>
          </div>
        </div>
      ))}
    </div>
  );
}
