import { invoke } from "@tauri-apps/api/core";
import { listen, type UnlistenFn } from "@tauri-apps/api/event";
import { useEffect, useReducer, useRef, useState, type FormEvent } from "react";
import mark from "../src-tauri/icons/128x128.png";

const modes = ["auto", "solo", "loop"] as const;
type Mode = (typeof modes)[number];
type Session = { id: string; title: string; preview: string; thinker: string; turns: number };
type Agent = {
  id: string; name: string; display: string; model: string; effort: string; worker: boolean;
  write: boolean; specialization: string; models: { id: string; efforts: string[] }[];
};
type Message = { role: string; text: string; agent?: string; stream_id?: string; streaming?: boolean };
type Activity = { label: string; text: string };
type Hit = { path: string; title: string; heading: string; preview: string };
type Catalog = {
  cwd: string; session_id: string; mode: Mode; thinker: string; thinker_write: boolean;
  obsidian_enabled: boolean; sessions: Session[]; agents: Agent[];
};
type Scoped = { session_id?: string };
type BridgeEvent = Scoped & (
  | ({ type: "ready" | "config_updated" } & Catalog)
  | { type: "sessions_list"; sessions: Session[] }
  | { type: "session_loaded"; session_id: string; messages: Message[] }
  | { type: "cleared"; session_id: string }
  | { type: "message_start"; stream_id: string; agent: string }
  | { type: "chunk"; stream_id: string; text: string }
  | { type: "message_end"; stream_id: string }
  | { type: "thinking" }
  | { type: "tool" | "tool_result"; text: string; tool?: string }
  | { type: "phase" | "status" | "error"; text: string }
  | { type: "task"; id: string; agent: string; status: string; error: string }
  | { type: "plan"; tasks: { id: string }[] }
  | { type: "turn_done" }
  | { type: "vault_results"; query: string; results: Hit[]; error?: string }
);
type State = {
  connection: "Connecting" | "Connected" | "Offline";
  catalog?: Catalog;
  sessions: Session[];
  sessionId?: string;
  messages: Message[];
  activity: Activity[];
  phase: string;
  error: string;
  busy: boolean;
  switching: boolean;
  vault?: Extract<BridgeEvent, { type: "vault_results" }>;
};
type Action = BridgeEvent
  | { type: "connect" }
  | { type: "offline"; message: string }
  | { type: "switch" }
  | { type: "prompt"; text: string }
  | { type: "send_failed"; text: string }
  | { type: "command_failed"; text: string };

const initial: State = {
  connection: "Connecting", sessions: [], messages: [], activity: [], phase: "",
  error: "", busy: false, switching: false,
};
const addActivity = (state: State, label: string, text: string) =>
  [...state.activity.slice(-79), { label, text }];

function reduce(state: State, action: Action): State {
  if ("session_id" in action && action.session_id && action.session_id !== state.sessionId
      && !["ready", "config_updated", "session_loaded", "cleared"].includes(action.type)) {
    return state;
  }
  switch (action.type) {
    case "connect":
      return { ...state, connection: "Connecting", error: "" };
    case "offline":
      return { ...state, connection: "Offline", error: action.message, phase: "", busy: false, switching: false,
        messages: state.messages.map((message) => ({ ...message, streaming: false })) };
    case "ready":
      return { ...initial, connection: "Connected", catalog: action,
        sessions: action.sessions, sessionId: action.session_id };
    case "config_updated":
      return { ...state, catalog: action, sessions: action.sessions,
        vault: action.obsidian_enabled ? state.vault : undefined };
    case "sessions_list":
      return { ...state, sessions: action.sessions };
    case "switch":
      return { ...state, switching: true, error: "" };
    case "session_loaded":
    case "cleared":
      return { ...state, sessionId: action.session_id,
        messages: action.type === "session_loaded" ? action.messages : [],
        switching: false, busy: false, activity: [], phase: "", error: "" };
    case "prompt":
      return { ...state, busy: true, error: "", phase: "Starting turn", activity: [],
        messages: [...state.messages, { role: "user", text: action.text }] };
    case "send_failed":
      return { ...state, busy: false, phase: "", error: action.text, messages: state.messages.slice(0, -1) };
    case "command_failed":
    case "error":
      return { ...state, error: action.text, switching: false };
    case "message_start":
      return { ...state, messages: [...state.messages, {
        role: "assistant", text: "", agent: action.agent, stream_id: action.stream_id, streaming: true,
      }] };
    case "chunk":
    case "message_end":
      return { ...state, messages: state.messages.map((message) => message.stream_id === action.stream_id
        ? action.type === "chunk" ? { ...message, text: message.text + action.text } : { ...message, streaming: false }
        : message) };
    case "thinking":
      return { ...state, phase: "Thinking" };
    case "phase":
      return { ...state, phase: action.text };
    case "status":
      return { ...state, activity: addActivity(state, "Status", action.text) };
    case "tool":
    case "tool_result":
      return { ...state, activity: addActivity(state, action.type === "tool" ? action.tool || "Tool" : "Result", action.text) };
    case "plan":
      return { ...state, activity: addActivity(state, "Plan", action.tasks.map((task) => task.id).join(", ")) };
    case "task":
      return { ...state, activity: addActivity(state, action.agent, `${action.id} · ${action.status}${action.error ? ` · ${action.error}` : ""}`) };
    case "turn_done":
      return { ...state, busy: false, phase: "", messages: state.messages.map((message) =>
        message.streaming ? { ...message, streaming: false } : message) };
    case "vault_results":
      return { ...state, vault: action };
  }
}

