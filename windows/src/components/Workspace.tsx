import { invoke } from "@tauri-apps/api/core";
import { ArrowUpRight, Clock3, Pencil, Pin, Plus, RefreshCw, Terminal, Trash2 } from "lucide-react";
import { useState } from "react";
import type { Catalog, Command, Pane, Plugin, Session, Tab, Vault } from "../types";
import { readLocal } from "../state";
import { loadPresets } from "./Board";
import { Logo, Page } from "./Chrome";
import { ToolLog } from "./Chat";

export function Sessions({ sessions, tab, cwd, open, create, command }: {
  sessions: Session[]; tab: Tab; cwd?: string; open: (id: string) => void; create: () => void; command: Command;
}) {
  const [query, search] = useState("");
  const [filter, setFilter] = useState("All");
  const [pins, setPins] = useState(() => readLocal<string[]>("pins", []));
  const results = sessions.filter(session => (filter === "All" || (filter === "Codex" ? session.thinker.startsWith("codex") : session.thinker.toLowerCase() === filter.toLowerCase()))
    && `${session.title} ${session.preview}`.toLowerCase().includes(query.trim().toLowerCase()))
    .sort((a, b) => Number(pins.includes(b.id)) - Number(pins.includes(a.id)));
  return <Page title="Sessions & Workspace" actions={<button className="primary" onClick={create}><Plus size={14} /> New Session</button>}>
    <div className="glass spread"><div><span className="eyebrow">WORKSPACE</span><p className="mono">{cwd || "—"}</p></div>
      <button onClick={async () => { const path = await invoke<string | null>("pick_workspace", { cwd }); if (path) void command({ cmd: "set_cwd", path }); }}>Change</button></div>
    <div className="spread"><input type="search" aria-label="Search sessions" placeholder="Search sessions…" value={query} onChange={event => search(event.target.value)} />
      <div className="segmented">{["All", "Claude", "Gemini", "Codex"].map(value => <button key={value} aria-pressed={value === filter} onClick={() => setFilter(value)}>{value}</button>)}</div></div>
    <div className="grid sessions-grid">{results.map(session => <article key={session.id} className="glass stack session-card" data-agent={session.thinker}>
      <header className="spread"><Logo agent={session.thinker} size={23} />
        <div className="row">
          <button className="icon" aria-label="Pin session" aria-pressed={pins.includes(session.id)} onClick={() => {
            const next = pins.includes(session.id) ? pins.filter(id => id !== session.id) : [...pins, session.id];
            setPins(next); localStorage.setItem("code772.pins", JSON.stringify(next));
          }}><Pin size={14} /></button>
          <button className="icon" aria-label="Rename session" onClick={() => {
            const title = window.prompt("Rename Session", session.title)?.trim();
            if (title) void command({ cmd: "rename_session", id: session.id, title });
          }}><Pencil size={14} /></button>
          <button className="icon accent-love" disabled={tab.id === session.id} aria-label="Delete session"
            onClick={() => { if (window.confirm(`Delete “${session.title}”?`)) void command({ cmd: "delete_session", id: session.id }); }}><Trash2 size={14} /></button>
        </div></header>
      <button className="icon session-open" onClick={() => open(session.id)}><strong>{session.title || "Untitled session"}</strong><ArrowUpRight size={14} /></button>
      <p className="muted">{session.preview}</p>
      <footer className="spread mono muted"><span>{session.turns} {session.turns === 1 ? "turn" : "turns"}</span>
        {session.id === tab.id ? <span className="badge accent-foam">Active</span> :
          <span className="row"><Clock3 size={12} />{session.updated ? new Date(session.updated * 1000).toLocaleDateString() : "—"}</span>}</footer>
    </article>)}</div>
    {!results.length && <p className="muted">No sessions found.</p>}
  </Page>;
}

