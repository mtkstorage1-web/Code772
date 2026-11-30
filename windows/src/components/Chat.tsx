import { ArrowDown, ArrowUp, ArrowUpRight, Code, File, GitFork, Plus, Square, Terminal, X } from "lucide-react";
import { invoke } from "@tauri-apps/api/core";
import { ComponentPropsWithoutRef, FormEvent, useEffect, useLayoutEffect, useRef, useState } from "react";
import Markdown from "react-markdown";
import gfm from "remark-gfm";
import type { Activity, Attachment, Catalog, Command, Tab, View } from "../types";
import { modes } from "../types";
import { Access, ThinkerOptions } from "./Agents";
import { Logo, views } from "./Chrome";

const markdownPlugins = [gfm];
function CodeCard({ children }: ComponentPropsWithoutRef<"pre">) {
  const code = children as { props?: { children?: string; className?: string } };
  const [copied, setCopied] = useState(false);
  return <div className="code-card">
    <div className="spread"><span className="mono">{code?.props?.className?.replace("language-", "") || "code"}</span>
      <button className="icon" onClick={async () => {
        await navigator.clipboard.writeText(code.props?.children ?? "");
        setCopied(true);
      }}>{copied ? "Copied" : "Copy"}</button></div><pre>{children}</pre>
  </div>;
}
const markdownComponents = { pre: CodeCard };

export function ToolLog({ activity }: { activity: Activity[] }) {
  return <div className="tool-log">{activity.map((item, index) => <details className="tool-card" key={index}>
    <summary><Code size={13} /> {item.label} <span>{item.text.split("\n")[0]}</span></summary>
    <pre>{item.text}{item.files?.length ? "\n" + item.files.join("\n") : ""}</pre>
  </details>)}</div>;
}

function Attachments({ items, remove }: { items: Attachment[]; remove?: (path: string) => void }) {
  const [preview, setPreview] = useState<Attachment>();
  return <div className="attachment-strip">{items.map(item => <div className="attachment" key={item.path}>
    <button type="button" className="icon" onClick={() => setPreview(item)}>
      {item.kind === "image" && item.preview ? <img src={item.preview} alt="" /> : <File size={18} />}
      <span><b>{item.name}</b><small>{item.kind === "folder" ? "Folder" : `${Math.max(1, Math.round(item.size / 1024))} KB`}</small></span>
    </button>
    {remove && <button type="button" className="icon" aria-label={`Remove ${item.name}`} onClick={() => remove(item.path)}><X size={12} /></button>}
  </div>)}
  {preview && <div className="preview-scrim" onClick={() => setPreview(undefined)}>
    <div className="glass preview" role="dialog" aria-modal="true" aria-label={preview.name} onClick={event => event.stopPropagation()}>
      <header className="spread"><strong>{preview.name}</strong><button type="button" className="icon" aria-label="Close preview" onClick={() => setPreview(undefined)}><X size={16} /></button></header>
      {preview.preview && (preview.kind === "video" ? <video src={preview.preview} controls /> : <img src={preview.preview} alt={preview.name} />)}
      <small className="mono muted">{preview.name}</small>
    </div>
  </div>}</div>;
}

