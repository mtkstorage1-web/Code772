export const modes = ["auto", "solo", "loop"] as const;
export type Mode = typeof modes[number];
export type View = "chat" | "workflow" | "tasks" | "terminal" | "plugins" | "meter" | "sessions" | "roster" | "obsidian";
export type Payload = { cmd: string; [key: string]: unknown };
export type Command = (payload: Payload) => Promise<boolean>;
export type Session = { id: string; title: string; preview: string; thinker: string; turns: number; updated: number };
export type Agent = {
  id: string; name: string; display: string; model: string; effort: string; worker: boolean;
  write: boolean; specialization: string;
  models: { id: string; label: string; short: string; efforts: string[] }[];
};
export type Catalog = {
  cwd: string; session_id: string; mode: Mode; thinker: string; thinker_write: boolean;
  obsidian_enabled: boolean; sessions: Session[]; agents: Agent[];
};
export type Attachment = { path: string; name: string; size: number; kind: string; preview?: string };
export type Activity = { label: string; text: string; stream_id?: string; files?: string[] };
export type Message = { role: string; text: string; agent?: string; stream_id?: string; streaming?: boolean; worker?: boolean; activity?: Activity[]; attachments?: Attachment[] };
export type Task = { id: string; agent: string; role?: string; status: string; error?: string };
export type BoardNode = {
  id: string; agent: string; role: "Thinker" | "Worker"; model: string; thinking: string;
  write: boolean; rank: number; x: number; y: number; prompt: string; depends_on: string[]; notes?: string[];
};
export type Quota = { id: string; used: (number | null)[]; resets: (number | null)[] };
export type Pane = { pane_id: number; title?: string; cwd?: string; workspace?: string };
export type Plugin = { id: string; name: string; url: string; enabled: boolean; status: string; summary?: string; local_path?: string };
export type Vault = { query: string; error?: string; results: { path: string; title: string; heading: string; preview: string }[] };
export type BridgeEvent = { session_id?: string } & (
  | ({ type: "ready" | "config_updated" } & Catalog)
  | { type: "sessions_list"; sessions: Session[] }
  | { type: "session_loaded"; session_id: string; messages: Message[]; board_nodes?: BoardNode[] }
  | { type: "cleared"; session_id: string }
  | { type: "message_start"; stream_id: string; agent: string }
  | { type: "chunk"; stream_id: string; text: string }
  | { type: "message_end"; stream_id: string }
  | { type: "thinking" | "tool" | "tool_result"; text?: string; tool?: string; stream_id?: string; files?: string[] }
  | { type: "phase" | "status" | "error"; text: string }
  | { type: "shell_output"; output?: string; exit_code?: number; text?: string; stdout?: string; stderr?: string; stream?: string }
  | ({ type: "task" } & Task)
  | { type: "plan"; tasks: Task[] }
  | { type: "turn_done" }
  | ({ type: "vault_results" } & Vault)
  | { type: "quota"; snapshots: Quota[] }
  | { type: "wezterm_panes"; panes: Pane[] }
  | ({ type: "plugin_installed" } & Pick<Plugin, "id" | "status" | "summary" | "local_path">)
);

export type Tab = {
  id: string; title: string; thinker: string; messages: Message[]; activity: Activity[];
  tasks: Task[]; nodes: BoardNode[]; busy: boolean; phase: string;
};
