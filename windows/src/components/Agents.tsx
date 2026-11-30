import type { Agent, Catalog, Command, Quota } from "../types";
import { modes } from "../types";
import { Logo, Page } from "./Chrome";
import { RefreshCw } from "lucide-react";
import { useEffect, useState } from "react";

export function AgentOptions({ agents }: { agents: Agent[] }) {
  return <>{agents.map(agent => <option key={agent.id} value={agent.id}>{agent.name}</option>)}</>;
}

export function ModelEffort({ agent, command, model = agent.model, effort = agent.effort, onModel, onEffort }: {
  agent: Agent; command?: Command; model?: string; effort?: string;
  onModel?: (id: string) => void; onEffort?: (id: string) => void;
}) {
  const efforts = agent.models.find(option => option.id === model)?.efforts ?? [];
  return <>
    <label>Model<select value={model} onChange={event => {
      const value = event.target.value;
      if (onModel) onModel(value);
      else void command?.({ cmd: "set_model", agent: agent.id, model: value });
    }}>
      {!agent.models.some(option => option.id === model) && <option value={model}>{model || "Default"}</option>}
      {agent.models.map(option => <option key={option.id} value={option.id}>{option.label || option.id}</option>)}
    </select></label>
    <label>Effort<select value={effort} onChange={event => {
      const value = event.target.value;
      if (onEffort) onEffort(value);
      else void command?.({ cmd: "set_effort", agent: agent.id, effort: value });
    }}>
      {!efforts.includes(effort) && <option value={effort}>{effort || "Default"}</option>}
      {efforts.map(value => <option key={value}>{value}</option>)}
    </select></label>
  </>;
}

export function ThinkerOptions({ catalog, command }: { catalog?: Catalog; command: Command }) {
  const agent = catalog?.agents.find(item => item.id === catalog.thinker);
  return <div className="settings">
    <label>Thinker<select value={catalog?.thinker ?? ""} onChange={event => void command({ cmd: "set_thinker", agent: event.target.value })}>
      <AgentOptions agents={catalog?.agents ?? []} />
    </select></label>
    {agent && <ModelEffort agent={agent} command={command} />}
    <div className="segmented" aria-label="Mode">
      {modes.map(mode => <button key={mode} type="button" aria-pressed={catalog?.mode === mode}
        onClick={() => void command({ cmd: "set_mode", mode })}>{mode}</button>)}
    </div>
    {catalog?.agents.some(item => item.id === "codex2") && <div className="segmented" aria-label="Codex account">
      {["codex", "codex2"].map((id, index) => <button key={id} type="button" aria-pressed={catalog.thinker === id}
        onClick={() => void command({ cmd: "set_thinker", agent: id })}>Acct {index + 1}</button>)}
    </div>}
  </div>;
}

export function Access({ write, toggle }: { write: boolean; toggle: () => void }) {
  return <button type="button" className="pill access" aria-label="Write access" aria-pressed={write} onClick={toggle}>{write ? "RW" : "RO"}</button>;
}

export function Roster({ catalog, command }: { catalog?: Catalog; command: Command }) {
  return <Page title="Agents & Orchestration" subtitle="Configure Thinker, Workers, models, effort, and write permissions">
    <section className="glass stack" data-agent={catalog?.thinker}>
      <div className="spread"><h2 className="eyebrow role-thinker"><Logo agent={catalog?.thinker} /> THINKER</h2>
        <Access write={catalog?.thinker_write ?? false} toggle={() => void command({ cmd: "set_thinker", write: !catalog?.thinker_write })} /></div>
      <ThinkerOptions catalog={catalog} command={command} />
    </section>
    <h2 className="eyebrow role-worker">WORKERS</h2>
    <div className="grid agents-grid">{catalog?.agents.map(agent => <article key={agent.id} className="glass stack" data-agent={agent.id}>
      <header className="spread"><h2><Logo agent={agent.id} /> {agent.name}</h2>
        <input type="checkbox" role="switch" aria-label={`Enable ${agent.name}`} checked={agent.worker}
          onChange={event => void command({ cmd: "set_worker", agent: agent.id, enabled: event.target.checked })} />
      </header>
      <p className="muted">{agent.specialization}</p>
      <div className="settings"><ModelEffort agent={agent} command={command} /></div>
      <Access write={agent.write} toggle={() => void command({ cmd: "set_worker", agent: agent.id, write: !agent.write })} />
    </article>)}</div>
  </Page>;
}

