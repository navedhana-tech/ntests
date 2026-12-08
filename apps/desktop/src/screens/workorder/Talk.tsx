import { useEffect, useState } from "react";
import { Monitor, Send } from "lucide-react";
import { api } from "../../api/client";
import type { RunEvent } from "../../api/types";
import { Button } from "../../components/ui";

const LIMIT = 2000;

/** Tell the staff member something while they work: they read it before their next step and say it back. */
export function Composer({ runId, title, onError, onSent }: { runId: string; title: string; onError: (message: string) => void; onSent: () => void }) {
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const send = async () => {
    if (!text.trim() || busy) return;
    setBusy(true);
    try {
      await api.sendHint(runId, text.trim());
      setText("");
      onSent();
    } catch (e) {
      onError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  return (
    <form className="composer" onSubmit={(e) => { e.preventDefault(); send(); }}>
      <textarea className="input" rows={2} maxLength={LIMIT} value={text} placeholder={`Tell the ${title} what to look at, like "check the contact form"`}
        aria-label={`Message to the ${title}`} onChange={(e) => setText(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Enter" && !e.shiftKey) {
            e.preventDefault();
            send();
          }
        }} />
      <Button kind="primary" busy={busy} disabled={!text.trim()} onClick={send}><Send size={14} /> Send</Button>
    </form>
  );
}

/** What the staff member sees: the latest page they saved a picture of. */
export function AgentScreen({ runId, events, running }: { runId: string; events: RunEvent[]; running: boolean }) {
  const shots = events.filter((e) => e.kind === "artifact" && e.artifact === "screenshot" && e.path);
  const latest = shots[shots.length - 1];
  const [src, setSrc] = useState<string>();
  useEffect(() => {
    if (!latest?.path) return;
    let alive = true;
    api.artifact(runId, latest.path).then((url) => alive && setSrc(url), () => {});
    return () => {
      alive = false;
    };
  }, [runId, latest?.path]);
  if (!latest) return null;
  return (
    <div className="card agent-screen">
      <h3><Monitor size={15} /> {running ? "On their screen" : "Last on their screen"}</h3>
      {src ? <img src={src} alt={`The page ${latest.text || ""} as the agent saw it`} /> : <div className="agent-screen-empty small muted">Loading the picture…</div>}
      <span className="small muted mono truncate">{latest.text}</span>
    </div>
  );
}
