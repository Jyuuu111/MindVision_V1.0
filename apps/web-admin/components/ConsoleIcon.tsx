import type { ReactNode } from "react";

const drawings = {
  chat: <><path d="M20.5 14.5a3 3 0 0 1-3 3h-8l-5 3v-14a3 3 0 0 1 3-3h10a3 3 0 0 1 3 3z"/><path d="M8.5 9h8m-8 4h5"/></>,
  launch: <><path d="M4 19h4l12-12-4-4L4 15zM13.5 5.5l4 4M12 20h8"/></>,
  dashboard: <><rect x="3" y="3" width="8" height="9" rx="1.5"/><rect x="14" y="3" width="7" height="5" rx="1.5"/><rect x="3" y="15" width="8" height="6" rx="1.5"/><rect x="14" y="11" width="7" height="10" rx="1.5"/></>,
  tasks: <><rect x="4" y="4" width="16" height="16" rx="3"/><path d="m7.5 9 1.2 1.2L11 7.7m2 1.8h3.5m-9 5 1.2 1.2 2.3-2.5m2 1.8h3.5"/></>,
  agents: <><rect x="3" y="7" width="18" height="13" rx="4"/><path d="M12 3v4m-5 7h.5m9 0h.5m-7 3h4"/></>,
  collect: <><path d="M12 3v10m-4-4 4 4 4-4M5 13l-2 4v3h18v-3l-2-4"/><path d="M3.5 16.5h5l1.4 2h4.2l1.4-2h5"/></>,
  material: <><path d="M3 8V6a2 2 0 0 1 2-2h5l2 3h7a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/><path d="M3 10h18"/></>,
  risks: <><path d="M12 2.8 20 6v6c0 4.3-4.2 7.6-8 9.3-3.8-1.7-8-5-8-9.3V6z"/><path d="M12 8v5m0 3h.01"/></>,
  reports: <><path d="M5 4a1 1 0 0 1 1-1h8l5 5v12a1 1 0 0 1-1 1H6a1 1 0 0 1-1-1z"/><path d="M14 3v5h5M8.5 12h7m-7 4h6"/></>,
  knowledge: <><path d="M3 4.5c3.7-1 6.5-.3 9 1.5v14c-2.5-1.8-5.3-2.5-9-1.5zm18 0c-3.7-1-6.5-.3-9 1.5v14c2.5-1.8 5.3-2.5 9-1.5z"/></>,
  annotate: <><path d="m4 4 7 .1 9.5 9.4-7 7L4 11z"/><circle cx="8" cy="8" r="1"/></>,
  settings: <><path d="M4 6h9m5 0h2M4 12h3m5 0h8M4 18h8m5 0h3"/><circle cx="15" cy="6" r="2"/><circle cx="10" cy="12" r="2"/><circle cx="15" cy="18" r="2"/></>,
  panel: <><rect x="3" y="4" width="18" height="16" rx="2.5"/><path d="M9 4v16"/></>,
  search: <><circle cx="10.5" cy="10.5" r="6.5"/><path d="m16 16 4.8 4.8"/></>,
  bell: <><path d="M5 16.5h14l-2-3V10a5 5 0 0 0-10 0v3.5zM10 20h4"/></>,
  exit: <><path d="M10 4H5v16h5m4-12 4 4-4 4m-6-4h10"/></>,
  right: <path d="m9 6 6 6-6 6"/>,
  user: <><circle cx="12" cy="8" r="3.5"/><path d="M5 20a7 7 0 0 1 14 0"/></>,
} satisfies Record<string, ReactNode>;

export type ConsoleIconName = keyof typeof drawings;

export function ConsoleIcon({ name, size = 18 }: { name: ConsoleIconName; size?: number }) {
  return <svg aria-hidden="true" width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.65" strokeLinecap="round" strokeLinejoin="round">{drawings[name]}</svg>;
}
