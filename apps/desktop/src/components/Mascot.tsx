// The ntests mascot: a test tube in goggles and a lab coat. The main one is the logo; each specialist is the same
// character in its own colour, holding the tool of its trade.

import { useId, type ReactNode } from "react";

interface Look { liquid: string; deep: string; prop: ReactNode }

const INK = "#1b1f2a";
const line = { fill: "none", stroke: INK, strokeWidth: 1.6, strokeLinecap: "round", strokeLinejoin: "round" } as const;

/** Each prop is drawn in a 16 x 16 box that sits in the right hand. */
const PROPS: Record<string, (c: string) => ReactNode> = {
  check: () => <path {...line} d="M2 9l4 4 8-10" stroke="#5eead4" strokeWidth={3.2} />,
  clipboard: (c) => <><rect {...line} x="3" y="2.5" width="10" height="12.5" rx="1.5" fill="#fff" /><rect x="6" y="1" width="4" height="3" rx="1" fill={c} stroke={INK} strokeWidth={1.2} /><path {...line} d="M5.5 8l1.5 1.5 3-3M5.5 12.5h5" stroke={c} /></>,
  pin: (c) => <><path {...line} d="M8 15s-5.5-5-5.5-8.8a5.5 5.5 0 0 1 11 0C13.5 10 8 15 8 15z" fill={c} /><circle {...line} cx="8" cy="6.2" r="2" fill="#fff" strokeWidth={1.2} /></>,
  wrench: (c) => <g transform="rotate(45 8 8)"><rect {...line} x="6.2" y="6" width="3.6" height="10" rx="1.6" fill={c} /><path {...line} d="M4 1.5v3.2a4 4 0 0 0 8 0V1.5l-2 2.2v1.6H6V3.7z" fill={c} /></g>,
  braces: (c) => <><rect x="1" y="2" width="14" height="12" rx="2.5" fill={c} stroke={INK} strokeWidth={1.4} /><path {...line} d="M6 5c-1.5 0-1.5 1-1.5 2S3.5 8 3.5 8s1 0 1 1 0 2 1.5 2M10 5c1.5 0 1.5 1 1.5 2s1 1 1 1-1 0-1 1 0 2-1.5 2" stroke="#fff" strokeWidth={1.3} /></>,
  gear: (c) => <><path {...line} d="M8 1.5l1.3 1.8 2.2-.4.4 2.2 1.8 1.3-1.3 1.6 1.3 1.6-1.8 1.3-.4 2.2-2.2-.4L8 14.5l-1.3-1.8-2.2.4-.4-2.2L2.3 9.6 3.6 8 2.3 6.4l1.8-1.3.4-2.2 2.2.4z" fill={c} /><circle cx="8" cy="8" r="2" fill="#fff" stroke={INK} strokeWidth={1.2} /></>,
  access: (c) => <><circle cx="8" cy="8" r="7" fill={c} stroke={INK} strokeWidth={1.4} /><circle cx="8" cy="4.3" r="1.2" fill="#fff" /><path {...line} d="M4.5 6.5h7M8 6.5v3l-2 3.5M8 9.5l2 3.5" stroke="#fff" strokeWidth={1.4} /></>,
  bolt: (c) => <path {...line} d="M9.5 1L3 9h4.5l-1 6L13 7H8.5z" fill={c} />,
  magnifier: (c) => <><circle cx="6.5" cy="6.5" r="4.8" fill="#fff" fillOpacity={0.85} stroke={INK} strokeWidth={1.8} /><path {...line} d="M4.5 5a2.5 2.5 0 0 1 2-1.5" stroke={c} /><path {...line} d="M10 10l4.5 4.5" strokeWidth={2.6} stroke={c} /></>,
  shield: (c) => <><path {...line} d="M8 1l6 2.2V8c0 3.5-2.6 6-6 7-3.4-1-6-3.5-6-7V3.2z" fill={c} /><rect x="5.5" y="7.3" width="5" height="4" rx="0.8" fill="#fff" stroke={INK} strokeWidth={1.1} /><path {...line} d="M6.6 7.3V6a1.4 1.4 0 0 1 2.8 0v1.3" strokeWidth={1.1} /></>,
  browser: (c) => <><rect {...line} x="1" y="2.5" width="14" height="11" rx="1.8" fill="#fff" /><path {...line} d="M1 5.8h14" /><circle cx="3.2" cy="4.2" r=".7" fill={c} /><circle cx="5.2" cy="4.2" r=".7" fill={c} /><rect x="3.5" y="8" width="9" height="3" rx="1" fill={c} /></>,
  phone: (c) => <><rect {...line} x="4" y="1" width="8" height="14" rx="2" fill={c} /><rect x="5.5" y="3" width="5" height="8.5" rx=".6" fill="#fff" /><circle cx="8" cy="13.2" r=".7" fill="#fff" /></>,
  globe: (c) => <><circle {...line} cx="8" cy="8" r="6.5" fill={c} /><path {...line} d="M1.5 8h13M8 1.5c-2.2 2-2.2 11 0 13M8 1.5c2.2 2 2.2 11 0 13" stroke="#fff" strokeWidth={1.1} /></>,
  hardhat: (c) => <><path {...line} d="M2.5 11a5.5 5.5 0 0 1 11 0z" fill={c} /><rect {...line} x="1" y="10.5" width="14" height="2.6" rx="1.2" fill={c} /><path {...line} d="M8 5.5V11" stroke="#fff" /></>,
};

function look(liquid: string, deep: string, prop: string): Look {
  return { liquid, deep, prop: PROPS[prop](deep) };
}

