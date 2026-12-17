import assert from "node:assert/strict";
import { EventEmitter, once } from "node:events";
import { readFile } from "node:fs/promises";
import { createServer } from "node:http";
import { after, before, test } from "node:test";
import { chromium } from "playwright-core";

const dist = new URL("../dist/", import.meta.url);
const types = {
  html: "text/html",
  css: "text/css",
  js: "text/javascript",
  woff2: "font/woff2",
};
const server = createServer(async (request, response) => {
  const { pathname } = new URL(request.url, "http://127.0.0.1");
  if (pathname === "/api/sessions") {
    response.writeHead(200, { "Content-Type": "application/json" });
    response.end("[]");
    return;
  }
  const file = pathname === "/" ? "index.html" : pathname.slice(1);
  if (file !== "index.html" && !/^assets\/[\w.-]+$/.test(file)) {
    response.writeHead(404).end();
    return;
  }
  try {
    const body = await readFile(new URL(file, dist));
    response.writeHead(200, {
      "Content-Type":
        types[file.split(".").at(-1)] ?? "application/octet-stream",
    });
    response.end(body);
  } catch {
    response.writeHead(404).end();
  }
});

let browser;
let url;
before(async () => {
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  url = `http://127.0.0.1:${server.address().port}/#token=synthetic`;
  browser = await chromium.launch({ channel: "chrome" });
});
after(async () => {
  await browser?.close();
  await new Promise((resolve, reject) =>
    server.close((error) => (error ? reject(error) : resolve())),
  );
});

const sessionId = 7;

function frame(id, speed) {
  return {
    type: "live",
    session_id: sessionId,
    track_id: 11,
    received_ms: id * 100,
    lap_time_ms: id * 100,
    sample: {
      session_time_s: id / 10,
      overall_frame: id,
      lap: 2,
      speed_kmh: speed,
      gear: 4,
      rpm: 10400,
      throttle: 0.6,
      brake: 0.1,
      steer: -0.2,
      distance_m: id * 10,
      x_m: id * 10,
      z_m: id * id,
    },
  };
}

for (const width of [1380, 390]) {
  test(`Live panels hold through pause, silence and disconnect at ${width}px`, async () => {
    const page = await browser.newPage({
      viewport: { width, height: 875 },
      hasTouch: width === 390,
    });
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    page.setDefaultTimeout(5000);
    try {
      await page.clock.install({ time: new Date("2026-01-01T00:00:00Z") });
      const sockets = new EventEmitter();
      const subscribe = () => {
        const pending = once(sockets, "subscribe", {
          signal: AbortSignal.timeout(5000),
        });
        void pending.catch(() => {});
        return pending;
      };
      await page.routeWebSocket("**/ws", (socket) => {
        socket.onMessage((data) => sockets.emit("subscribe", socket, data));
      });

      const firstConnection = subscribe();
      await page.goto(url);
      let [socket, message] = await firstConnection;
      assert.deepEqual(JSON.parse(message), {
        type: "subscribe",
        token: "synthetic",
      });
      const send = (event) => socket.send(JSON.stringify(event));
      const status = (state) =>
        page.locator(`.apex-connection[data-status="${state}"]`).waitFor();
      const panels = page.locator(".panels");
      const notice = page.locator(
        '[role="status"].apex-live-notice:not([data-testid="corner-tip"])',
      );
      const waitFrame = (id) =>
        page.locator(`.panels[data-frame="${id}"]`).waitFor();

      send({ type: "hello", status: "live", session_id: sessionId });
      await page.getByRole("button", { name: "Live", exact: true }).click();
      send(frame(1, 150));
      await waitFrame(1);
      send(frame(2, 170));
      await waitFrame(2);
      assert.equal(await panels.locator(".speedRead > b").innerText(), "170");
      await panels.locator(".circuit").waitFor();
      await panels.locator(".graphs .trace").first().waitFor();
      const tip = page.getByTestId("corner-tip");
      send({ type: "lap_closed", session_id: sessionId, lap: 1 });
      const report = {
        type: "report",
        session_id: sessionId,
        lap: 1,
        reason: null,
        corners: [
          {
            id: 4,
            coaching: {
              code: "wrong_gear",
              confidence: "low",
              advice: "Check exit speed.",
            },
          },
        ],
      };
      send(report);
      await tip.waitFor();
      assert.match(
        await tip.innerText(),
        /T4.*low confidence.*Check exit speed/,
      );
      send({ type: "lap_closed", session_id: sessionId, lap: 2 });
      send(report);
      await tip.waitFor({ state: "hidden" });
      send({ ...report, lap: 2, corners: [], reason: "reference_missing" });
      await tip.waitFor();
      send({ type: "lap_closed", session_id: sessionId, lap: 1 });
      send(report);
      const beforeHold = await panels.innerHTML();

      for (const [state, label] of [
        ["paused", "Paused"],
        ["waiting", "No signal · Last frame"],
      ]) {
        send({ type: "status", status: state, session_id: sessionId });
        await status(state);
        assert.equal(await notice.innerText(), label);
        assert.equal(await panels.count(), 1, `panels retained while ${state}`);
        assert.equal(
          await panels.innerHTML(),
          beforeHold,
          `frame held while ${state}`,
        );
      }

      const reconnect = subscribe();
      assert.match(await tip.innerText(), /Lap 2.*No compatible earlier lap/);
      await socket.close({ code: 1011, reason: "Synthetic disconnect" });
      await status("offline");
      assert.equal(await notice.innerText(), "Disconnected · Last frame");
      assert.equal(await panels.count(), 1, "panels retained while offline");
      assert.equal(
        await panels.innerHTML(),
        beforeHold,
        "frame held while offline",
      );

      await page.clock.runFor(1000);
      [socket] = await reconnect;
      send({ type: "hello", status: "live", session_id: sessionId });
      await status("live");
      assert.equal(
        await panels.innerHTML(),
        beforeHold,
        "old frame held until the next live sample",
      );
      send(frame(3, 200));
      await waitFrame(3);
      assert.equal(await notice.count(), 0, "fresh frame clears the notice");
      assert.equal(await panels.locator(".speedRead > b").innerText(), "200");
      assert.ok(
        await page.evaluate(
          () => document.documentElement.scrollWidth <= innerWidth,
        ),
        "dashboard fits the viewport",
      );

      const next = subscribe();
      await socket.close({ code: 1011 });
      await status("offline");
      await page.clock.runFor(1000);
      [socket] = await next;
      send({
        type: "hello",
        status: "live",
        session_id: sessionId,
        generation: "after-rewind",
      });
      await status("live");
      assert.equal(await panels.count(), 0, "missed rewind clears held frame");
      send(frame(4, 201));
      await waitFrame(4);
      send({ type: "status", status: "ended" });
      await status("ended");
      await page
        .getByRole("heading", { name: "Waiting for telemetry" })
        .waitFor();
      assert.equal(await panels.count(), 0, "ended session clears the panels");
      assert.deepEqual(errors, []);
    } finally {
      await page.close();
    }
  });
}