export function Transcript({ tab, catalog, connected, open, showNodes, launch }: {
  tab: Tab; catalog?: Catalog; connected: boolean; open: (view: View) => void; showNodes: () => void; launch: () => void;
}) {
  const viewport = useRef<HTMLDivElement>(null);
  const [following, setFollowing] = useState(true);
  const scrollBottom = () => {
    const element = viewport.current;
    if (element) element.scrollTop = element.scrollHeight;
  };
  useLayoutEffect(() => {
    if (following) scrollBottom();
  }, [tab.messages, tab.activity, following, tab.id]);
  const thinkers = tab.nodes.filter(node => node.role === "Thinker");
  const agents = thinkers.map(node => node.agent);
  const agentName = (id?: string) => catalog?.agents.find(agent => agent.id === id)?.name || id;
  const active = tab.messages.filter(message => message.streaming);
  const chatMessages = tab.messages.filter(message => !message.worker);
  const taskLive = tab.tasks.filter(task => /pending|running|queued|progress/i.test(task.status));
  return <div className="transcript-frame">
    {(active.length > 0 || taskLive.length > 0) && <div className="activity-strip glass">
      <div className="row"><i className="pulse" /><strong>{tab.phase || "Working"}</strong>
        {active.map(message => <Logo agent={message.agent} size={15} key={message.stream_id} />)}
        <span className="muted">· {tab.activity.filter(item => !["Thinking", "Status", "Result"].includes(item.label)).length} tool calls</span></div>
      <button className="icon muted" onClick={() => open("tasks")}>Tasks <ArrowUpRight size={12} /></button>
    </div>}
    <div className={`transcript ${active.length || taskLive.length ? "with-activity" : ""}`} ref={viewport} onScroll={event => {
      const element = event.currentTarget;
      setFollowing(element.scrollHeight - element.scrollTop - element.clientHeight < 80);
    }}>
      {tab.messages.length === 0 && <div className="welcome">
        <div className="row">{agents.length ? agents.map((agent, index) => <Logo agent={agent} size={32} key={index} />) : <Terminal size={30} className="accent-foam" />}</div>
        <h1>{agents.length ? "code772" : "code772 Terminal"}</h1>
        <p className="mono">{agents.length ? `${agents.map(agentName).join(" + ").toUpperCase()} (${agents.length === 1 ? "THINKER" : `${agents.length} THINKERS`}) · ${catalog?.mode.toUpperCase()}` : catalog?.cwd}</p>
        {!connected ? <p className="muted">Connecting to the Python bridge…</p> : !agents.length && <>
          <p className="muted">Running in normal terminal mode. Add a Thinker in Nodes to enable AI chat alongside terminal commands.</p>
          <div className="row"><button className="pill primary" onClick={launch}><Terminal size={14} /> Open in WezTerm</button>
            <button className="pill accent-iris" onClick={showNodes}><Plus size={14} /> Add AI Agents</button></div>
        </>}
      </div>}
      {chatMessages.map((message, index) => <article className="message" data-role={message.role} data-agent={message.agent} key={index}>
        {message.role === "assistant" && <header className="row">
          <span className="avatar"><Logo agent={message.agent} size={19} /></span>
          <strong>{agentName(message.agent)}</strong><span className="badge role-thinker">
            Thinker
          </span>{message.streaming && <i className="pulse" />}
        </header>}
        {message.role === "assistant" && message.stream_id && <ToolLog activity={message.activity ?? []} />}
        {message.attachments?.length ? <Attachments items={message.attachments} /> : null}
        {message.role === "user" && message.text && <div className="prompt"><span>&gt;</span><p>{message.text}</p></div>}
        {message.role === "assistant" && <div className="markdown">
          {message.text ? <Markdown remarkPlugins={markdownPlugins} components={markdownComponents} skipHtml>{message.text}</Markdown>
            : !message.streaming && <span className="mono muted">No response returned (check quota, model availability, or Tasks log).</span>}
          {message.streaming && <i className="cursor" />}
        </div>}
        {message.role.startsWith("shell_") && <pre>{message.text}</pre>}
      </article>)}
    </div>
    {tab.messages.length > 0 && <button className="jump dock-button" aria-label="Scroll to bottom" data-following={following}
      onClick={() => { setFollowing(true); scrollBottom(); }}><ArrowDown size={16} /></button>}
  </div>;
}

