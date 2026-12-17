"""Measure the macOS desktop prototypes using an isolated, instrumented replay."""

import argparse
import hashlib
import json
import os
import platform
import shutil
import signal
import statistics
import subprocess
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DESKTOP = ROOT / "apps/desktop"
PROBE = r"""
(() => {
  const send = (events) => fetch("/__desktop_bench", {
    method: "POST", body: JSON.stringify(events), keepalive: true
  }).catch(() => undefined);
  const buffer = [];
  setInterval(() => {
    if (buffer.length) send(buffer.splice(0));
  }, 1000);
  const epoch = () => performance.timeOrigin + performance.now();
  send([{event: "script", epoch_ms: epoch()}]);
  const afterPaint = (action) => requestAnimationFrame(() => requestAnimationFrame(action));
  new MutationObserver((_, observer) => {
    if (!document.getElementById("root")?.firstElementChild) return;
    observer.disconnect();
    afterPaint(() => send([{event: "startup", epoch_ms: epoch()}]));
  }).observe(document, {subtree: true, childList: true});

  const frames = [];
  let previous;
  let liveStart;
  function tick(now) {
    if (previous !== undefined) frames.push(now - previous);
    previous = now;
    requestAnimationFrame(tick);
  }
  requestAnimationFrame(tick);

  const nativeSocket = window.WebSocket;
  window.WebSocket = class extends nativeSocket {
    constructor(...args) {
      super(...args);
      this.addEventListener("message", ({data}) => {
        if (typeof data !== "string") return;
        const frame = JSON.parse(data);
        if (frame.type !== "live" || !Number.isFinite(frame.received_ms)) return;
        liveStart ??= performance.now();
        afterPaint(() => buffer.push({
          event: "live", epoch_ms: epoch(), received_ms: frame.received_ms,
          elapsed_ms: performance.now() - liveStart, frames: frames.splice(0),
          visible: document.visibilityState === "visible" &&
            document.querySelector(".panels")?.dataset.frame === String(frame.sample.overall_frame)
        }));
      });
    }
  };
})();
"""

ENDPOINT = """
    async def desktop_bench(self, request: web.Request) -> web.Response:
        events = await request.json()
        with open(os.environ["DESKTOP_BENCH_EVENTS"], "a", encoding="utf-8") as output:
            for event in events:
                output.write(json.dumps(event) + "\\n")
        return web.Response(status=204)

"""


