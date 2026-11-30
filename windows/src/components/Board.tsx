import { GitFork, Link, Play, Plus, Save, Trash2, X } from "lucide-react";
import { useState } from "react";
import type { Agent, BoardNode, Catalog } from "../types";
import { readLocal } from "../state";
import { AgentOptions, ModelEffort } from "./Agents";
import { Logo, Page } from "./Chrome";

export type Preset = { id: string; name: string; nodes: BoardNode[] };
export const loadPresets = () => readLocal<Preset[]>("presets", []);
const boardWidth = 750;
const rowHeight = 130;
const laneCount = 5;
const lineY = (rank: number) => 140 + (rank - 1) * rowHeight;

export function Board({ catalog, nodes, change, run, disabled, busy, close }: {
  catalog?: Catalog; nodes: BoardNode[]; change: (nodes: BoardNode[]) => void;
  run: () => void; disabled: boolean; busy: boolean; close?: () => void;
}) {
  const [selected, setSelected] = useState("");
  const [source, setSource] = useState("");
  const [presets, setPresets] = useState(loadPresets);
  const agents = catalog?.agents ?? [];
  const patch = (id: string, values: Partial<BoardNode>) => change(nodes.map(node => node.id === id ? { ...node, ...values } : node));
  function add(agent: Agent, x?: number, rank?: number) {
    const lane = rank ?? (nodes.length ? 2 : 1);
    const id = crypto.randomUUID();
    change([...nodes, { id, agent: agent.id, role: nodes.length ? "Worker" : "Thinker", model: agent.model,
      thinking: agent.effort, write: false, rank: lane, x: x ?? 90 + nodes.filter(node => node.rank === lane).length % 4 * 175,
      y: lineY(lane), prompt: "", depends_on: [] }]);
    setSelected(id);
  }
  function link(target: BoardNode, from = source) {
    if (!from || from === target.id) return;
    const seen = new Set<string>();
    function depends(id: string): boolean {
      if (id === target.id) return true;
      if (seen.has(id)) return false;
      seen.add(id);
      return nodes.find(node => node.id === id)?.depends_on.some(depends) ?? false;
    }
    if (target.depends_on.includes(from)) patch(target.id, { depends_on: target.depends_on.filter(id => id !== from) });
    else if (!depends(from)) patch(target.id, { depends_on: [...target.depends_on, from] });
    setSource("");
  }
  const setSaved = (items: Preset[]) => {
    setPresets(items);
    localStorage.setItem("code772.presets", JSON.stringify(items));
  };
  const current = nodes.find(node => node.id === selected);
  const agent = agents.find(agent => agent.id === current?.agent);
  const xOf = (node: BoardNode) => Math.max(66, Math.min(boardWidth - 66, node.x));
  const yOf = (node: BoardNode) => lineY(node.rank);
  return <Page title="Agents & Orchestration" subtitle="Configure and connect the agents in your workflow"
    actions={<><button disabled={disabled || !nodes.length} onClick={() => change(nodes.map(node => ({ ...node, depends_on: [] })))}><GitFork size={14} /> Parallel</button>
      <button disabled={disabled || busy || !nodes.length} className="primary" onClick={run}><Play size={14} /> Run Workflow</button>{close && <button className="icon" onClick={close} aria-label="Close Node Setup"><X size={16} /></button>}</>}>
    <div className="glass board-palette row">{agents.map(agent => <button className="pill" data-agent={agent.id} draggable={!disabled} key={agent.id}
      disabled={disabled} onDragStart={event => event.dataTransfer.setData("application/x-code772-agent", agent.id)} onClick={() => add(agent)}>
      <Logo agent={agent.id} size={17} /> {agent.name} <Plus size={12} /></button>)}</div>
    <div className="board-scroll glass"><div className="board-canvas" style={{ width: boardWidth, height: lineY(laneCount) + 70 }}
      onDragOver={event => { if (!disabled) event.preventDefault(); }}
      onDrop={event => {
        event.preventDefault();
        const bounds = event.currentTarget.getBoundingClientRect();
        const x = Math.max(66, Math.min(boardWidth - 66, event.clientX - bounds.left));
        const rank = Math.max(1, Math.min(laneCount, Math.round((event.clientY - bounds.top - 140) / rowHeight) + 1));
        const id = event.dataTransfer.getData("application/x-code772-node");
        const provider = agents.find(agent => agent.id === event.dataTransfer.getData("application/x-code772-agent"));
        if (id) patch(id, { x, y: lineY(rank), rank });
        else if (provider) add(provider, x, rank);
      }}>
      {Array.from({ length: laneCount }, (_, index) => <div key={index} className="board-lane" style={{ top: lineY(index + 1) }}><span className="eyebrow">LINE {index + 1}{index === 0 ? " · MAIN" : ""}</span></div>)}
      <svg className="board-lines" width={boardWidth} height={lineY(laneCount) + 70} aria-hidden>
        {nodes.flatMap(node => node.depends_on.map(id => {
          const parent = nodes.find(item => item.id === id);
          if (!parent) return null;
          const y = (yOf(parent) + yOf(node)) / 2;
          return <path key={`${id}-${node.id}`} d={`M ${xOf(parent)} ${yOf(parent)} C ${xOf(parent)} ${y}, ${xOf(node)} ${y}, ${xOf(node)} ${yOf(node)}`} />;
        }))}
      </svg>
      {!nodes.length && <div className="board-empty"><GitFork size={30} /><h2>No Agents Configured</h2>
        <p>Drag an agent from the palette onto a line — or tap it to add. Add as many copies as you like.</p></div>}
      {nodes.map(node => <div className="board-node glass" key={node.id} data-agent={node.agent} data-selected={selected === node.id}
        style={{ left: xOf(node), top: yOf(node) }} draggable={!disabled}
        onDragStart={event => event.dataTransfer.setData("application/x-code772-node", node.id)}>
        <button className="icon" onClick={() => source ? link(node) : setSelected(value => value === node.id ? "" : node.id)}>
          <Logo agent={node.agent} size={16} /><strong>{agents.find(agent => agent.id === node.agent)?.name ?? node.agent}</strong>
        </button>
        <div className="spread"><span className={`badge role-${node.role.toLowerCase()}`}>{node.role}</span>
          <button className="icon" title="Connect to another node" aria-label="Connect to another node" aria-pressed={source === node.id}
            disabled={disabled} onClick={() => setSource(source === node.id ? "" : node.id)}><Link size={12} /></button></div>
      </div>)}
    </div></div>
    {current && <fieldset className="glass stack node-settings" disabled={disabled}>
      <div className="spread"><h2><Logo agent={current.agent} /> Configure Node</h2>
        <button className="icon accent-love" aria-label="Delete node" onClick={() => {
          change(nodes.filter(node => node.id !== current.id).map(node => ({ ...node, depends_on: node.depends_on.filter(id => id !== current.id) })));
          setSelected(""); setSource("");
        }}><Trash2 size={15} /></button></div>
      <div className="settings">
        <label>Provider / Agent<select value={current.agent} onChange={event => {
          const next = agents.find(agent => agent.id === event.target.value);
          if (next) patch(current.id, { agent: next.id, model: next.model, thinking: next.effort });
        }}><AgentOptions agents={agents} /></select></label>
        <label>Role<select value={current.role} onChange={event => patch(current.id, { role: event.target.value as BoardNode["role"] })}>
          <option>Thinker</option><option>Worker</option></select></label>
        <label>Permissions<select value={current.write ? "RW" : "RO"} onChange={event => patch(current.id, { write: event.target.value === "RW" })}>
          <option>RO</option><option>RW</option></select></label>
        {agent && <ModelEffort agent={agent} model={current.model} effort={current.thinking}
          onModel={model => patch(current.id, { model, thinking: agent.models.find(value => value.id === model)?.efforts[0] ?? "" })}
          onEffort={thinking => patch(current.id, { thinking })} />}
      </div>
      <label>Task / System Instructions<textarea rows={3} value={current.prompt} onChange={event => patch(current.id, { prompt: event.target.value })} /></label>
      <label>Extra Notes<textarea rows={2} value={(current.notes ?? []).join("\n")} onChange={event => patch(current.id, { notes: event.target.value.split("\n") })} /></label>
      {nodes.length > 1 && <div className="row"><span className="eyebrow">DEPENDS ON</span>{nodes.filter(node => node.id !== current.id).map(node =>
        <button key={node.id} className="pill" aria-pressed={current.depends_on.includes(node.id)} onClick={() => link(current, node.id)}>{node.agent} · Line {node.rank}</button>)}</div>}
    </fieldset>}
    <section className="glass stack">
      <div className="spread"><h2>Prebuilt Setups</h2><button disabled={!nodes.length} onClick={() => {
        const name = window.prompt("Setup name")?.trim();
        if (name) setSaved([...presets, { id: crypto.randomUUID(), name, nodes }]);
      }}><Save size={14} /> Save Current</button></div>
      {presets.length === 0 && <p className="muted">No prebuilt setups yet. Configure nodes and save one above.</p>}
      {presets.map(preset => <div className="spread" key={preset.id}><button disabled={disabled} onClick={() => change(preset.nodes)}>{preset.name} <span className="muted">{preset.nodes.length}</span></button>
        <button className="icon accent-love" aria-label={`Delete ${preset.name}`} onClick={() => setSaved(presets.filter(item => item.id !== preset.id))}><Trash2 size={14} /></button></div>)}
    </section>
  </Page>;
}