export function Tasks({ tab, background, open, cancel }: {
  tab: Tab; background?: Tab; open: (id: string) => void; cancel: () => void;
}) {
  const logs = tab.messages.filter(message => message.stream_id);
  return <Page title="Working AI Tasks" subtitle={tab.phase || undefined} actions={tab.busy && <button onClick={cancel}>Cancel turn</button>}>
    {background && <div className="glass spread">Agents are running in another tab: {background.title}
      <button onClick={() => open(background.id)}>Switch to tab</button></div>}
    {tab.tasks.map(task => <article className="glass spread" key={task.id} data-agent={task.agent}>
      <div className="row"><Logo agent={task.agent} /><div><strong>{task.id} · {task.agent}</strong>{task.error && <p className="accent-love">{task.error}</p>}</div></div>
      <span className={`badge accent-${/done|complete/i.test(task.status) ? "foam" : /fail|error/i.test(task.status) ? "love" : "gold"}`}>{task.status}</span>
    </article>)}
    {logs.map((message, index) => <details key={index} className="glass task-log" open={message.streaming || undefined} data-agent={message.agent}>
      <summary><Logo agent={message.agent} /> <strong>{message.agent}</strong> <span className="badge">{message.streaming ? "Running" : "Finished"}</span></summary>
      <ToolLog activity={message.activity ?? []} />
      <pre>{message.text || "waiting for output…"}</pre>
    </details>)}
    <ToolLog activity={tab.activity.filter(item => !item.stream_id || !logs.some(message => message.stream_id === item.stream_id))} />
    {!logs.length && !tab.tasks.length && !tab.activity.length && <p className="muted">No active tasks.</p>}
  </Page>;
}

export function TerminalHub({ cwd, panes, sessions, command }: {
  cwd?: string; panes: Pane[]; sessions: Session[]; command: Command;
}) {
  const [text, setText] = useState("");
  const [selected, setSelected] = useState<number>();
  const launch = (session?: string, setup?: string, nodes?: ReturnType<typeof loadPresets>[number]["nodes"]) =>
    command({ cmd: "wezterm_launch", id: session, setup, nodes });
  const presets = loadPresets();
  return <Page className="terminal-page" title={<><Terminal size={24} /> code772 × WezTerm</>} subtitle="Open your workspace and continue in WezTerm"
    actions={<><button onClick={() => void command({ cmd: "wezterm_list" })}><RefreshCw size={13} /> Refresh</button>
      <button className="primary" onClick={() => void launch()}><Terminal size={14} /> Launch</button></>}>
    <div className="glass mono">{cwd}</div>
    {presets.length > 0 && <section className="stack"><h2 className="eyebrow">PREBUILT SETUPS (CLICK TO LAUNCH IN WEZTERM)</h2>
      {presets.map(preset => <button key={preset.id} className="glass spread" onClick={() => void launch(undefined, preset.name, preset.nodes)}>
        {preset.name}<span className="muted">{preset.nodes.length} nodes</span></button>)}</section>}
    <section className="stack"><h2 className="eyebrow">SEND TO WEZTERM</h2>
      <form className="glass row" onSubmit={async event => {
        event.preventDefault(); if (text.trim() && await command({ cmd: "wezterm_send", pane_id: selected ?? panes[0]?.pane_id, text: text.trim() })) setText("");
      }}><input className="grow" aria-label="Send to WezTerm" value={text} placeholder="Type a prompt or command…" onChange={event => setText(event.target.value)} />
        <button disabled={!text.trim() || !panes.length}>Send</button></form></section>
    {sessions.length > 0 && <section className="stack"><h2 className="eyebrow">PREVIOUS SESSIONS (CLICK TO OPEN IN WEZTERM)</h2>
      {sessions.map(session => <button className="glass spread" key={session.id} onClick={() => void launch(session.id)}>
        <span className="row"><Logo agent={session.thinker} />{session.title}</span><span className="row accent-foam"><Terminal size={14} /> Open in WezTerm</span></button>)}</section>}
    <section className="stack"><h2 className="eyebrow">LIVE WEZTERM PANES</h2>
      {!panes.length && <p className="glass muted">No active WezTerm panes detected. Click Launch above to start WezTerm.</p>}
      {panes.map(pane => <button className="glass spread" aria-pressed={selected === pane.pane_id} key={pane.pane_id}
        onClick={() => { setSelected(pane.pane_id); void command({ cmd: "wezterm_focus", pane_id: pane.pane_id }); }}>
        <span className="stack"><strong>{pane.title}</strong><small className="mono muted">{pane.cwd}</small></span><span className="mono muted">pane #{pane.pane_id}</span>
      </button>)}</section>
  </Page>;
}

