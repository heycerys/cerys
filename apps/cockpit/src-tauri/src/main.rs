#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use std::io::{self, BufRead, BufReader, Write};
use std::path::PathBuf;
use std::process::{Child, ChildStdin, ChildStdout, Command, Stdio};
use std::sync::Mutex;
use std::time::{Duration, Instant};
use tauri::{Emitter, Manager, RunEvent, State};

// How long the gateway gets to put things away: close the mic and the terminals, stop a run, end a model setup.
const GOODBYE: Duration = Duration::from_secs(8);

struct Gateway {
    stdin: Mutex<Option<ChildStdin>>,
    child: Mutex<Child>,
}

impl Gateway {
    /// Ask the gateway to quit and wait for it. Only one that doesn't is killed.
    fn quit(&self) {
        if let Ok(mut stdin) = self.stdin.lock() {
            if let Some(mut pipe) = stdin.take() {
                let _ = writeln!(pipe, "{}", serde_json::json!({"type": "quit"}));
            } // dropped here: the end of its input says the same
        }
        if let Ok(mut child) = self.child.lock() {
            let until = Instant::now() + GOODBYE;
            while Instant::now() < until {
                match child.try_wait() {
                    Ok(None) => std::thread::sleep(Duration::from_millis(50)),
                    _ => return,
                }
            }
            let _ = child.kill();
            let _ = child.wait();
        }
    }
}

#[tauri::command]
fn cockpit_command(state: State<'_, Gateway>, command: serde_json::Value) -> Result<(), String> {
    let mut stdin = state
        .stdin
        .lock()
        .map_err(|_| "gateway pipe is poisoned".to_string())?;
    let stdin = stdin.as_mut().ok_or("the cockpit is closing")?;
    let line = serde_json::to_string(&command).map_err(|err| err.to_string())?;
    writeln!(stdin, "{line}").map_err(|err| err.to_string())?;
    stdin.flush().map_err(|err| err.to_string())
}

fn dev_paths() -> (PathBuf, PathBuf, PathBuf) {
    let manifest = PathBuf::from(env!("CARGO_MANIFEST_DIR"));
    let cockpit = manifest
        .parent()
        .expect("src-tauri should have a parent")
        .to_path_buf();
    let repo = cockpit
        .parent()
        .and_then(|path| path.parent())
        .expect("cockpit should live under the repo")
        .to_path_buf();
    let stdio = std::env::var_os("CERYS_APP_STDIO")
        .map(PathBuf::from)
        .unwrap_or_else(|| cockpit.join("stdio.py"));
    let python = std::env::var_os("CERYS_APP_PYTHON")
        .map(PathBuf::from)
        .unwrap_or_else(|| {
            let venv = repo
                .join("apps")
                .join("cerys")
                .join("venv")
                .join("bin")
                .join("python");
            if venv.is_file() {
                venv
            } else {
                PathBuf::from("python3")
            }
        });
    (repo, stdio, python)
}

fn spawn_gateway(app: &tauri::AppHandle) -> io::Result<(Child, ChildStdin, ChildStdout)> {
    let (repo, stdio, python) = dev_paths();
    let stdio = if stdio.is_file() {
        stdio
    } else if let Ok(resource) = app.path().resource_dir() {
        let candidate = resource.join("stdio.py");
        if candidate.is_file() {
            candidate
        } else {
            stdio
        }
    } else {
        stdio
    };
    if !stdio.is_file() {
        return Err(io::Error::new(
            io::ErrorKind::NotFound,
            format!("cockpit gateway not found: {}", stdio.display()),
        ));
    }

    let demo = std::env::var_os("CERYS_APP_COCKPIT_DEMO").is_some();
    let launch_cwd = std::env::var_os("CERYS_APP_WORKDIR")
        .map(PathBuf::from)
        .filter(|path| path.is_dir())
        .unwrap_or_else(|| repo.clone());
    let mut command = Command::new(python);
    command
        .arg(stdio)
        .current_dir(&launch_cwd)
        .env("CERYS_APP_WORKDIR", &launch_cwd)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(if cfg!(debug_assertions) {
            Stdio::inherit()
        } else {
            Stdio::null()
        });
    if demo {
        command.arg("--demo");
    } else {
        command.arg("--session").arg("cerys");
    }
    let mut child = command.spawn()?;
    let stdin = child
        .stdin
        .take()
        .ok_or_else(|| io::Error::new(io::ErrorKind::NotFound, "gateway stdin missing"))?;
    let stdout = child
        .stdout
        .take()
        .ok_or_else(|| io::Error::new(io::ErrorKind::NotFound, "gateway stdout missing"))?;
    Ok((child, stdin, stdout))
}

fn main() {
    let app = tauri::Builder::default()
        .invoke_handler(tauri::generate_handler![cockpit_command])
        .setup(|app| {
            if std::env::var_os("CERYS_APP_COCKPIT_FULLSCREEN").is_some() {
                if let Some(window) = app.get_webview_window("main") {
                    let _ = window.set_fullscreen(true);
                }
            }
            let (child, stdin, stdout) = spawn_gateway(app.handle())?;
            app.manage(Gateway {
                stdin: Mutex::new(Some(stdin)),
                child: Mutex::new(child),
            });
            let handle = app.handle().clone();
            std::thread::spawn(move || {
                // Read raw lines: `lines()` stops at the first line that is not
                // UTF-8, which silently dropped every later result and event.
                let mut reader = BufReader::new(stdout);
                let mut buf = Vec::with_capacity(16 * 1024);
                loop {
                    buf.clear();
                    match reader.read_until(b'\n', &mut buf) {
                        Ok(0) | Err(_) => break,
                        Ok(_) => {
                            let line = String::from_utf8_lossy(&buf);
                            let line = line.trim();
                            if line.is_empty() {
                                continue;
                            }
                            if let Ok(value) = serde_json::from_str::<serde_json::Value>(line) {
                                let _ = handle.emit("cockpit-event", value);
                            }
                        }
                    }
                }
                // The sidecar is gone: tell the webview so pending commands
                // fail with a reason instead of hanging.
                let _ = handle.emit(
                    "cockpit-event",
                    serde_json::json!({"type": "event", "event": {"type": "gateway_exit"}}),
                );
            });
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("error while building Cerys cockpit");

    app.run(|app_handle, event| {
        if let RunEvent::Exit = event {
            if let Some(state) = app_handle.try_state::<Gateway>() {
                state.quit();
            }
        }
    });
}
