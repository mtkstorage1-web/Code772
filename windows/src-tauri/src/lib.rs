use serde_json::{json, Value};
use std::{
    collections::VecDeque,
    env,
    io::{BufRead, BufReader, Write},
    path::{Path, PathBuf},
    process::{Child, ChildStdin, Command, Stdio},
    sync::{Arc, Mutex},
    thread,
    time::{Duration, Instant},
};
use tauri::{AppHandle, Emitter, Manager, State};

const SCRIPT: &str = "macos/bridge.py";

type Bridge = Mutex<Option<BridgeProcess>>;

struct BridgeProcess {
    child: Child,
    stdin: Arc<Mutex<Option<ChildStdin>>>,
    identity: Arc<()>,
}

impl BridgeProcess {
    fn stop(mut self) {
        // EOF lets the bridge cancel its active turns and clean up its agent processes.
        if let Ok(mut stdin) = self.stdin.lock() {
            drop(stdin.take());
        }
        let deadline = Instant::now() + Duration::from_secs(2);
        while let Ok(None) = self.child.try_wait() {
            if Instant::now() >= deadline {
                let _ = self.child.kill();
                break;
            }
            thread::sleep(Duration::from_millis(25));
        }
        let _ = self.child.wait();
    }
}

fn bridge_root() -> Result<PathBuf, String> {
    if let Some(root) = env::var_os("CODE772_ROOT") {
        let root = PathBuf::from(root);
        return root
            .canonicalize()
            .ok()
            .filter(|path| path.join(SCRIPT).is_file())
            .ok_or_else(|| {
                format!("CODE772_ROOT must point to a Code772 checkout containing {SCRIPT}.")
            });
    }

    let locations = [
        env::current_dir().ok(),
        env::current_exe()
            .ok()
            .and_then(|exe| exe.parent().map(Path::to_path_buf)),
        #[cfg(debug_assertions)]
        Some(PathBuf::from(env!("CARGO_MANIFEST_DIR"))),
    ];
    locations
        .iter()
        .flatten()
        .flat_map(|path| path.ancestors())
        .find(|path| path.join(SCRIPT).is_file())
        .map(Path::to_path_buf)
        .ok_or_else(|| format!("Set CODE772_ROOT to a Code772 checkout containing {SCRIPT}."))
}

fn python(root: &Path) -> PathBuf {
    let (venv, fallback) = if cfg!(windows) {
        (".venv/Scripts/python.exe", "python")
    } else {
        (".venv/bin/python", "python3")
    };
    let venv = root.join(venv);
    if venv.is_file() {
        venv
    } else {
        PathBuf::from(fallback)
    }
}

#[tauri::command]
fn start_bridge(app: AppHandle, state: State<'_, Bridge>) -> Result<(), String> {
    let mut bridge = state.lock().map_err(|err| err.to_string())?;
    if bridge.is_some() {
        return Ok(());
    }

    let root = bridge_root()?;
    let python = python(&root);
    let mut command = Command::new(&python);
    command
        .arg(root.join(SCRIPT))
        .current_dir(&root)
        .env("PYTHONUNBUFFERED", "1")
        .env("PYTHONIOENCODING", "utf-8")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        command.creation_flags(CREATE_NO_WINDOW);
    }

    let mut child = command
        .spawn()
        .map_err(|err| format!("Could not start {}: {err}", python.display()))?;
    let stdin = child.stdin.take();
    let stdout = child.stdout.take().expect("piped stdout");
    let stderr = child.stderr.take().expect("piped stderr");
    let identity = Arc::new(());
    *bridge = Some(BridgeProcess {
        child,
        stdin: Arc::new(Mutex::new(stdin)),
        identity: identity.clone(),
    });
    drop(bridge);

    let diagnostics = Arc::new(Mutex::new(VecDeque::new()));
    let stderr_tail = diagnostics.clone();
    thread::spawn(move || {
        for line in BufReader::new(stderr).lines().map_while(Result::ok) {
            let Ok(mut tail) = stderr_tail.lock() else {
                return;
            };
            if tail.len() == 12 {
                tail.pop_front();
            }
            tail.push_back(line);
        }
    });
    thread::spawn(move || {
        let state = app.state::<Bridge>();
        let is_current = |process: &BridgeProcess| Arc::ptr_eq(&process.identity, &identity);
        for line in BufReader::new(stdout).lines().map_while(Result::ok) {
            if let Ok(payload) = serde_json::from_str::<Value>(&line) {
                let Ok(bridge) = state.lock() else { return };
                if bridge.as_ref().is_some_and(is_current) {
                    let _ = app.emit("bridge-event", payload);
                }
            }
        }

        loop {
            let Ok(mut bridge) = state.lock() else { return };
            let Some(process) = bridge.as_mut().filter(|process| is_current(process)) else {
                return;
            };
            match process.child.try_wait() {
                Ok(None) => {
                    drop(bridge);
                    thread::sleep(Duration::from_millis(25));
                }
                result => {
                    *bridge = None;
                    let detail = diagnostics
                        .lock()
                        .map(|tail| {
                            tail.iter()
                                .map(String::as_str)
                                .collect::<Vec<_>>()
                                .join("\n")
                        })
                        .unwrap_or_default();
                    let (code, message) = match result {
                        Ok(Some(status)) => (status.code(), format!("Bridge exited ({status}).")),
                        Err(err) => (None, format!("Could not wait for the bridge: {err}")),
                        Ok(None) => unreachable!(),
                    };
                    let _ = app.emit(
                        "bridge-exit",
                        json!({ "code": code, "message": message, "detail": detail }),
                    );
                    return;
                }
            }
        }
    });
    Ok(())
}

#[tauri::command]
fn send_bridge_command(payload: Value, state: State<'_, Bridge>) -> Result<(), String> {
    if !payload.get("cmd").is_some_and(Value::is_string) {
        return Err("A bridge command must contain a string cmd.".into());
    }
    let mut line = serde_json::to_vec(&payload).map_err(|err| err.to_string())?;
    line.push(b'\n');
    let stdin = state
        .lock()
        .map_err(|err| err.to_string())?
        .as_ref()
        .map(|process| process.stdin.clone())
        .ok_or("The bridge is offline.")?;
    let mut stdin = stdin.lock().map_err(|err| err.to_string())?;
    stdin
        .as_mut()
        .ok_or("The bridge is offline.")?
        .write_all(&line)
        .map_err(|err| format!("Could not write to the bridge: {err}"))
}

#[tauri::command]
fn stop_bridge(app: AppHandle, state: State<'_, Bridge>) -> Result<(), String> {
    let process = state.lock().map_err(|err| err.to_string())?.take();
    if let Some(process) = process {
        process.stop();
        let _ = app.emit(
            "bridge-exit",
            json!({ "code": null, "message": "Bridge stopped.", "detail": "", "stopped": true }),
        );
    }
    Ok(())
}

pub fn run() {
    tauri::Builder::default()
        .manage(Bridge::default())
        .invoke_handler(tauri::generate_handler![
            start_bridge,
            send_bridge_command,
            stop_bridge
        ])
        .build(tauri::generate_context!())
        .expect("could not initialize Code772")
        .run(|app, event| {
            if matches!(event, tauri::RunEvent::Exit) {
                let process = app
                    .state::<Bridge>()
                    .lock()
                    .ok()
                    .and_then(|mut bridge| bridge.take());
                if let Some(process) = process {
                    process.stop();
                }
            }
        });
}
