//! Development launcher. The server owns the UI, the database and UDP socket.
use std::{
    env,
    error::Error,
    io::{BufRead, BufReader, Read},
    path::Path,
    process::{self, Child, Command, Stdio},
    sync::mpsc,
    thread,
    time::{Duration, Instant},
};
use tauri::{webview::NewWindowResponse, RunEvent, Url, WebviewUrl, WebviewWindowBuilder};

type Result<T> = std::result::Result<T, Box<dyn Error>>;

struct Server(Child);

impl Server {
    fn spawn() -> Result<Self> {
        let root = Path::new(env!("CARGO_MANIFEST_DIR")).ancestors().nth(3).unwrap();
        let executable = if cfg!(windows) { "Scripts/python.exe" } else { "bin/python" };
        let mut command = Command::new(root.join("apps/server/.venv").join(executable));
        command.current_dir(root)
            .env("PYTHONPATH", root.join("apps/server/src"))
            .args(["-m", "telemetry_coach.dashboard", "--db"])
            .arg(env::var_os("TELEMETRY_DB").unwrap_or_else(|| "local/telemetry.sqlite".into()))
            .args(["--web", "apps/web/dist", "--port", "0", "--udp-port"])
            .arg(env::var_os("TELEMETRY_PORT").unwrap_or_else(|| "20777".into()))
            .arg("--goal")
            .arg(env::var_os("TELEMETRY_GOAL").unwrap_or_else(|| "unknown".into()))
            .arg("--stop-on-eof").arg("--parent-pid").arg(process::id().to_string())
            .stdin(Stdio::piped()).stdout(Stdio::piped());
        if let Some(path) = env::var_os("TELEMETRY_SIMULATE") {
            command.arg("--simulate").arg(path);
        }
        Ok(Self(command.spawn()?))
    }

    fn ready(&mut self) -> Result<Url> {
        let stdout = self.0.stdout.take().ok_or("Missing server output")?;
        let (tx, rx) = mpsc::channel();
        thread::spawn(move || {
            let mut reader = BufReader::new(stdout);
            let mut line = String::new();
            if reader.by_ref().take(8192).read_line(&mut line).is_ok() {
                let _ = tx.send(line);
            }
            // Later stdout must not block Python or expose tokens in logs.
            let _ = std::io::copy(&mut reader, &mut std::io::sink());
        });
        let line = rx.recv_timeout(Duration::from_secs(15))?;
        let ready: serde_json::Value = serde_json::from_str(&line)
            .map_err(|_| "Server failed to start. Check the UDP port and server log.")?;
        let target = Url::parse(ready["url"].as_str().ok_or("Missing dashboard URL")?)?;
        if ready["pid"] != self.0.id()
            || target.scheme() != "http"
            || target.host_str() != Some("127.0.0.1")
            || target.port().is_none()
            || !target.username().is_empty()
            || target.password().is_some()
            || !target.fragment().is_some_and(|s| s.starts_with("token=") && s.len() > 6)
        {
            return Err("Invalid local dashboard address".into());
        }
        Ok(target)
    }
}

impl Drop for Server {
    fn drop(&mut self) {
        if matches!(self.0.try_wait(), Ok(None)) {
            drop(self.0.stdin.take());
            let limit = Instant::now() + Duration::from_secs(6);
            while Instant::now() < limit {
                if !matches!(self.0.try_wait(), Ok(None)) {
                    return;
                }
                thread::sleep(Duration::from_millis(25));
            }
            let _ = self.0.kill();
            let _ = self.0.wait();
        }
    }
}

fn main() -> Result<()> {
    let mut server = Server::spawn()?;
    let target = server.ready()?;
    let origin = target.origin();
    let app = tauri::Builder::default()
        .setup(move |app| {
            WebviewWindowBuilder::new(app, "main", WebviewUrl::External(target))
                .title("F1 Telemetry Coach")
                .inner_size(1380.0, 900.0)
                .min_inner_size(980.0, 540.0)
                .disable_drag_drop_handler()
                .on_navigation(move |url| url.origin() == origin)
                .on_new_window(|_, _| NewWindowResponse::Deny)
                .build()?;
            Ok(())
        })
        .build(tauri::generate_context!())?;

    // Tauri may terminate with process::exit, so release the server explicitly.
    let mut owner = Some(server);
    app.run(move |_, event| {
        if matches!(event, RunEvent::Exit) {
            drop(owner.take());
        }
    });
    Ok(())
}
