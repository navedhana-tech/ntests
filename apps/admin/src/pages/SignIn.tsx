import { useState } from "react";
import { Navigate, useNavigate, useSearchParams } from "react-router";
import { api, ApiError } from "../api";
import { Mascot } from "../components/Mascot";
import { ErrorBanner, errorText } from "../components/ui";
import { useSession } from "../session";

/** Only same-site paths are followed after sign-in, so a crafted link can't send someone elsewhere. */
export function safeNext(next: string | null): string {
  return next && next.startsWith("/") && !next.startsWith("//") ? next : "/";
}

export function SignIn() {
  const { me, setMe } = useSession();
  const navigate = useNavigate();
  const [params] = useSearchParams();
  const next = safeNext(params.get("next"));
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [totp, setTotp] = useState("");
  const [needsTotp, setNeedsTotp] = useState(false);
  const [error, setError] = useState<string>();
  const [busy, setBusy] = useState(false);
  if (me) return <Navigate to={next} replace />;
  return (
    <div className="solo">
      <form className="card" onSubmit={async (e) => {
        e.preventDefault();
        setBusy(true);
        setError(undefined);
        try {
          setMe(await api.signIn(email, password, needsTotp ? totp : undefined));
          navigate(next, { replace: true });
        } catch (err) {
          if (err instanceof ApiError && err.code === "totp_required") setNeedsTotp(true);
          else setError(errorText(err));
        } finally { setBusy(false); }
      }}>
        <div className="card-brand"><Mascot size={36} title="ntests" />ntests</div>
        {params.get("changed") && !error && <div className="banner banner-pass">Password saved. Sign in with it and your authenticator code.</div>}
        <ErrorBanner text={error} />
        {!needsTotp ? <>
          <label className="field">Email<input type="email" autoComplete="username" required value={email} onChange={(e) => setEmail(e.target.value)} autoFocus /></label>
          <label className="field">Password<input type="password" autoComplete="current-password" required value={password} onChange={(e) => setPassword(e.target.value)} /></label>
        </> : <>
          <p>Enter the 6-digit code from your authenticator app.</p>
          <label className="field">Code<input className="code-input" inputMode="numeric" autoComplete="one-time-code" pattern="[0-9]{6}" maxLength={6} required value={totp} onChange={(e) => setTotp(e.target.value)} autoFocus /></label>
        </>}
        <button className="btn btn-primary" disabled={busy}>{needsTotp ? "Verify" : "Sign in"}</button>
      </form>
    </div>
  );
}