export function Plugins({ items, update, command }: { items: Plugin[]; update: (items: Plugin[]) => void; command: Command }) {
  const [url, setUrl] = useState("");
  return <Page title="Plugins" subtitle="Installed plugins & skills · toggle on/off or remove">
    <form className="glass row" onSubmit={async event => {
      event.preventDefault();
      const match = /^https:\/\/github\.com\/[\w.-]+\/([\w.-]+)\/?$/i.exec(url.trim());
      if (!match) return;
      const plugin: Plugin = { id: crypto.randomUUID(), url: url.trim(), name: match[1].replace(/\.git$/, ""), status: "installing", enabled: true };
      update([...items, plugin]);
      setUrl("");
      if (!await command({ cmd: "install_plugin", id: plugin.id, url: plugin.url, name: plugin.name })) {
        update([...items, { ...plugin, status: "failed" }]);
      }
    }}><input className="grow" type="url" aria-label="GitHub repository URL" placeholder="https://github.com/owner/repository" required
      pattern="https://github\.com/[^/]+/[^/]+/?" value={url} onChange={event => setUrl(event.target.value)} />
      <button className="primary"><Plus size={14} /> Install</button></form>
    {!items.length && <div className="glass empty-panel"><h2>No plugins installed</h2><p className="muted">Paste a GitHub repo link above to install a plugin.</p></div>}
    {items.map(item => <article className="glass spread" key={item.id}>
      <div className="stack"><strong>{item.name} <span className="badge">{item.status}</span></strong>
        <p className="muted mono">{item.url}</p>{item.summary && <p className="muted">{item.summary}</p>}</div>
      <div className="row"><input type="checkbox" role="switch" aria-label={`Enable ${item.name}`} checked={item.enabled}
        onChange={event => update(items.map(plugin => plugin.id === item.id ? { ...plugin, enabled: event.target.checked } : plugin))} />
        <button className="icon accent-love" aria-label={`Remove ${item.name}`} disabled={item.status === "installing"}
          onClick={() => update(items.filter(plugin => plugin.id !== item.id))}><Trash2 size={14} /></button></div>
    </article>)}
  </Page>;
}

export function Obsidian({ catalog, vault, command }: { catalog?: Catalog; vault?: Vault; command: Command }) {
  const [query, setQuery] = useState("");
  return <Page title="Obsidian" subtitle="Search your workspace memory" actions={<input type="checkbox" role="switch" aria-label="Obsidian memory"
    checked={catalog?.obsidian_enabled ?? false} onChange={event => void command({ cmd: "set_obsidian", enabled: event.target.checked })} />}>
    {catalog?.obsidian_enabled && <><form className="glass row" onSubmit={event => {
      event.preventDefault(); if (query.trim()) void command({ cmd: "search_vault", query: query.trim() });
    }}><input className="grow" aria-label="Search vault" placeholder="Search vault…" value={query} onChange={event => setQuery(event.target.value)} />
      <button disabled={!query.trim()}>Search</button></form>
      {vault?.query === query.trim() && (vault.error ? <p className="accent-love">{vault.error}</p> : vault.results.length
        ? vault.results.map((item, index) => <article className="glass stack" key={`${item.path}-${index}`}>
          <strong>{item.title}{item.heading !== item.title && item.heading ? ` · ${item.heading}` : ""}</strong>
          <small className="mono muted">{item.path}</small><p>{item.preview}</p>
        </article>) : <p className="muted">No matching notes.</p>)}</>}
  </Page>;
}