export function Meter({ catalog, snapshots, command }: { catalog?: Catalog; snapshots: Quota[]; command: Command }) {
  const [now, setNow] = useState(Date.now() / 1000);
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now() / 1000), 1000);
    return () => window.clearInterval(timer);
  }, []);
  const providers = catalog?.agents ?? [];
  const name = (id: string) => providers.find(agent => agent.id === id)?.name ?? id;
  const known = snapshots.filter(snapshot => snapshot.used.some(value => value !== null));
  const peak = (quota: Quota) => Math.max(...quota.used.map(value => value ?? 0));
  const highest = (index: number) => known.filter(quota => quota.used[index] != null)
    .sort((a, b) => (b.used[index] ?? 0) - (a.used[index] ?? 0))[0];
  const kpis = [
    ["HEALTHY", `${known.filter(quota => peak(quota) < 65).length} / ${snapshots.length || providers.length}`, "Under 65% peak"],
    ["NEAR LIMIT", known.filter(quota => peak(quota) >= 85).length, "At or above 85%"],
    ...[0, 1].map(index => {
      const quota = highest(index);
      return [index === 0 ? "PEAK 5H WINDOW" : "PEAK 7D WINDOW",
        quota ? `${Math.round(quota.used[index] ?? 0)}%` : "—", quota ? name(quota.id) : "No data"];
    }),
  ];
  return <Page title={<>Agent Meter <span className="badge accent-foam">LIVE QUOTA</span></>}
    subtitle="Expanded 5-hour & 7-day rate-limit usage across Gemini, Claude, and Codex accounts"
    actions={<button onClick={() => void command({ cmd: "read_quota" })}><RefreshCw size={13} /> Refresh</button>}>
    <div className="grid kpi-grid">{kpis.map(([label, value, detail]) => <article className="glass stack" key={label}>
      <span className="eyebrow">{label}</span><strong className="kpi">{value}</strong><span className="muted">{detail}</span>
    </article>)}</div>
    <div className="grid meter-grid">{providers.map(agent => {
      const quota = snapshots.find(snapshot => snapshot.id === agent.id);
      return <article className="glass stack" key={agent.id} data-agent={agent.id}>
        <header className="spread"><h2><Logo agent={agent.id} size={26} /> {agent.name}</h2>
          {agent.id === catalog?.thinker ? <span className="badge accent-foam">Active Thinker</span>
            : <button className="pill" onClick={() => void command({ cmd: "set_thinker", agent: agent.id })}>Use as Thinker</button>}</header>
        {["5-Hour Window", "7-Day Window"].map((label, index) => {
          const used = quota?.used[index], reset = quota?.resets[index];
          const mins = reset == null ? 0 : Math.max(0, Math.ceil((reset - now) / 60));
          return <div className="quota-window stack" key={label}>
            <div className="spread"><strong>{label}</strong><span className="mono muted">{used == null ? "N/A" : `${Math.round(used)}% used · ${Math.max(0, 100 - Math.round(used))}% left`}</span></div>
            <progress aria-label={label} className={used != null && used >= 85 ? "accent-love" : used != null && used >= 65 ? "accent-gold" : "accent-foam"}
              value={used ?? 0} max={100} />
            <small className="muted" title={reset ? new Date(reset * 1000).toLocaleString() : undefined}>
              {mins ? `Resets in ${Math.floor(mins / 60)}h ${mins % 60}m` : "No active reset window"}
            </small>
          </div>;
        })}
      </article>;
    })}</div>
  </Page>;
}
