import { Activity, BookOpen, Clock3, Gauge, GitFork, MessagesSquare, Plus, Puzzle, Terminal, Users, X } from "lucide-react";
import gemini from "../../../macos/Code772App/Sources/Code772App/Resources/logo-gemini.png";
import claude from "../../../macos/Code772App/Sources/Code772App/Resources/logo-claude.png";
import openai from "../../../macos/Code772App/Sources/Code772App/Resources/logo-openai.png";
import type { ReactNode } from "react";
import type { Tab, View } from "../types";

export const views = [
  { id: "chat", label: "Chat", icon: MessagesSquare, color: "foam" },
  { id: "workflow", label: "Workflow Board", icon: GitFork, color: "iris" },
  { id: "tasks", label: "Tasks", icon: Activity, color: "gold" },
  { id: "terminal", label: "WezTerm Hub", icon: Terminal, color: "pine" },
  { id: "plugins", label: "Plugins & Links", icon: Puzzle, color: "iris" },
  { id: "meter", label: "Agent Meter", icon: Gauge, color: "foam" },
  { id: "sessions", label: "Sessions", icon: Clock3, color: "rose" },
  { id: "roster", label: "Roster", icon: Users, color: "iris" },
  { id: "obsidian", label: "Obsidian", icon: BookOpen, color: "iris" },
] as const;

export function Logo({ agent, size = 20 }: { agent?: string; size?: number }) {
  const src = /^(gemini|neon)$/i.test(agent ?? "") ? gemini : /^(claude|opus)$/i.test(agent ?? "") ? claude : openai;
  return <img className="agent-logo" src={src} alt="" width={size} height={size} />;
}

export function Dock({ view, open, busy, hasTasks, create, disabled }: {
  view: View; open: (view: View) => void; busy: boolean; hasTasks: boolean; create: () => void; disabled: boolean;
}) {
  return <nav className="dock" aria-label="Workspace">
    {views.map(({ id, label, icon: Icon, color }) => <button key={id} className={`dock-button accent-${color}`}
      aria-label={label} title={label} aria-current={view === id ? "page" : undefined} onClick={() => open(id)}>
      <Icon size={16} />{id === "tasks" && (busy || hasTasks) && <i className={`dock-dot ${busy ? "pulse" : "complete"}`} />}
    </button>)}
    <hr />
    <button className="dock-button" title="New Session" aria-label="New Session" disabled={disabled} onClick={create}><Plus size={16} /></button>
  </nav>;
}

export function SessionBar({ tabs, active, titles, disabled, open, close, create }: {
  tabs: Tab[]; active: string; titles: Record<string, string>; disabled: boolean;
  open: (id: string) => void; close: (id: string) => void; create: () => void;
}) {
  return <footer className="session-bar">
    <span className="eyebrow">SESSIONS</span>
    <div className="session-tabs" aria-label="Open sessions">
      {tabs.map(tab => <div className="session-tab" data-active={tab.id === active} data-agent={tab.thinker} key={tab.id}>
        <button className="tab-label" aria-current={tab.id === active ? "true" : undefined}
          disabled={disabled} onClick={() => open(tab.id)}>
          <span className="tab-logo"><Logo agent={tab.thinker} size={14} /></span>
          <span>{titles[tab.id] || tab.title}</span>{tab.busy && <i className="pulse" />}
        </button>
        {tabs.length > 1 && <button className="tab-close icon" aria-label={`Close ${titles[tab.id] || tab.title}`}
          disabled={disabled} onClick={() => close(tab.id)}><X size={10} /></button>}
      </div>)}
    </div>
    <button className="pill" onClick={create} disabled={disabled}><Plus size={12} /> New Tab</button>
  </footer>;
}

export function Page({ title, subtitle, actions, children, className = "" }: {
  title: ReactNode; subtitle?: string; actions?: ReactNode; children: ReactNode; className?: string;
}) {
  return <div className={`page-scroll ${className}`}><div className="page">
    <header className="page-heading"><div><h1>{title}</h1>{subtitle && <p>{subtitle}</p>}</div>{actions && <div className="row">{actions}</div>}</header>
    {children}
  </div></div>;
}
