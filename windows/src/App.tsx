import { invoke } from "@tauri-apps/api/core";
import { listen, type UnlistenFn } from "@tauri-apps/api/event";
import { getCurrentWebview } from "@tauri-apps/api/webview";
import { AlertTriangle, X } from "lucide-react";
import { useCallback, useEffect, useReducer, useState } from "react";
import { Dock, SessionBar } from "./components/Chrome";
import { Composer, Transcript } from "./components/Chat";
import { Meter, Roster } from "./components/Agents";
import { Board } from "./components/Board";
import { Obsidian, Plugins, Sessions, Tasks, TerminalHub } from "./components/Workspace";
import { emptyTab, initial, reduce } from "./state";
import type { Attachment, BoardNode, BridgeEvent, Payload, View } from "./types";

const transmit = (payload: Payload) => invoke<void>("send_bridge_command", { payload });
const blank = emptyTab("");

export default function App() {
  const [state, dispatch] = useReducer(reduce, initial);
  const [view, open] = useState<View>("chat");
  const [showNodes, setShowNodes] = useState(false);
  const active = state.tabs.find(tab => tab.id === state.active) ?? blank;
  const catalog = state.catalog;
  const connected = state.connection === "Connected" && !state.switching;
  const shown = showNodes && view === "chat" ? "workflow" : view;

  const error = useCallback((text: string) => dispatch({ type: "command_failed", text }), []);
  const command = useCallback(async (payload: Payload) => {
    try {
      await transmit(payload);
      return true;
    } catch (failure) {
      error(String(failure));
      return false;
    }
  }, [error]);

  useEffect(() => {
    const listeners: UnlistenFn[] = [];
    let disposed = false;
    const keep = (unlisten: UnlistenFn) => disposed ? unlisten() : listeners.push(unlisten);
    async function connect() {
      try {
        keep(await listen<BridgeEvent>("bridge-event", ({ payload }) => dispatch(payload)));
        keep(await listen<{ message: string; detail: string; stopped?: boolean }>("bridge-exit", ({ payload }) => {
          if (!payload.stopped) dispatch({ type: "offline", text: [payload.message, payload.detail].filter(Boolean).join("\n") });
        }));
        keep(await getCurrentWebview().onDragDropEvent(({ payload }) => {
          if (payload.type === "drop" && document.querySelector(".chat-workspace:not([hidden])")) {
            window.dispatchEvent(new CustomEvent("code772-attachment-drop", { detail: payload.paths }));
          }
        }));
        if (!disposed) await invoke("start_bridge");
      } catch (failure) {
        if (!disposed) dispatch({ type: "offline", text: String(failure) });
      }
    }
    void connect();
    return () => { disposed = true; listeners.forEach(unlisten => unlisten()); };
  }, []);

  useEffect(() => { localStorage.setItem("code772.plugins", JSON.stringify(state.plugins)); }, [state.plugins]);

  useEffect(() => {
    if (state.connection !== "Connected") return;
    if (view === "meter") {
      void command({ cmd: "read_quota" });
      const timer = window.setInterval(() => void command({ cmd: "read_quota" }), 30_000);
      return () => window.clearInterval(timer);
    }
    if (view === "terminal") void command({ cmd: "wezterm_list" });
    if (view === "sessions") void command({ cmd: "list_sessions" });
  }, [command, state.connection, view]);

  async function restart() {
    dispatch({ type: "connect" });
    try {
      await invoke("stop_bridge");
      await invoke("start_bridge");
    } catch (failure) {
      dispatch({ type: "offline", text: String(failure) });
    }
  }

  function navigate(next: View) {
    setShowNodes(false);
    open(next);
  }

  const toggleNodes = () => setShowNodes(value => !value);
  const switchSession = useCallback(async (id?: string) => {
    if (!connected) return false;
    if (id && id === state.active) return true;
    dispatch({ type: "switch" });
    return command(id ? { cmd: "load_session", id, keep_running: true } : { cmd: "new_session", keep_running: true });
  }, [command, connected, state.active]);
  const create = useCallback(() => {
    setShowNodes(false);
    open("chat");
    void switchSession();
  }, [switchSession]);

  useEffect(() => {
    const shortcut = (event: KeyboardEvent) => {
      if ((event.ctrlKey || event.metaKey) && !event.shiftKey && event.key.toLowerCase() === "t") {
        event.preventDefault(); create();
      }
    };
    window.addEventListener("keydown", shortcut);
    return () => window.removeEventListener("keydown", shortcut);
  }, [create]);

  function closeTab(id: string) {
    const tab = state.tabs.find(tab => tab.id === id);
    if (!connected || !tab || state.tabs.length < 2) return;
    if (tab.busy && !window.confirm("Close this tab and cancel its running turn?")) return;
    void (async () => {
      if (tab.busy && !await command({ cmd: "cancel", session_id: id })) return;
      if (id === state.active) {
        if (!await switchSession(state.tabs.find(tab => tab.id !== id)?.id)) return;
      }
      dispatch({ type: "close_tab", id });
    })();
  }

  async function prompt(payload: Payload, text: string, attachments: Attachment[], shell = false) {
    dispatch({ type: "prompt", id: active.id, message: { role: shell ? "shell_cmd" : "user", text, attachments }, busy: !shell });
    try {
      await transmit({ ...payload, session_id: active.id });
      return true;
    } catch (failure) {
      dispatch({ type: "prompt_failed", id: active.id, text: String(failure) });
      return false;
    }
  }

  function send(text: string, attachments: Attachment[], terminal: boolean) {
    if (!connected || active.busy) return Promise.resolve(false);
    if (!attachments.length && (terminal || text.startsWith("!"))) {
      const shellCommand = text.replace(/^!\s*/, "");
      if (shellCommand === "clear") {
        dispatch({ type: "clear_chat", id: active.id });
        return Promise.resolve(true);
      }
      if (!shellCommand) return Promise.resolve(false);
      return prompt({ cmd: "run_shell", command: shellCommand }, "$ " + shellCommand, [], true);
    }
    const thinkers = active.nodes.filter(node => node.role === "Thinker").sort((a, b) => a.rank - b.rank || a.x - b.x);
    return prompt({ cmd: "send", text,
      attachments: attachments.map(({ path, name, size, kind }) => ({ path, name, size, kind })),
      thinkers: thinkers.length ? thinkers : undefined,
      board_nodes: active.nodes.length ? active.nodes : undefined,
    }, text, attachments);
  }

  function changeNodes(nodes: BoardNode[]) {
    dispatch({ type: "nodes", id: active.id, nodes });
    void command({ cmd: "save_board_nodes", session_id: active.id, nodes });
  }

  const agentCommand = useCallback(async (payload: Payload) => {
    const ok = await command(payload);
    if (!ok || !active.nodes.length) return ok;
    const thinker = active.nodes.find(node => node.role === "Thinker");
    let nodes: BoardNode[] | undefined;
    if (payload.cmd === "set_thinker" && thinker) {
      const agent = catalog?.agents.find(agent => agent.id === payload.agent);
      nodes = active.nodes.map(node => node.id === thinker.id ? { ...node,
        ...(agent ? { agent: agent.id, model: agent.model, thinking: agent.effort } : {}),
        write: typeof payload.write === "boolean" ? payload.write : node.write,
      } : node);
    }
    if (payload.cmd === "set_model" || payload.cmd === "set_effort") {
      nodes = active.nodes.map(node => node.agent !== payload.agent ? node : { ...node,
        ...(typeof payload.model === "string" ? { model: payload.model } : {}),
        ...(typeof payload.effort === "string" ? { thinking: payload.effort } : {}),
      });
    }
    if (nodes) {
      dispatch({ type: "nodes", id: active.id, nodes });
      await command({ cmd: "save_board_nodes", session_id: active.id, nodes });
    }
    return ok;
  }, [active, catalog, command]);

  const cancel = () => command({ cmd: "cancel", session_id: active.id });
  const launch = () => void command({ cmd: "wezterm_launch", nodes: active.nodes });
  const run = () => {
    const previous = active.messages.slice().reverse().find(message => message.role === "user" && !message.text.startsWith("▶"))?.text;
    const tasks = active.nodes.map(node => ({
      ...node, prompt: [node.prompt.trim(), (node.notes ?? []).filter(note => note.trim()).join(" | ")].filter(Boolean).join("\n")
        || (node.role === "Thinker" ? previous : "") || `Execute as ${node.role}`,
    }));
    void prompt({ cmd: "run_board", tasks }, `▶ Run Orchestration (${tasks.length} nodes)`, []);
  };
  const titles = Object.fromEntries(state.sessions.map(session => [session.id, session.title]));

  return <div className="cockpit">
    <main className="workspace">
      <Dock view={shown} open={navigate} busy={state.tabs.some(tab => tab.busy)} hasTasks={active.tasks.length > 0} create={create} disabled={!connected} />
      <div className="workspace-content">
        <section className="chat-workspace" hidden={view !== "chat" || showNodes}>
          <Transcript key={active.id} tab={active} catalog={catalog} connected={connected} open={navigate} showNodes={toggleNodes} launch={launch} />
          {state.tabs.map(tab => <div className="composer-slot" hidden={tab.id !== active.id} key={tab.id}>
            <Composer tab={tab} active={tab.id === active.id} catalog={catalog} connected={connected && tab.id === active.id} command={agentCommand} send={send}
              cancel={cancel} open={navigate} showNodes={toggleNodes} launch={launch} error={error} />
          </div>)}
        </section>
        {shown === "workflow" && <Board key={active.id} catalog={catalog} nodes={active.nodes} change={changeNodes} run={run} disabled={!connected} busy={active.busy} close={showNodes ? toggleNodes : undefined} />}
        {view === "roster" && <Roster catalog={catalog} command={agentCommand} />}
        {view === "meter" && <Meter catalog={catalog} snapshots={state.quota} command={agentCommand} />}
        {view === "sessions" && <Sessions sessions={state.sessions} tab={active} cwd={catalog?.cwd} create={create} command={command}
          open={id => { void switchSession(id).then(ok => { if (ok) navigate("chat"); }); }} />}
        {view === "tasks" && <Tasks tab={active} background={state.tabs.find(tab => tab.id !== active.id && tab.busy)}
          open={id => void switchSession(id)} cancel={() => void cancel()} />}
        {view === "terminal" && <TerminalHub cwd={catalog?.cwd} panes={state.panes} sessions={state.sessions} command={command} />}
        {view === "plugins" && <Plugins items={state.plugins} command={command} update={plugins => dispatch({ type: "plugins", plugins })} />}
        {view === "obsidian" && <Obsidian catalog={catalog} vault={state.vault} command={command} />}
      </div>
      {state.error && <div className="error-banner glass row" role="alert"><AlertTriangle size={16} className="accent-love" />
        <span title={state.error}>{state.error}</span>
        {state.connection === "Offline" && <button className="pill" onClick={() => void restart()}>Reconnect</button>}
        <button className="icon" aria-label="Dismiss error" onClick={() => dispatch({ type: "dismiss" })}><X size={12} /></button>
      </div>}
    </main>
    <SessionBar tabs={state.tabs} active={state.active} titles={titles} disabled={!connected} open={id => void switchSession(id)} close={closeTab} create={create} />
  </div>;
}
