import { bridge } from "../api/client";

/** Opens an http(s) address in the user's browser. Anything else is ignored, as addresses can come from sites under test. */
export async function openExternal(url: string) {
  if (!/^https?:\/\//i.test(url)) return;
  const desktopWindow = bridge();
  if (desktopWindow) await desktopWindow.open_url(url);
  else window.open(url, "_blank", "noopener,noreferrer");
}
