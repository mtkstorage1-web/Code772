import type { BoardNode, BridgeEvent, Catalog, Message, Pane, Plugin, Quota, Session, Tab, Vault } from "./types";

export const emptyTab = (id: string, thinker = ""): Tab => ({
  id, thinker, title: "New Session", messages: [], activity: [], tasks: [], nodes: [], busy: false, phase: "",
});

export function readLocal<T>(key: string, fallback: T): T {
  try {
    const value = localStorage.getItem("code772." + key);
    return value ? JSON.parse(value) as T : fallback;
  } catch {
    return fallback;
  }
}

type State = {
  connection: "Connecting" | "Connected" | "Offline";
  catalog?: Catalog; sessions: Session[]; tabs: Tab[]; active: string;
  switching: boolean; error: string; vault?: Vault; quota: Quota[]; panes: Pane[]; plugins: Plugin[];
};
type Action = BridgeEvent
  | { type: "connect" | "switch" | "dismiss" }
  | { type: "offline" | "command_failed"; text: string }
  | { type: "close_tab"; id: string }
  | { type: "prompt"; id: string; message: Message; busy: boolean }
  | { type: "prompt_failed"; id: string; text: string }
  | { type: "clear_chat"; id: string }
  | { type: "nodes"; id: string; nodes: BoardNode[] }
  | { type: "plugins"; plugins: Plugin[] };

export const initial: State = {
  connection: "Connecting", sessions: [], tabs: [], active: "", switching: false, error: "",
  quota: [], panes: [], plugins: readLocal("plugins", []),
};

function updateTab(state: State, id: string, update: (tab: Tab) => Tab): State {
  return { ...state, tabs: state.tabs.map(tab => tab.id === id ? update(tab) : tab) };
}

function finish(tab: Tab): Tab {
  return { ...tab, busy: false, phase: "", messages: tab.messages.map(message => (
    message.streaming ? { ...message, streaming: false } : message
  )) };
}

export function reduce(state: State, action: Action): State {
  const id = ("session_id" in action && action.session_id) || state.active;
  const update = (change: (tab: Tab) => Tab) => updateTab(state, id, change);
  switch (action.type) {
    case "connect": return { ...state, connection: "Connecting", error: "" };
    case "offline": return { ...state, connection: "Offline", error: action.text, switching: false, tabs: state.tabs.map(finish) };
    case "ready": return { ...initial, plugins: state.plugins, connection: "Connected", catalog: action,
      active: id, tabs: [emptyTab(id, action.thinker)], sessions: action.sessions };
    case "config_updated":
      return updateTab({ ...state, catalog: action, sessions: action.sessions }, id, tab => ({ ...tab, thinker: action.thinker }));
    case "sessions_list": return { ...state, sessions: action.sessions };
    case "switch": return { ...state, switching: true, error: "" };
    case "dismiss": return { ...state, error: "" };
    case "error":
    case "command_failed": return { ...state, switching: false, error: action.text };
    case "close_tab": return { ...state, tabs: state.tabs.filter(tab => tab.id !== action.id) };
    case "session_loaded":
    case "cleared": {
      const existing = state.tabs.find(tab => tab.id === id);
      const session = state.sessions.find(session => session.id === id);
      const tab = existing ?? {
        ...emptyTab(id, session?.thinker || state.catalog?.thinker),
        title: session?.title || "New Session",
        messages: action.type === "session_loaded" ? action.messages : [],
        nodes: action.type === "session_loaded" ? action.board_nodes ?? [] : [],
      };
      return { ...state, active: id, switching: false, tabs: existing ? state.tabs : [...state.tabs, tab] };
    }
    case "prompt": return updateTab({ ...state, error: "" }, action.id, tab => ({
      ...tab, busy: action.busy, phase: action.busy ? "thinking" : "",
      title: tab.title === "New Session" ? (action.message.text || action.message.attachments?.[0]?.name || tab.title).slice(0, 48) : tab.title,
      activity: action.busy ? [] : tab.activity, tasks: action.busy ? [] : tab.tasks,
      messages: [...tab.messages, action.message],
    }));
    case "prompt_failed": return updateTab({ ...state, error: action.text }, action.id, tab => (
      finish({ ...tab, messages: tab.messages.slice(0, -1) })
    ));
    case "clear_chat": return updateTab(state, action.id, tab => ({ ...tab, messages: [] }));
    case "nodes": return updateTab(state, action.id, tab => ({ ...tab, nodes: action.nodes }));
    case "message_start": return update(tab => {
      const node = tab.nodes.find(node => `board-${node.id}` === action.stream_id);
      const worker = node ? node.role === "Worker" : action.stream_id.startsWith("worker-")
        || (!action.stream_id.startsWith("thinker-") && tab.tasks.length > 0 && action.agent !== tab.thinker
          && !tab.nodes.some(node => node.agent === action.agent && node.role === "Thinker"));
      return { ...tab, messages: [...tab.messages, {
        role: "assistant", text: "", agent: action.agent, stream_id: action.stream_id, streaming: true, worker,
      }] };
    });
    case "chunk":
    case "message_end":
      return update(tab => ({ ...tab, messages: tab.messages.map(message => !message.streaming || message.stream_id !== action.stream_id ? message
        : action.type === "chunk" ? { ...message, text: message.text + action.text } : { ...message, streaming: false }) }));
    case "phase": return update(tab => ({ ...tab, phase: action.text }));
    case "status":
    case "thinking":
    case "tool":
    case "tool_result":
      return update(tab => {
        const item = {
          label: action.type === "tool" ? action.tool || "Tool" : action.type === "tool_result" ? "Result" :
            action.type === "thinking" ? "Thinking" : "Status",
          text: action.text ?? "", stream_id: "stream_id" in action ? action.stream_id : undefined,
          files: "files" in action ? action.files : undefined,
        };
        return { ...tab, activity: [...tab.activity, item], messages: item.stream_id ? tab.messages.map(message =>
          message.streaming && message.stream_id === item.stream_id
            ? { ...message, activity: [...(message.activity ?? []), item] } : message) : tab.messages };
      });
    case "shell_output": return update(tab => ({ ...tab, messages: [
      ...tab.messages,
      ...[[action.exit_code ? "shell_err" : "shell_out", action.output ?? action.stdout ?? action.text], ["shell_err", action.stderr]]
        .filter((entry): entry is [string, string] => Boolean(entry[1])).map(([role, text]) => ({ role, text })),
    ] }));
    case "plan": return update(tab => ({ ...tab, tasks: action.tasks }));
    case "task": return update(tab => ({ ...tab, tasks: tab.tasks.some(task => task.id === action.id)
      ? tab.tasks.map(task => task.id === action.id ? { ...task, ...action } : task) : [...tab.tasks, action] }));
    case "turn_done": return update(finish);
    case "vault_results": return { ...state, vault: action };
    case "quota": return { ...state, quota: action.snapshots };
    case "wezterm_panes": return { ...state, panes: action.panes };
    case "plugins": return { ...state, plugins: action.plugins };
    case "plugin_installed": return { ...state, plugins: state.plugins.map(plugin => plugin.id === action.id
      ? { ...plugin, status: action.status, summary: action.summary, local_path: action.local_path } : plugin) };
    default: return state;
  }
}