export function Composer({ tab, catalog, connected, command, send, cancel, open, showNodes, launch, error, active }: {
  tab: Tab; catalog?: Catalog; connected: boolean; active: boolean; command: Command; send: (text: string, items: Attachment[], terminal: boolean) => Promise<boolean>;
  cancel: () => Promise<boolean>; open: (view: View) => void; showNodes: () => void; launch: () => void; error: (text: string) => void;
}) {
  const [draft, setDraft] = useState("");
  const [items, setItems] = useState<Attachment[]>([]);
  const [terminal, setTerminal] = useState(false);
  const [settings, setSettings] = useState(false);
  const [index, setIndex] = useState(0);
  const [dismissed, setDismissed] = useState("");
  const [loading, setLoading] = useState(false);
  const [dragging, setDragging] = useState(false);
  const [cancelling, setCancelling] = useState(false);
  const input = useRef<HTMLTextAreaElement>(null);
  const thinkerNode = tab.nodes.find(node => node.role === "Thinker");
  const thinker = catalog?.agents.find(agent => agent.id === (thinkerNode?.agent ?? catalog.thinker));
  const shell = terminal || !thinkerNode;
  const token = /(?:^|\s)(\/[^\s]*(?: [^\s]*)?)$/.exec(draft)?.[1];
  const options = [
    ...modes.map(mode => ({ title: `Mode: ${mode}`, hint: "mode", run: () => void command({ cmd: "set_mode", mode }) })),
    ...(thinker?.models ?? []).map(model => ({ title: `Model: ${model.label}`, hint: `model ${model.short}`, run: () => void command({ cmd: "set_model", agent: thinker?.id, model: model.id }) })),
    { title: shell ? "Talk to Agents" : "Talk to Terminal", hint: "target input", run: () => { if (!thinkerNode && !terminal) showNodes(); else setTerminal(!terminal); } },
    ...views.map(view => ({ title: `Go to ${view.label}`, hint: "view open", run: () => open(view.id) })),
    { title: "Node Setup", hint: "agents workers write permissions", run: showNodes },
  ].filter(option => token?.slice(1).toLowerCase().split(" ").every(word => `${option.title} ${option.hint}`.toLowerCase().includes(word)));
  const visible = Boolean(token && draft !== dismissed && options.length);
  const select = (selected: number) => {
    setDraft(value => value.slice(0, value.length - (token?.length ?? 0)));
    setIndex(0);
    options[selected]?.run();
    input.current?.focus();
  };
  useEffect(() => { if (!tab.busy) setCancelling(false); }, [tab.busy]);

  function add(attachments: Attachment[]) {
    setItems(previous => [...previous, ...attachments.filter(item => !previous.some(old => old.path === item.path))]);
  }

  async function pick() {
    try {
      add(await invoke<Attachment[]>("pick_attachments", { cwd: catalog?.cwd }));
    } catch (failure) {
      error(String(failure));
    }
  }

  async function paste(files: File[]) {
    setLoading(true);
    try {
      for (const file of files) {
        if (file.size > 50 * 1024 * 1024) throw new Error("Pasted attachments must be 50 MB or smaller. Use Attach files for larger files.");
        const kind = file.type.startsWith("image/") ? "image" : file.type.startsWith("video/") ? "video" : "file";
        const item = await invoke<Attachment>("stage_attachment", await file.arrayBuffer(), {
          headers: { "x-attachment-name": file.name.replace(/[^a-zA-Z0-9_. -]/g, "_"), "x-attachment-kind": kind },
        });
        item.name = file.name;
        add([{ ...item, preview: item.kind === "image" || item.kind === "video" ? URL.createObjectURL(file) : undefined }]);
      }
    } catch (failure) {
      error(String(failure));
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    if (!active) return;
    let live = true;
    const listener = (event: Event) => {
      const paths = (event as CustomEvent<string[]>).detail;
      void invoke<Attachment[]>("describe_attachments", { paths }).then(attachments => {
        if (live) add(attachments);
      }).catch(failure => { if (live) error(String(failure)); });
    };
    window.addEventListener("code772-attachment-drop", listener);
    return () => { live = false; window.removeEventListener("code772-attachment-drop", listener); };
  }, [active, error]);

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (visible) { select(index); return; }
    const text = draft.trim();
    if ((!text && !items.length) || !connected || tab.busy || loading) return;
    setLoading(true);
    try {
      if (await send(text, items, shell)) {
        setDraft(previous => previous === draft ? "" : previous);
        setItems(previous => previous.filter(item => !items.some(sent => item.path === sent.path)));
      }
    } finally { setLoading(false); }
  }

  const model = thinker?.models.find(model => model.id === (thinkerNode?.model || thinker.model));
  return <form className={`composer glass ${items.length ? "with-attachments" : ""} ${dragging ? "dragging" : ""}`}
    onSubmit={event => void submit(event)} onDragOver={event => { event.preventDefault(); setDragging(true); }}
    onDragLeave={() => setDragging(false)} onDrop={event => {
      event.preventDefault(); setDragging(false); void paste(Array.from(event.dataTransfer.files));
    }}>
    {visible && <div className="slash-menu glass" role="listbox" aria-label="Slash commands">
      <div className="spread mono muted"><span>{token}</span><span>↑↓ select · ↩ run · esc</span></div>
      {options.map((option, position) => <button key={option.title} type="button" role="option" aria-selected={position === index}
        onMouseEnter={() => setIndex(position)} onClick={() => select(position)}>{option.title}<small>{option.hint}</small></button>)}
    </div>}
    {items.length > 0 && <Attachments items={items} remove={path => setItems(previous => previous.filter(item => item.path !== path))} />}
    <div className="composer-row">
      <button type="button" className="circle" aria-label="Attach files" title="Attach files" onClick={() => void pick()}><Plus size={16} /></button>
      <button type="button" className="circle accent-iris" aria-label="Node Setup" title="Node Setup" onClick={showNodes}><GitFork size={15} /></button>
      <button type="button" className="circle accent-foam" aria-label="Open in WezTerm" title="Open in WezTerm" onClick={launch}><Terminal size={15} /></button>
      <textarea ref={input} aria-label="Message" rows={1} placeholder={shell ? `${catalog?.cwd.split(/[\\/]/).filter(Boolean).at(-1) ?? ""} $  Run terminal command...` : `Message ${thinker?.name ?? "the team"}...`}
        value={draft} onChange={event => { setDraft(event.target.value); setIndex(0); setDismissed(""); }}
        onPaste={event => {
          if (event.clipboardData.files.length) { event.preventDefault(); void paste(Array.from(event.clipboardData.files)); }
        }}
        onKeyDown={event => {
          if (event.nativeEvent.isComposing) return;
          if (visible && ["ArrowDown", "ArrowUp", "Tab", "Escape"].includes(event.key)) {
            event.preventDefault();
            if (event.key === "Escape") setDismissed(draft);
            else if (event.key === "Tab") select(index);
            else setIndex(previous => (previous + (event.key === "ArrowDown" ? 1 : options.length - 1)) % options.length);
          } else if (event.key === "Enter" && !event.shiftKey) {
            event.preventDefault(); event.currentTarget.form?.requestSubmit();
          }
        }} />
      {thinker && <div className="composer-settings">
        <button type="button" className="pill model-pill" aria-expanded={settings} onClick={() => setSettings(value => !value)}>
          <Logo agent={thinker.id} size={14} /> <span>{model?.short || thinker.display}</span> <b>· {catalog?.mode.toUpperCase()}</b>
        </button>
        {settings && <fieldset className="glass popover" disabled={!connected}><ThinkerOptions catalog={catalog} command={command} /></fieldset>}
      </div>}
      <button type="button" className="circle" title={shell ? "Talk to Agents" : "Talk to Terminal"}
        aria-label={shell ? "Talk to Agents" : "Talk to Terminal"} onClick={() => {
          if (!thinkerNode && !terminal) showNodes(); else setTerminal(value => !value);
        }}>{shell ? <Terminal size={14} /> : <Logo agent={thinker?.id} size={15} />}</button>
      <Access write={thinkerNode?.write ?? catalog?.thinker_write ?? false} toggle={() => void command({ cmd: "set_thinker", write: !(thinkerNode?.write ?? catalog?.thinker_write) })} />
      {tab.busy ? <button type="button" className="circle stop" title="Cancel turn" aria-label="Cancel turn" disabled={cancelling} onClick={async () => {
        setCancelling(true); if (!await cancel()) setCancelling(false);
      }}><Square size={14} fill="currentColor" /></button>
        : <button className="circle primary" title="Send" aria-label="Send" disabled={!connected || loading || (!draft.trim() && !items.length)}><ArrowUp size={18} /></button>}
    </div>
  </form>;
}
