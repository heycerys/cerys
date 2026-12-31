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

/// The folder Cerys Desktop lies in: what `cerys-desktop` says, else the one above this program. The place where it was compiled
/// counts in a test build only: a finished program runs on other computers, where that folder could be anybody's.
fn find_root(told: Option<PathBuf>, program: Option<PathBuf>, compiled: Option<PathBuf>) -> Option<PathBuf> {
    let above = |path: Option<PathBuf>| path.into_iter().flat_map(|path| path.ancestors().skip(1).map(PathBuf::from).collect::<Vec<_>>());
    told.into_iter()
        .chain(above(program))
        .chain(above(compiled))
        .find(|folder| folder.is_absolute() && folder.join("apps/cockpit/stdio.py").is_file())
}

fn paths() -> io::Result<(PathBuf, PathBuf, PathBuf)> {
    let repo = find_root(
        std::env::var_os("CERYS_APP_ROOT").map(PathBuf::from),
        std::env::current_exe().and_then(|path| path.canonicalize()).ok(),
        cfg!(debug_assertions).then(|| PathBuf::from(env!("CARGO_MANIFEST_DIR"))),
    )
    .ok_or_else(|| io::Error::new(io::ErrorKind::NotFound, "Cerys Desktop's folder isn't here: start it with cerys-desktop"))?;
    let stdio = std::env::var_os("CERYS_APP_STDIO")
        .map(PathBuf::from)
        .unwrap_or_else(|| repo.join("apps/cockpit/stdio.py"));
    let python = std::env::var_os("CERYS_APP_PYTHON").map(PathBuf::from).unwrap_or_else(|| {
        let desk_venv = std::env::var_os("HOME")
            .map(PathBuf::from)
            .map(|home| home.join(".local/share/cerys/desk-venv/bin/python"));
        if let Some(venv) = desk_venv.filter(|p| p.is_file()) {
            return venv;
        }
        let venv = repo.join("apps/cerys/venv/bin/python");
        if venv.is_file() {
            venv
        } else {
            PathBuf::from("python3")
        }
    });
    Ok((repo, stdio, python))
}

fn spawn_gateway() -> io::Result<(Child, ChildStdin, ChildStdout)> {
    let (repo, stdio, python) = paths()?;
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
        .stderr(if cfg!(debug_assertions) || std::env::var_os("CERYS_APP_COCKPIT_LOG").is_some() {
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
    // Before anything needs a display: the installer asks this to see whether the finished window starts on this system.
    if std::env::args_os().nth(1).is_some_and(|arg| arg == "--version") {
        println!("cerys-cockpit {}", env!("CARGO_PKG_VERSION"));
        return;
    }
    #[cfg(target_os = "linux")]
    if std::env::var_os("WEBKIT_DISABLE_DMABUF_RENDERER").is_none()
        && (std::env::var_os("WAYLAND_DISPLAY").is_some()
            || std::path::Path::new("/sys/module/nvidia").exists())
    {
        // WebKitGTK's DMA-BUF renderer segfaults in ThreadedCompositor on Linux Wayland/NVIDIA
        // (e.g. Hyprland + NVIDIA open driver). Keep explicit env overrides working.
        std::env::set_var("WEBKIT_DISABLE_DMABUF_RENDERER", "1");
    }
    let app = tauri::Builder::default()
        .invoke_handler(tauri::generate_handler![cockpit_command])
        .setup(|app| {
            if std::env::var_os("CERYS_APP_COCKPIT_FULLSCREEN").is_some() {
                if let Some(window) = app.get_webview_window("main") {
                    let _ = window.set_fullscreen(true);
                }
            }
            let (child, stdin, stdout) = spawn_gateway()?;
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
        .expect("error while building Cerys Desktop");

    app.run(|app_handle, event| {
        if let RunEvent::Exit = event {
            if let Some(state) = app_handle.try_state::<Gateway>() {
                state.quit();
            }
        }
    });
}

#[cfg(test)]
mod tests {
    use super::find_root;
    use std::path::{Path, PathBuf};

    fn copy(name: &str) -> PathBuf {
        let root = std::env::temp_dir().join(format!("cerys-window-{}-{name}", std::process::id()));
        std::fs::create_dir_all(root.join("apps/cockpit/src-tauri/target/release")).unwrap();
        std::fs::write(root.join("apps/cockpit/stdio.py"), "").unwrap();
        root
    }
    fn program(root: &Path) -> Option<PathBuf> {
        Some(root.join("apps/cockpit/src-tauri/target/release/cerys-cockpit"))
    }

    #[test]
    fn the_window_finds_its_folder() {
        let (one, two) = (copy("one"), copy("two"));
        let nowhere = Some(PathBuf::from("/nowhere/at/all"));
        assert_eq!(find_root(Some(one.clone()), program(&two), None), Some(one.clone())); // what it is told comes first
        assert_eq!(find_root(None, program(&two), Some(one.join("apps/cockpit/src-tauri"))), Some(two.clone())); // then where it lies
        assert_eq!(find_root(nowhere.clone(), program(&two), None), Some(two.clone())); // a wrong word doesn't stop it
        assert_eq!(find_root(None, nowhere.clone(), Some(one.join("apps/cockpit/src-tauri"))), Some(one.clone())); // then where it was made
        assert_eq!(find_root(None, nowhere, None), None);
        assert_eq!(find_root(Some(PathBuf::from(".")), None, None), None); // never the folder it happens to be started in
        for root in [one, two] {
            std::fs::remove_dir_all(root).unwrap();
        }
    }
}
