"use strict";

const { app, BrowserWindow, dialog } = require("electron");
const { spawn } = require("node:child_process");
const path = require("node:path");
const { createInterface } = require("node:readline");

const root = path.resolve(__dirname, "../..");
const python = path.join(root, "apps/server/.venv", process.platform === "win32" ? "Scripts/python.exe" : "bin/python");
let child;
let dashboard;
let closing = false;

function stop() {
  if (closing) return;
  closing = true;
  if (!child?.pid || child.exitCode !== null || child.signalCode !== null) {
    app.quit();
    return;
  }
  child.once("exit", () => app.quit());
  child.stdin.end();
  setTimeout(() => {
    if (child.exitCode === null && child.signalCode === null) child.kill("SIGKILL");
  }, 6000).unref();
}

function fail(message) {
  if (closing) return;
  dialog.showErrorBox("F1 Telemetry Coach", message);
  stop();
}

function openDashboard(line) {
  const ready = JSON.parse(line);
  const target = new URL(ready.url);
  if (ready.pid !== child.pid || target.protocol !== "http:" ||
      target.hostname !== "127.0.0.1" || !target.port ||
      target.username || target.password || !target.hash.startsWith("#token=") ||
      target.hash.length <= 7) throw new Error("Invalid server response");

  dashboard = new BrowserWindow({
    title: "F1 Telemetry Coach",
    width: 1380,
    height: 900,
    minWidth: 980,
    show: false,
    webPreferences: {
      contextIsolation: true,
      sandbox: true,
      nodeIntegration: false,
      devTools: false,
      partition: "dashboard",
    },
  });
  const contents = dashboard.webContents;
  contents.setWindowOpenHandler(() => ({ action: "deny" }));
  contents.session.setPermissionRequestHandler((_contents, _permission, done) => done(false));
  contents.session.setPermissionCheckHandler(() => false);
  contents.session.on("will-download", event => event.preventDefault());
  contents.session.webRequest.onBeforeRequest((request, done) => {
    const url = new URL(request.url);
    const allowed = url.origin === target.origin || url.origin === "ws://" + target.host;
    done({ cancel: !allowed });
  });
  dashboard.once("ready-to-show", () => dashboard.show());
  dashboard.loadURL(target.href).catch(() => fail("Could not load the local dashboard."));
}

function launch() {
  child = spawn(python, [
    "-m", "telemetry_coach.dashboard",
    "--db", process.env.TELEMETRY_DB || "local/telemetry.sqlite",
    "--web", "apps/web/dist",
    "--port", "0",
    "--udp-port", process.env.TELEMETRY_PORT || "20777",
    "--goal", process.env.TELEMETRY_GOAL || "unknown",
    "--stop-on-eof", "--parent-pid", String(process.pid),
    ...(process.env.TELEMETRY_SIMULATE ? ["--simulate", process.env.TELEMETRY_SIMULATE] : []),
  ], {
    cwd: root,
    env: { ...process.env, PYTHONPATH: path.join(root, "apps/server/src") },
    stdio: ["pipe", "pipe", "inherit"],
  });
  const timeout = setTimeout(() => fail("Local telemetry server startup timed out."), 15000);
  child.once("error", () => fail("Could not start Python. Run uv sync in apps/server."));
  child.once("exit", () => {
    clearTimeout(timeout);
    if (!closing) fail("Telemetry server stopped. Check the UDP port and the server log.");
  });
  createInterface({ input: child.stdout }).once("line", line => {
    clearTimeout(timeout);
    if (closing) return;
    try {
      openDashboard(line);
    } catch {
      fail("Invalid startup response from the local server.");
    }
  });
}

app.on("before-quit", event => {
  if (!closing && child?.pid) {
    event.preventDefault();
    stop();
  }
});
app.on("window-all-closed", stop);
process.on("SIGINT", stop);
process.on("SIGTERM", stop);
app.whenReady().then(launch);
