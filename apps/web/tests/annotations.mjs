import assert from "node:assert/strict";
import { spawn, execFileSync } from "node:child_process";
import { once } from "node:events";
import { mkdtemp, readFile, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { createInterface } from "node:readline";
import { chromium } from "playwright-core";

const root = await mkdtemp(join(tmpdir(), "telemetry-annotations-"));
const python = "../server/.venv/bin/python";
const db = join(root, "sessions.sqlite");
let server;
let browser;
try {
  execFileSync(python, [
    "-c",
    `
from pathlib import Path
import sys
sys.path.insert(0, "../../tools")
from benchmark_report import seed, Store
path = Path(sys.argv[1])
sid = seed(path, 1)
with Store(path) as store:
    store.finish(sid, {"reason": "finished"})
`,
    db,
  ]);
  server = spawn(
    python,
    [
      "-m",
      "telemetry_coach.dashboard",
      "--db",
      db,
      "--web",
      "dist",
      "--port",
      "0",
      "--udp-port",
      "0",
      "--stop-on-eof",
    ],
    {
      env: { ...process.env, PYTHONPATH: "../server/src" },
      stdio: ["pipe", "pipe", "inherit"],
    },
  );
  const lines = createInterface({ input: server.stdout });
  const url = await Promise.race([
    once(lines, "line").then(([line]) => JSON.parse(line).url),
    once(server, "exit").then(([code]) => {
      throw new Error(`Dashboard exited before readiness (${code})`);
    }),
  ]);
  browser = await chromium.launch({ channel: "chrome" });
  for (const width of [1380, 390]) {
    const page = await browser.newPage({
      viewport: { width, height: 875 },
      hasTouch: width < 500,
    });
    page.setDefaultTimeout(7500);
    const errors = [];
    page.on("response", (r) => {
      if (r.status() >= 500) errors.push(r.status());
    });
    page.on("pageerror", (error) => errors.push(error.message));
    await page.goto(url);
    const button = (name) => page.getByRole("button", { name, exact: true });
    await page
      .getByRole("navigation")
      .getByRole("button", { name: "Sessions", exact: true })
      .click();
    const laps = page.locator(".hist-laps button");
    await laps.nth(1).waitFor();
    const dialog = page.getByRole("dialog");
    async function open(index, status = 200, query = "") {
      await laps.nth(index).click();
      const pending = page.waitForResponse(
        (r) =>
          r.url().endsWith("/annotations" + query) &&
          r.request().method() === "GET",
      );
      await button("Label corners").click();
      const response = await pending;
      assert.ok(
        [status].flat().includes(response.status()),
        `Expected ${status}, received ${response.status()}`,
      );
      await dialog.waitFor();
      if (status !== 200) return;
      const sheet = await response.json();
      assert.equal(sheet.corners.length, 11);
      assert.ok(sheet.points.length > 5000);
      assert.ok(sheet.points.some((p) => p.a.gear === 4 && p.b.gear === 4));
      assert.doesNotMatch(
        JSON.stringify(sheet),
        /"(coaching|advice|confidence|secondary|facts)":/,
      );
      return sheet;
    }
    await open(0, 409);
    await dialog.getByRole("button", { name: "Retry" }).waitFor();
    const reference = dialog.getByLabel("Reference B");
    const fixed = await reference
      .locator('option[value*="lap=2"]')
      .getAttribute("value");
    assert.ok(fixed);
    async function choose(value, status = 200) {
      const pending = page.waitForResponse(
        (r) =>
          r.url().endsWith("/annotations" + value) &&
          r.request().method() === "GET",
      );
      await reference.selectOption(value);
      const response = await pending;
      assert.equal(response.status(), status);
      return status === 200 ? response.json() : undefined;
    }
    const early = await choose(fixed);
    assert.equal(early.lap, 1);
    assert.equal(early.reference.number, 2);
    assert.deepEqual(early.labels, []);
    await dialog.getByRole("radio", { name: "Uncertain" }).check();
    const earlyNote = dialog.getByRole("textbox");
    await earlyNote.fill("Draft for chosen B");
    page.once("dialog", (d) => d.dismiss());
    await reference.selectOption("");
    assert.equal(await reference.inputValue(), fixed);
    assert.equal(await earlyNote.inputValue(), "Draft for chosen B");
    await button("Save & next").click();
    await dialog.getByText(/1 \/ 11 labelled/).waitFor();
    await button("Close").click();
    await open(1, [400, 409], fixed);
    assert.equal(await reference.inputValue(), fixed);
    await choose("");
    await button("Close").click();
    const autoUnavailable = await open(0, 409);
    assert.equal(autoUnavailable, undefined);
    const restoredEarly = await choose(fixed);
    assert.equal(restoredEarly.dataset, early.dataset);
    assert.equal(restoredEarly.labels[0].code, "uncertain");
    await dialog.getByRole("radio", { name: "Uncertain" }).waitFor();
    await button("Clear label").click();
    await dialog.getByText(/0 \/ 11 labelled/).waitFor();
    await choose("", 409);
    await page.keyboard.press("Escape");
    await dialog.waitFor({ state: "hidden" });
    const sheet = await open(1);
    assert.deepEqual(sheet.labels, []);
    const uncertain = dialog.getByRole("radio", { name: "Uncertain" });
    await uncertain.waitFor();
    assert.equal(await dialog.getByRole("radio").count(), 10);
    assert.equal(await dialog.locator(".annotation-graph svg").count(), 6);
    assert.equal(await dialog.locator("input:checked").count(), 0);
    assert.ok(await button("Save & next").isDisabled());
    assert.ok(
      await dialog.evaluate((el) => el.scrollWidth <= el.clientWidth + 1),
    );
    if (process.env.ANN_SCREEN)
      await page.screenshot({
        path: join(tmpdir(), `annotation-${width}.png`),
      });
    await uncertain.check();
    const note = dialog.getByRole("textbox");
    await note.fill("Two possible explanations");
    page.once("dialog", (d) => d.dismiss());
    await button("Next").click();
    assert.equal(await note.inputValue(), "Two possible explanations");
    await page.route("**/annotations", (route) => route.abort(), { times: 1 });
    await button("Save & next").click();
    await dialog
      .getByRole("alert")
      .filter({ hasText: /could not save/i })
      .waitFor();
    assert.equal(await note.inputValue(), "Two possible explanations");
    await button("Save & next").click();
    await dialog.getByText(/1 \/ 11 labelled/).waitFor();
    assert.equal(await note.inputValue(), "");
    await button("Close").click();
    const restored = await open(1);
    assert.equal(restored.dataset, sheet.dataset);
    assert.equal(restored.labels[0].code, "uncertain");
    await uncertain.waitFor();
    assert.ok(await uncertain.isChecked());
    await dialog.getByRole("radio", { name: "Late braking" }).check();
    await button("Save & next").click();
    await dialog.getByRole("heading", { name: /Corner 2 ·/ }).waitFor();
    const pending = page.waitForEvent("download");
    await button("Export saved labels").click();
    const download = await pending;
    const exported = JSON.parse(await readFile(await download.path(), "utf8"));
    assert.equal(exported.dataset, sheet.dataset);
    assert.equal(exported.labels.length, 1);
    assert.equal(exported.labels[0].code, "late_brake");
    assert.equal(exported.labels[0].apex_m, 934);
    assert.ok(!("points" in exported));
    await button("Previous").click();
    await button("Clear label").click();
    await dialog.getByText(/0 \/ 11 labelled/).waitFor();
    await uncertain.check();
    await note.fill("Do not silently reassign");
    await page.route(
      "**/annotations",
      (route) => route.fulfill({ status: 409 }),
      { times: 1 },
    );
    await button("Save & next").click();
    const reload = button("Reload comparison");
    await reload.waitFor();
    page.once("dialog", (d) => d.dismiss());
    await reload.click();
    assert.equal(await note.inputValue(), "Do not silently reassign");
    page.once("dialog", (d) => d.accept());
    await reload.click();
    await uncertain.waitFor();
    assert.equal(await note.inputValue(), "");
    assert.equal(await uncertain.isChecked(), false);
    await button("Close").click();
    assert.deepEqual(errors, []);
    await page.close();
    console.log("Blind annotation workflow passed at " + width + "px");
  }
} finally {
  if (browser) await browser.close();
  if (server && server.exitCode === null && server.signalCode === null) {
    const stopped = once(server, "exit");
    server.stdin.end();
    await stopped;
  }
  await rm(root, { force: true, recursive: true });
}