/** By job title, lower case; "ntests" is the main mascot, the logo. */
const LOOKS: Record<string, Look> = {
  ntests: look("#5eead4", "#0d9488", "check"),
  "project manager": look("#a5b4fc", "#4f46e5", "clipboard"),
  "site analyst": look("#6ee7b7", "#059669", "pin"),
  "functional tester": look("#7dd3fc", "#0284c7", "wrench"),
  "api tester": look("#67e8f9", "#0e7490", "braces"),
  "automation engineer": look("#fdba74", "#ea580c", "gear"),
  "accessibility auditor": look("#86efac", "#16a34a", "access"),
  "performance analyst": look("#fca5a5", "#dc2626", "bolt"),
  "visual reviewer": look("#d8b4fe", "#9333ea", "magnifier"),
  "security reviewer": look("#fcd34d", "#d97706", "shield"),
  "compatibility tester": look("#93c5fd", "#2563eb", "browser"),
  "mobile web tester": look("#f9a8d4", "#db2777", "phone"),
  "localization tester": look("#bef264", "#65a30d", "globe"),
};
const CONTRACTOR = look("#cbd5e1", "#64748b", "hardhat");

/**
 * The mascot for a job title, or the main one, on its own dark tile so it reads on any theme. Below 32 px only the face
 * shows, as the full figure would be a smudge.
 */
export function Mascot({ who = "ntests", size = 48, title, face = size < 32 }: { who?: string; size?: number; title?: string; face?: boolean }) {
  const id = useId();
  const l = LOOKS[who.trim().toLowerCase()] ?? CONTRACTOR;
  const tube = "M19 10h26v31a13 13 0 0 1-26 0z";
  const w = face ? 2.6 : 2;
  return (
    <svg width={size} height={size} viewBox={face ? "12 2 40 40" : "0 0 64 64"} role={title ? "img" : undefined} aria-label={title} aria-hidden={title ? undefined : true}>
      <defs>
        <clipPath id={`t${id}`}><path d={tube} /></clipPath>
        <radialGradient id={`g${id}`} cx="50%" cy="40%" r="60%"><stop offset="0" stopColor={l.deep} stopOpacity={0.55} /><stop offset="1" stopColor={l.deep} stopOpacity={0} /></radialGradient>
      </defs>
      <rect x={face ? 12 : 0} y={face ? 2 : 0} width={face ? 40 : 64} height={face ? 40 : 64} rx={face ? 10 : 15} fill="#141a26" />
      <rect x={face ? 12 : 0} y={face ? 2 : 0} width={face ? 40 : 64} height={face ? 40 : 64} rx={face ? 10 : 15} fill={`url(#g${id})`} />
      {!face && <>
        <path {...line} d="M27 52v5M37 52v5" stroke="#e8edf5" strokeWidth={3.2} />
        <path {...line} d="M24 58.2h5M35 58.2h5" stroke="#e8edf5" strokeWidth={3} />
      </>}
      <path d={tube} fill="#e8f3ff" />
      <g clipPath={`url(#t${id})`}>
        <path d="M15 27c6-2.5 11 2.5 17 0s11-2.5 17 0v40H15z" fill={l.liquid} />
        <path d="M15 37c7-2.5 12 2.5 19 0s10-1 15 0v31H15z" fill={l.deep} opacity={0.35} />
        <circle cx="25" cy="47" r="1.8" fill="#fff" opacity={0.75} />
        <circle cx="39" cy="42" r="1.3" fill="#fff" opacity={0.75} />
        <circle cx="31" cy="51" r="1.1" fill="#fff" opacity={0.75} />
        <path d="M23 13v11" stroke="#fff" strokeWidth={2.4} strokeLinecap="round" opacity={0.85} />
      </g>
      {!face && <>
        <path {...line} d="M19 34l9.5 5v15a13 13 0 0 1-9.5-12.5z" fill="#fff" />
        <path {...line} d="M45 34l-9.5 5v15a13 13 0 0 0 9.5-12.5z" fill="#fff" />
        <rect x="38.5" y="42.5" width="4" height="3.2" rx=".7" fill={l.deep} />
      </>}
      <path {...line} d={tube} strokeWidth={w} />
      <rect {...line} x="16.5" y="7" width="31" height="5" rx="2.5" fill="#e8f3ff" strokeWidth={w} />
      <path {...line} d="M18 22.5h28" strokeWidth={3} />
      <circle {...line} cx="26.5" cy="23" r="5.4" fill="#dff1ff" strokeWidth={w} />
      <circle {...line} cx="37.5" cy="23" r="5.4" fill="#dff1ff" strokeWidth={w} />
      <circle cx="27.2" cy="23.6" r="2" fill={INK} />
      <circle cx="36.8" cy="23.6" r="2" fill={INK} />
      <circle cx="27.9" cy="22.8" r=".7" fill="#fff" />
      <circle cx="37.5" cy="22.8" r=".7" fill="#fff" />
      <path {...line} d="M27.5 31.5q4.5 4 9 0" strokeWidth={face ? 2.4 : 2} />
      {!face && <>
        <path {...line} d="M19 37q-6 0-8.5-6" stroke="#e8edf5" strokeWidth={3.4} />
        <circle {...line} cx="10.5" cy="30" r="2.6" fill="#fff" strokeWidth={1.4} />
        <path {...line} d="M45 38q5.5 0 7.5-3.5" stroke="#e8edf5" strokeWidth={3.4} />
        <g transform="translate(42.5 16) scale(1.2)">{l.prop}</g>
        <circle {...line} cx="52.5" cy="34" r="2.6" fill="#fff" strokeWidth={1.4} />
      </>}
    </svg>
  );
}

export const MASCOT_TITLES = Object.keys(LOOKS);