def stage(workspace: Path, label: str) -> str:
    server = workspace / "apps/server"
    shutil.copytree(
        ROOT / "apps/server/src",
        server / "src",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    (server / ".venv").symlink_to(ROOT / "apps/server/.venv", target_is_directory=True)
    dashboard = server / "src/telemetry_coach/dashboard.py"
    source = dashboard.read_text()
    route = '        app.router.add_get("/health", self.health)'
    handler = "    async def health("
    if source.count(route) != 1 or source.count(handler) != 1 or "import os\n" not in source:
        raise RuntimeError("The dashboard routes changed. Update the isolated benchmark hook.")
    dashboard.write_text(
        source.replace(
            route,
            route + '\n        app.router.add_post("/__desktop_bench", self.desktop_bench)',
        ).replace(handler, ENDPOINT + handler)
    )

    dist = workspace / "apps/web/dist"
    shutil.copytree(ROOT / "apps/web/dist", dist)
    index = dist / "index.html"
    html = index.read_text()
    if "</head>" not in html:
        raise RuntimeError("Missing HTML head")
    index.write_text(
        html.replace("</head>", '<script src="/__desktop_bench.js"></script></head>', 1)
    )
    (dist / "__desktop_bench.js").write_text(PROBE)
    digest = hashlib.sha256()
    for path in sorted(dist.rglob("*")):
        if path.is_file():
            digest.update(str(path.relative_to(dist)).encode() + b"\0" + path.read_bytes())

    desktop = workspace / "apps/desktop"
    desktop.mkdir()
    for name in ("package.json", "electron.cjs"):
        shutil.copy2(DESKTOP / name, desktop / name)
    if label == "reuse":
        shutil.copytree(
            DESKTOP / "src-tauri",
            desktop / "src-tauri",
            ignore=shutil.ignore_patterns("target"),
        )
    return digest.hexdigest()


def ps() -> dict[int, tuple[int, float, int, str]]:
    output = subprocess.check_output(["/bin/ps", "-axo", "pid=,ppid=,%cpu=,rss=,comm="], text=True)
    processes = {}
    for line in output.splitlines():
        pid, parent, cpu, rss, command = line.strip().split(None, 4)
        processes[int(pid)] = (int(parent), float(cpu), int(rss), command)
    return processes


def descendants(processes: dict, roots: set[int]) -> set[int]:
    found = set(roots)
    while True:
        expanded = found | {pid for pid, row in processes.items() if row[0] in found}
        if expanded == found:
            return found & processes.keys()
        found = expanded


def snapshot(pid: int, baseline: set[int], name: str) -> dict:
    entries = ps()
    tree = descendants(entries, {pid})
    # WebKit's XPC processes are launched by launchd rather than Tauri.
    xpc = (
        {
            child
            for child, row in entries.items()
            if child not in baseline and "/com.apple.WebKit." in row[3]
        }
        if name == "tauri"
        else set()
    )
    server = {
        child
        for child in tree
        if entries[child][0] == pid and "python" in entries[child][3].lower()
    }
    groups = {"total": tree | xpc, "shell": (tree | xpc) - server, "server": server}
    return {
        label: {
            "cpu_percent_ps": sum(entries[child][1] for child in pids),
            "rss_kib": sum(entries[child][2] for child in pids),
            "processes": sorted(Path(entries[child][3]).name for child in pids),
        }
        for label, pids in groups.items()
    }


def collect_events(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    return [
        json.loads(line)
        for line in path.read_text().splitlines(keepends=True)
        if line.endswith("\n")
    ]


def percentile(values: list[float], rank: float) -> float | None:
    if not values:
        return None
    values = sorted(values)
    position = (len(values) - 1) * rank
    lower = int(position)
    upper = min(lower + 1, len(values) - 1)
    return round(values[lower] + (values[upper] - values[lower]) * (position - lower), 3)


def run_trial(
    name: str, command: list[str], workspace: Path, capture: Path, duration: float
) -> dict:
    with tempfile.TemporaryDirectory(prefix=f"{name}-", dir=workspace) as temp:
        path = Path(temp)
        events_file = path / "events.jsonl"
        env = dict(
            os.environ,
            TELEMETRY_DB=str(path / "test.sqlite"),
            TELEMETRY_SIMULATE=str(capture),
            DESKTOP_BENCH_EVENTS=str(events_file),
        )
        baseline = set(ps())
        observations = []
        events = []
        samples = []
        with (path / "shell.log").open("w+") as log:
            launch = time.time() * 1000
            started = time.monotonic()
            child = subprocess.Popen(command, cwd=workspace, env=env, stdout=log, stderr=log)
            next_sample = started
            try:
                while child.poll() is None:
                    now = time.monotonic()
                    events = collect_events(events_file)
                    first_live = next((event for event in events if event["event"] == "live"), None)
                    if first_live is not None:
                        live_begin = first_live["epoch_ms"] - first_live["elapsed_ms"]
                        elapsed = time.time() - live_begin / 1000
                        if elapsed >= duration + 3.25:
                            break
                        if now >= next_sample and 2 <= elapsed < duration + 2:
                            samples.append(snapshot(child.pid, baseline, name))
                            next_sample = now + 1
                    if now - started > max(45, duration + 30):
                        observations.append(
                            "Timed out before completing the live measurement window."
                        )
                        break
                    time.sleep(0.1)
            finally:
                exited_before_stop = child.poll()
                if exited_before_stop is None:
                    child.send_signal(signal.SIGTERM)
                try:
                    child.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    child.terminate()
                    try:
                        child.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        child.kill()
                        child.wait()
                log.seek(0)
                log_output = log.read()
            # Retain diagnostic text only for failures. The launchers keep tokens off their logs.
            if exited_before_stop is not None:
                observations.append(
                    f"Launcher exited before measurement completed ({exited_before_stop})."
                )
            if log_output:
                observations.append(log_output[-2000:])

        startup = next((event for event in events if event["event"] == "startup"), None)
        script = next((event for event in events if event["event"] == "script"), None)
        live = [
            event
            for event in events
            if event["event"] == "live" and 2000 <= event["elapsed_ms"] <= (2 + duration) * 1000
        ]
        visible = [event for event in live if event["visible"]]
        latency = [event["epoch_ms"] - event["received_ms"] for event in visible]
        frames = [interval for event in visible for interval in event["frames"]]
        return {
            "startup_ms": round(startup["epoch_ms"] - launch, 3) if startup else None,
            "script_ms": round(script["epoch_ms"] - launch, 3) if script else None,
            "live_frames": len(live),
            "visible_live_frames": len(visible),
            "latency_p50_ms": percentile(latency, 0.5),
            "latency_p95_ms": percentile(latency, 0.95),
            "raf_intervals": len(frames),
            "raf_p50_ms": percentile(frames, 0.5),
            "raf_p95_ms": percentile(frames, 0.95),
            "raf_over_25ms": sum(interval > 25 for interval in frames),
            "resource_samples": samples,
            "launcher_exit_code": child.returncode,
            "observations": observations,
        }


def logical_size(path: Path) -> int:
    return sum(
        file.stat().st_size for file in path.rglob("*") if file.is_file() and not file.is_symlink()
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--capture",
        type=Path,
        default=ROOT / "local/captures/monza_tt_60hz_01.f1cap.zst",
    )
    parser.add_argument("--output", type=Path, default=ROOT / "local/benchmarks/desktop-macos.json")
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--seconds", type=float, default=15)
    parser.add_argument("--shell", choices=("tauri", "electron", "both"), default="both")
    parser.add_argument(
        "--workspace", type=Path, required=True, help="Empty writable scratch directory"
    )
    args = parser.parse_args()
    args.workspace = args.workspace.resolve()
    args.capture = args.capture.resolve(strict=True)
    if platform.system() != "Darwin" or args.runs < 1 or args.seconds < 2:
        parser.error("Use macOS, one or more runs, and at least two seconds per run.")
    args.workspace.mkdir(parents=True, exist_ok=True)
    if any(args.workspace.iterdir()):
        parser.error("The benchmark scratch directory must be empty.")
    ps()  # Fail before launching shells if process metrics are unavailable.
    shells = ["tauri", "electron"] if args.shell == "both" else [args.shell]
    sha = stage(args.workspace, "reuse" if "tauri" in shells else "electron")
    commands = {}
    sizes = {}
    if "tauri" in shells:
        manifest = args.workspace / "apps/desktop/src-tauri/Cargo.toml"
        cargo_target = args.workspace / "target"
        prior_target = DESKTOP / "src-tauri/target"
        if prior_target.is_dir():
            cargo_target.mkdir()
            subprocess.run(
                [
                    "/bin/cp",
                    "-cR",
                    str(prior_target / "release"),
                    str(cargo_target / "release"),
                ],
                check=True,
            )
        cargo_env = dict(
            os.environ,
            CARGO_HOME=str(ROOT / "local/rust/cargo"),
            RUSTUP_HOME=str(ROOT / "local/rust/rustup"),
        )
        subprocess.run(
            [
                str(ROOT / "local/rust/cargo/bin/cargo"),
                "build",
                "--release",
                "--offline",
                "--manifest-path",
                str(manifest),
                "--target-dir",
                str(cargo_target),
            ],
            env=cargo_env,
            check=True,
        )
        tauri = cargo_target / "release/telemetry-coach"
        commands["tauri"] = [str(tauri)]
        sizes["tauri_release_executable_bytes"] = tauri.stat().st_size
    if "electron" in shells:
        electron = DESKTOP / "node_modules/electron/dist/Electron.app"
        if not electron.exists():
            electron = (DESKTOP / "node_modules/electron").resolve() / "dist/Electron.app"
        commands["electron"] = [
            str(electron / "Contents/MacOS/Electron"),
            str(args.workspace / "apps/desktop"),
        ]
        sizes["electron_unmodified_app_logical_bytes"] = logical_size(electron)
    result = {
        "host_model": subprocess.check_output(
            ["/usr/sbin/sysctl", "-n", "hw.model"], text=True
        ).strip(),
        "host_arch": platform.machine(),
        "macos": platform.mac_ver()[0],
        "capture_name": args.capture.name,
        "instrumented_web_sha256": sha,
        "measurement_seconds_after_2s_live_warmup": args.seconds,
        "local_artifact_sizes": sizes,
        "trials": {shell: [] for shell in shells},
    }
    for trial in range(args.runs):
        order = shells if trial % 2 == 0 else list(reversed(shells))
        for shell in order:
            print(f"{shell}: run {trial + 1}/{args.runs}", flush=True)
            result["trials"][shell].append(
                run_trial(shell, commands[shell], args.workspace, args.capture, args.seconds)
            )
            args.output.parent.mkdir(exist_ok=True, parents=True)
            args.output.write_text(json.dumps(result, indent=2) + "\n")
            time.sleep(2)

    for shell, trials in result["trials"].items():
        startup = [trial["startup_ms"] for trial in trials if trial["startup_ms"] is not None]
        if startup:
            print(f"{shell} startup median: {statistics.median(startup):.1f} ms")


if __name__ == "__main__":
    main()
