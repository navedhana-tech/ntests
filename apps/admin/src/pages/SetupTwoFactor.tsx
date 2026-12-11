import QRCode from "qrcode";
import { useEffect, useState } from "react";
import { useNavigate } from "react-router";
import { api } from "../api";
import { Mascot } from "../components/Mascot";
import { ErrorBanner, errorText } from "../components/ui";
import { useSession } from "../session";

/** Platform admins can't open the admin pages until two-factor sign-in is on (the server refuses them too). */
export function SetupTwoFactor() {
  const { me, setMe } = useSession();
  const navigate = useNavigate();
  const [setup, setSetup] = useState<{ secret: string; uri: string; svg: string }>();
  const [code, setCode] = useState("");
  const [error, setError] = useState<string>();
  useEffect(() => {
    api.totpSetup().then(async (s) => setSetup({ ...s, svg: await QRCode.toString(s.uri, { type: "svg", margin: 0, width: 180 }) }), (e) => setError(errorText(e)));
  }, []);
  if (me?.totp_on) return (
    <div className="solo"><div className="card"><div className="card-brand"><Mascot size={36} />Two-factor sign-in is on</div>
      <button className="btn btn-primary" onClick={() => navigate("/")}>Continue</button></div></div>
  );
  return (
    <div className="solo">
      <form className="card" onSubmit={async (e) => {
        e.preventDefault();
        if (!setup) return;
        try { setMe(await api.totpEnable(setup.secret, code)); navigate("/", { replace: true }); } catch (err) { setError(errorText(err)); }
      }}>
        <div className="card-brand"><Mascot size={36} title="ntests" />Turn on two-factor sign-in</div>
        <p>Scan this with an authenticator app, then enter the code it shows.</p>
        <ErrorBanner text={error} />
        {/* The QR code is made here from the server's own text; it is not markup from anyone else */}
        {setup && <div className="qr" dangerouslySetInnerHTML={{ __html: setup.svg }} />}
        {setup && <p className="small">Can't scan? Enter this key: <code>{setup.secret}</code></p>}
        <label className="field">Code<input className="code-input" inputMode="numeric" autoComplete="one-time-code" pattern="[0-9]{6}" maxLength={6} required value={code} onChange={(e) => setCode(e.target.value)} /></label>
        <button className="btn btn-primary" disabled={!setup}>Turn on</button>
      </form>
    </div>
  );
}
