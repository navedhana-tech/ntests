// The only file that talks to the server. Types come from packages/contracts, generated from the server's own models.

import type { components } from "@ntests/contracts";

export type S = components["schemas"];
export type Me = S["Me"];
export type Overview = S["Overview"];
export type OrgOut = S["OrgOut"];
export type OrgDetail = S["OrgDetail"];
export type MemberOut = S["MemberOut"];
export type UserOut = S["UserOut"];
export type LicenceOut = S["LicenceOut"];
export type DeviceOut = S["DeviceOut"];
export type DeviceDetail = S["DeviceDetail"];
export type AuditOut = S["AuditOut"];
export type Role = S["NewMember"]["role"];

export const ROLE_NAMES: Record<Role, string> = { admin: "Org admin", project_manager: "Project manager", developer: "Developer", client: "Client" };

export class ApiError extends Error {
  constructor(public status: number, message: string, public code?: string) { super(message); }
}

function messageOf(body: unknown, status: number): { message: string; code?: string } {
  const detail = (body as { detail?: unknown } | null)?.detail;
  if (typeof detail === "string") return { message: detail };
  if (Array.isArray(detail)) return { message: detail.map((d: { msg?: string }) => d.msg).filter(Boolean).join("; ") || "Check the form" };
  if (detail && typeof detail === "object") {
    const d = detail as { message?: string; code?: string; error?: string };
    return { message: d.message ?? d.error ?? `Request failed (${status})`, code: d.code ?? d.error };
  }
  return { message: status >= 500 ? "The server had a problem. Try again in a minute." : `Request failed (${status})` };
}

async function call<T>(method: string, path: string, body?: unknown): Promise<T> {
  // The custom header is what lets the server refuse a forged request from another site; see server deps.py
  const res = await fetch(path, {
    method,
    credentials: "same-origin",
    headers: { "X-Ntests-Admin": "1", ...(body === undefined ? {} : { "Content-Type": "application/json" }) },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (res.status === 204) return undefined as T;
  const data = await res.json().catch(() => null);
  if (!res.ok) {
    const { message, code } = messageOf(data, res.status);
    if (res.status === 401 && code !== "totp_required" && !path.startsWith("/api/auth/")) window.dispatchEvent(new Event("ntests:signed-out"));
    throw new ApiError(res.status, message, code);
  }
  return data as T;
}

const q = (params: Record<string, string | number | undefined | null>) => {
  const s = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== null && v !== "") s.set(k, String(v));
  const text = s.toString();
  return text ? `?${text}` : "";
};

export const api = {
  me: () => call<Me>("GET", "/api/auth/me"),
  signIn: (email: string, password: string, totp?: string) => call<Me>("POST", "/api/auth/sign-in", { email, password, totp: totp || undefined }),
  signOut: () => call<void>("POST", "/api/auth/sign-out"),
  totpSetup: () => call<S["TotpSetup"]>("POST", "/api/auth/totp/setup"),
  totpEnable: (secret: string, code: string) => call<Me>("POST", "/api/auth/totp/enable", { secret, code }),
  setPassword: (token: string, password: string) => call<S["PasswordSet"]>("POST", "/api/auth/set-password", { token, password }),

  pendingDevice: (code: string) => call<S["PendingDevice"]>("GET", `/api/device/${encodeURIComponent(code)}`),
  approveDevice: (code: string, orgId: string) => call<void>("POST", `/api/device/${encodeURIComponent(code)}/approve`, { org_id: orgId }),
  denyDevice: (code: string) => call<void>("POST", `/api/device/${encodeURIComponent(code)}/deny`),

  overview: () => call<Overview>("GET", "/api/admin/overview"),
  orgs: (search = "") => call<OrgOut[]>("GET", `/api/admin/orgs${q({ q: search })}`),
  org: (id: string) => call<OrgDetail>("GET", `/api/admin/orgs/${id}`),
  createOrg: (name: string) => call<OrgOut>("POST", "/api/admin/orgs", { name }),
  updateOrg: (id: string, patch: S["OrgPatch"]) => call<OrgOut>("PATCH", `/api/admin/orgs/${id}`, patch),
  deleteOrg: (id: string) => call<void>("DELETE", `/api/admin/orgs/${id}`),
  addMember: (orgId: string, m: S["NewMember"]) => call<S["Invited"]>("POST", `/api/admin/orgs/${orgId}/members`, m),
  changeRole: (orgId: string, userId: string, role: Role) => call<MemberOut>("PATCH", `/api/admin/orgs/${orgId}/members/${userId}`, { role }),
  removeMember: (orgId: string, userId: string) => call<void>("DELETE", `/api/admin/orgs/${orgId}/members/${userId}`),

  users: (search = "") => call<UserOut[]>("GET", `/api/admin/users${q({ q: search })}`),
  updateUser: (id: string, patch: S["UserPatch"]) => call<UserOut>("PATCH", `/api/admin/users/${id}`, patch),
  resetLink: (id: string) => call<S["Link"]>("POST", `/api/admin/users/${id}/reset-link`),

  licences: (state: "all" | "active" | "ending" = "all") => call<LicenceOut[]>("GET", `/api/admin/licences${q({ state })}`),
  createLicence: (l: S["NewLicence"]) => call<LicenceOut>("POST", "/api/admin/licences", l),
  updateLicence: (id: string, patch: S["LicencePatch"]) => call<LicenceOut>("PATCH", `/api/admin/licences/${id}`, patch),
  revokeLicence: (id: string) => call<LicenceOut>("POST", `/api/admin/licences/${id}/revoke`),

  devices: (f: { org_id?: string; version?: string; state?: string } = {}) => call<DeviceOut[]>("GET", `/api/admin/devices${q(f)}`),
  device: (id: string) => call<DeviceDetail>("GET", `/api/admin/devices/${id}`),
  setChannel: (id: string, update_channel: "stable" | "beta") => call<DeviceOut>("PATCH", `/api/admin/devices/${id}`, { update_channel }),
  revokeDevice: (id: string) => call<DeviceOut>("POST", `/api/admin/devices/${id}/revoke`),

  audit: (f: { org_id?: string; action?: string; actor?: string; before?: number }) => call<AuditOut[]>("GET", `/api/admin/audit${q(f)}`),
};
