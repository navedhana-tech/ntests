import { CheckCircle, Desktop } from "@phosphor-icons/react";
import { useState } from "react";
import { useSearchParams } from "react-router";
import { api, type S } from "../api";
import { Mascot } from "../components/Mascot";
import { ErrorBanner, errorText } from "../components/ui";
import { useSession } from "../session";

/** Where a person approves the desktop app's sign-in: they type the code the app shows and pick the org. */
export function DeviceApprove() {
  const { me } = useSession();
  const [params] = useSearchParams();
  const [code, setCode] = useState(params.get("code") ?? "");
  const [pending, setPending] = useState<S["PendingDevice"]>();
  const [orgId, setOrgId] = useState(me?.orgs[0]?.id ?? "");
  const [done, setDone] = useState<"approved" | "denied">();
  const [error, setError] = useState<string>();
  if (!me) return null;
  if (done) return (
    <div className="solo"><div className="card">
      <div className="card-brand"><CheckCircle size={28} weight="fill" color="var(--pass)" />{done === "approved" ? "Signed in" : "Sign-in refused"}</div>
      <p>{done === "approved" ? "Go back to the ntests app. It finishes signing in by itself within a few seconds." : "The app was not signed in. You can close this page."}</p>
    </div></div>
  );
  return (
    <div className="solo">
      <form className="card" onSubmit={async (e) => {
        e.preventDefault();
        setError(undefined);
        try {
          if (!pending) setPending(await api.pendingDevice(code));
          else { await api.approveDevice(pending.user_code, orgId); setDone("approved"); }
        } catch (err) { setError(errorText(err)); }
      }}>
        <div className="card-brand"><Mascot size={36} title="ntests" />Sign in the ntests app</div>
        <ErrorBanner text={error} />
        {me.orgs.length === 0 && <ErrorBanner text="You are not in any org yet. Ask your org admin to add you first." />}
        {!pending ? <>
          <p>Enter the code shown in the desktop app.</p>
          <input className="code-input" aria-label="Code from the app" placeholder="ABCD-EFGH" maxLength={9} required value={code} onChange={(e) => setCode(e.target.value)} autoFocus />
          <button className="btn btn-primary" disabled={me.orgs.length === 0}>Continue</button>
        </> : <>
          <p>Only approve this if you started it on your own computer just now.</p>
          <div className="banner"><Desktop size={18} /><div><strong>{pending.name}</strong><div className="small muted">{pending.os}</div></div></div>
          {me.orgs.length > 1 && <label className="field">Org<select value={orgId} onChange={(e) => setOrgId(e.target.value)}>{me.orgs.map((o) => <option key={o.id} value={o.id}>{o.name}</option>)}</select></label>}
          <div className="row">
            <button className="btn btn-primary">Approve</button>
            <button type="button" className="btn btn-danger" onClick={async () => { try { await api.denyDevice(pending.user_code); setDone("denied"); } catch (err) { setError(errorText(err)); } }}>Refuse</button>
          </div>
        </>}
      </form>
    </div>
  );
}
