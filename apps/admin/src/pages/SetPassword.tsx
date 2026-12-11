import { useState } from "react";
import { useNavigate } from "react-router";
import { api } from "../api";
import { Mascot } from "../components/Mascot";
import { ErrorBanner, errorText } from "../components/ui";
import { useSession } from "../session";

/** Where invite and reset links land. The token is in the # part, so it never reaches server logs or a Referer header. */
export function SetPassword() {
  const { setMe } = useSession();
  const navigate = useNavigate();
  const [token] = useState(() => location.hash.slice(1));
  const [password, setPassword] = useState("");
  const [again, setAgain] = useState("");
  const [error, setError] = useState<string>();
  return (
    <div className="solo">
      <form className="card" onSubmit={async (e) => {
        e.preventDefault();
        if (password !== again) { setError("The two passwords don't match"); return; }
        try {
          const { me } = await api.setPassword(token, password);
          history.replaceState(null, "", location.pathname);
          // With two-factor on, a link never signs you in by itself: sign in with the new password and your code
          if (!me) { navigate("/sign-in?changed=1", { replace: true }); return; }
          setMe(me);
          navigate(me.platform_admin && !me.totp_on ? "/two-factor" : "/", { replace: true });
        } catch (err) { setError(errorText(err)); }
      }}>
        <div className="card-brand"><Mascot size={36} title="ntests" />Set your password</div>
        {!token && <ErrorBanner text="This page needs the link your admin sent you." />}
        <ErrorBanner text={error} />
        <label className="field">New password, at least 12 characters<input type="password" autoComplete="new-password" minLength={12} required value={password} onChange={(e) => setPassword(e.target.value)} autoFocus /></label>
        <label className="field">Same password again<input type="password" autoComplete="new-password" minLength={12} required value={again} onChange={(e) => setAgain(e.target.value)} /></label>
        <button className="btn btn-primary" disabled={!token}>Save and sign in</button>
      </form>
    </div>
  );
}