type Payload = { cmd: string; [key: string]: string | boolean | undefined };
const send = (payload: Payload) => invoke<void>("send_bridge_command", { payload });

export default function App() {
  const [state, dispatch] = useReducer(reduce, initial);
  const [draft, setDraft] = useState("");
  const [query, setQuery] = useState("");
  const [searched, setSearched] = useState("");
  const [searchPending, setSearchPending] = useState(false);
  const [cancelling, setCancelling] = useState(false);
  const transcript = useRef<HTMLDivElement>(null);
  const followTail = useRef(true);
  const canSend = state.connection === "Connected" && !state.switching;
  const catalog = state.catalog;
  const thinker = catalog?.agents.find((agent) => agent.id === catalog.thinker);
  const efforts = thinker ? [...new Set([
    ...(thinker.models.find((model) => model.id === thinker.model)?.efforts ?? []),
    ...(thinker.effort ? [thinker.effort] : []),
  ])] : [];
  const current = state.sessions.find((session) => session.id === state.sessionId);

  useEffect(() => {
    const listeners: UnlistenFn[] = [];
    let disposed = false;
    function keep(unlisten: UnlistenFn) {
      if (disposed) unlisten();
      else listeners.push(unlisten);
    }

    async function connect() {
      try {
        keep(await listen<BridgeEvent>("bridge-event", ({ payload }) => dispatch(payload)));
        keep(await listen<{ message: string; detail: string; stopped?: boolean }>("bridge-exit", ({ payload }) => {
          if (!payload.stopped) dispatch({ type: "offline", message: [payload.message, payload.detail].filter(Boolean).join("\n") });
        }));
        if (!disposed) await invoke("start_bridge");
      } catch (error) {
        if (!disposed) dispatch({ type: "offline", message: String(error) });
      }
    }

    void connect();
    return () => {
      disposed = true;
      listeners.forEach((unlisten) => unlisten());
    };
  }, []);

  useEffect(() => {
    if (state.connection === "Connected") void command({ cmd: "list_sessions" });
  }, [state.connection]);

  useEffect(() => {
    followTail.current = true;
  }, [state.sessionId]);

  useEffect(() => {
    if (transcript.current && followTail.current) transcript.current.scrollTop = transcript.current.scrollHeight;
  }, [state.messages, state.activity, state.phase, state.sessionId]);

  useEffect(() => {
    if (!state.busy) setCancelling(false);
  }, [state.busy]);

  useEffect(() => {
    if (state.vault?.query === searched || !catalog?.obsidian_enabled || state.connection !== "Connected") {
      setSearchPending(false);
    }
  }, [catalog?.obsidian_enabled, searched, state.connection, state.vault]);

  async function command(payload: Payload) {
    try {
      await send(payload);
      return true;
    } catch (error) {
      dispatch({ type: "command_failed", text: String(error) });
      return false;
    }
  }

  async function restart() {
    dispatch({ type: "connect" });
    try {
      await invoke("stop_bridge");
      await invoke("start_bridge");
    } catch (error) {
      dispatch({ type: "offline", message: String(error) });
    }
  }

  async function submitPrompt(event: FormEvent) {
    event.preventDefault();
    const text = draft.trim();
    if (!text || !canSend || state.busy || !state.sessionId) return;
    followTail.current = true;
    dispatch({ type: "prompt", text });
    setDraft("");
    try {
      await send({ cmd: "send", session_id: state.sessionId, text });
    } catch (error) {
      dispatch({ type: "send_failed", text: String(error) });
      setDraft((value) => value || text);
    }
  }

  async function search(event: FormEvent) {
    event.preventDefault();
    const text = query.trim();
    if (!text || !canSend || !catalog?.obsidian_enabled || searchPending) return;
    setSearched(text);
    setSearchPending(true);
    if (!await command({ cmd: "search_vault", query: text })) setSearchPending(false);
  }

  function switchSession(id?: string) {
    dispatch({ type: "switch" });
    void command(id ? { cmd: "load_session", id } : { cmd: "new_session" });
  }

  async function cancel() {
    setCancelling(true);
    if (!await command({ cmd: "cancel", session_id: state.sessionId })) setCancelling(false);
  }

  const hits = state.vault?.query === searched ? state.vault : undefined;

  return (
    <div className="cockpit">
      <header className="topbar">
        <div className="brand"><img src={mark} alt="" width="32" height="32" />Code772</div>
        <span className="workspace" title={catalog?.cwd}>{catalog?.cwd || "Workspace unavailable"}</span>
        <div className="modes" role="group" aria-label="Orchestration mode">
          {modes.map((mode) => <button key={mode} disabled={!canSend}
            aria-pressed={catalog?.mode === mode} onClick={() => void command({ cmd: "set_mode", mode })}>{mode}</button>)}
        </div>
        <div className="connection">
          <span className="connection-text" data-state={state.connection} role="status">{state.connection}</span>
          <button disabled={state.connection === "Connecting"} onClick={() => void restart()}>Restart bridge</button>
        </div>
      </header>

      <main className="layout">
        <aside className="sidebar sessions-pane" aria-label="Sessions and memory">
          <section>
            <div className="section-head">
              <h2>Sessions</h2>
              <button className="new-session" disabled={!canSend || state.busy} onClick={() => switchSession()}>+ New session</button>
            </div>
            <ul className="sessions">
              {state.sessions.map((session) => <li key={session.id}>
                <button className="session" aria-current={session.id === state.sessionId ? "true" : undefined}
                  disabled={!canSend || state.busy} onClick={() => { if (session.id !== state.sessionId) switchSession(session.id); }}>
                  <strong>{session.title || "Untitled session"}</strong>
                  <span>{session.preview || `${session.turns} ${session.turns === 1 ? "turn" : "turns"}`}</span>
                </button>
              </li>)}
            </ul>
            {!state.sessions.length && <p className="muted">No saved sessions</p>}
          </section>
          <section className="memory">
            <div className="section-head">
              <h2>Obsidian memory</h2>
              <label className="switch">
                <input type="checkbox" role="switch" aria-label="Obsidian memory" checked={catalog?.obsidian_enabled ?? false}
                  disabled={!canSend} onChange={(event) => {
                    setSearched("");
                    void command({ cmd: "set_obsidian", enabled: event.target.checked });
                  }} />
                <span />
              </label>
            </div>
            {catalog?.obsidian_enabled && <>
              <form className="search" onSubmit={(event) => void search(event)}>
                <input aria-label="Search vault" placeholder="Search vault" value={query}
                  onChange={(event) => setQuery(event.target.value)} />
                <button disabled={!canSend || !query.trim() || searchPending}>Search</button>
              </form>
              <div className="vault-results" aria-live="polite">
                {searchPending ? <p className="muted">Searching…</p> : hits && (
                  hits.error ? <p className="error">{hits.error}</p> : hits.results.length
                    ? <ul>{hits.results.map((hit, index) => <li key={`${hit.path}-${index}`}>
                        <strong>{hit.title}{hit.heading && hit.heading !== hit.title ? ` · ${hit.heading}` : ""}</strong>
                        <small title={hit.path}>{hit.path}</small>
                        <p>{hit.preview}</p>
                      </li>)}</ul>
                    : <p className="muted">No matching notes</p>
                )}
              </div>
            </>}
          </section>
        </aside>

        <section className="conversation" aria-label="Conversation">
          <div className="conversation-head">
            <h1>{current?.title || "New session"}</h1>
            {state.phase && <span role="status" className="phase">{state.phase}</span>}
          </div>
          <div className="transcript" ref={transcript} onScroll={(event) => {
            const element = event.currentTarget;
            followTail.current = element.scrollHeight - element.scrollTop - element.clientHeight < 72;
          }}>
            {!state.messages.length && <div className="empty">
              <img src={mark} alt="" width="48" height="48" />
              <p>{state.connection === "Connected" ? "Send a message to start the session." : state.connection === "Connecting"
                ? "Connecting to the Python bridge…" : "Restart the bridge to reconnect."}</p>
            </div>}
            {state.messages.map((message, index) => <article className="message" data-role={message.role} key={index}>
              <h3>{message.role === "user" ? "You" : catalog?.agents.find((agent) => agent.id === message.agent)?.name
                || message.agent || message.role}</h3>
              <div className="message-text">{message.text}{message.streaming && <span className="cursor" aria-label="Streaming" />}</div>
            </article>)}
            {state.activity.length > 0 && <details className="activity">
              <summary>Activity · {state.activity.at(-1)?.label}</summary>
              <ul>{state.activity.map((item, index) => <li key={index}><strong>{item.label}</strong><div>{item.text}</div></li>)}</ul>
            </details>}
          </div>
          <form className="composer" onSubmit={(event) => void submitPrompt(event)}>
            {state.error && <div className="error" role="alert">{state.error}</div>}
            <textarea aria-label="Message" placeholder="Message the team…" value={draft} rows={3}
              onChange={(event) => setDraft(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
                  event.preventDefault();
                  event.currentTarget.form?.requestSubmit();
                }
              }} />
            <div className="composer-bar">
              <span className="muted">Enter to send · Shift+Enter for a new line</span>
              {state.busy
                ? <button type="button" disabled={!canSend || cancelling} onClick={() => void cancel()}>{cancelling ? "Cancelling…" : "Cancel turn"}</button>
                : <button className="primary" disabled={!canSend || !draft.trim()}>Send <span aria-hidden="true">↑</span></button>}
            </div>
          </form>
        </section>

        <aside className="sidebar roster" aria-label="Agent roster">
          <h2>Agent roster</h2>
          <section className="thinker">
            <div className="section-head"><h3>Thinker</h3>
              <button className="access" aria-label="Thinker write access" aria-pressed={catalog?.thinker_write ?? false}
                disabled={!canSend} onClick={() => void command({ cmd: "set_thinker", write: !catalog?.thinker_write })}>
                {catalog?.thinker_write ? "RW" : "RO"}
              </button>
            </div>
            <select aria-label="Thinker agent" value={catalog?.thinker || ""} disabled={!canSend}
              onChange={(event) => void command({ cmd: "set_thinker", agent: event.target.value })}>
              {!catalog && <option value="">Unavailable</option>}
              {catalog?.agents.map((agent) => <option key={agent.id} value={agent.id}>{agent.name}</option>)}
            </select>
            {thinker && <p className="muted model">{thinker.display}</p>}
            <label className="effort">Effort
              <select value={thinker?.effort || ""} disabled={!canSend || !efforts.length}
                onChange={(event) => void command({ cmd: "set_effort", agent: thinker?.id, effort: event.target.value })}>
                {!thinker?.effort && <option value="">Default</option>}
                {efforts.map((effort) => <option key={effort}>{effort}</option>)}
              </select>
            </label>
          </section>
          <section className="workers">
            <h3>Workers</h3>
            {catalog?.agents.map((agent) => <article className="worker" key={agent.id}>
              <div className="section-head">
                <strong>{agent.name}</strong>
                <label className="switch">
                  <input type="checkbox" role="switch" aria-label={`Enable ${agent.name} worker`}
                    disabled={!canSend} checked={agent.worker} onChange={(event) =>
                      void command({ cmd: "set_worker", agent: agent.id, enabled: event.target.checked })} />
                  <span />
                </label>
              </div>
              <div className="worker-meta">
                <span title={agent.display}>{agent.display}</span>
                <button className="access" aria-label={`${agent.name} worker write access`} aria-pressed={agent.write}
                  disabled={!canSend} onClick={() => void command({ cmd: "set_worker", agent: agent.id, write: !agent.write })}>
                  {agent.write ? "RW" : "RO"}
                </button>
              </div>
            </article>)}
          </section>
        </aside>
      </main>
    </div>
  );
}
