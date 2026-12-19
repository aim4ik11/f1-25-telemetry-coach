import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { existsSync } from "node:fs";
import { once } from "node:events";
import { copyFile, mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { createInterface } from "node:readline";
import { chromium } from "playwright-core";

assert.equal(
  process.argv.length,
  3,
  "Usage: node tests/recurrences.mjs <EXP-02 snapshot>",
);
for (const width of [1380, 390]) {
  let browser;
  let server;
  const root = await mkdtemp(join(tmpdir(), "telemetry-recurrences-"));

  try {
    const db = join(root, "sessions.sqlite");
    const source = resolve(process.argv[2]);
    assert.ok(
      !existsSync(source + "-wal") && !existsSync(source + "-journal"),
      "Use a closed SQLite snapshot",
    );
    await copyFile(source, db);
    server = spawn(
      "../server/.venv/bin/python",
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

    const page = await browser.newPage({
      viewport: { width, height: 875 },
      hasTouch: width < 500,
    });
    const pageErrors = [];
    page.on("pageerror", (error) => pageErrors.push(error.message));
    page.setDefaultTimeout(15000);

    await page.goto(url);
    const nav = page.getByRole("navigation");
    const sessions = page.locator(".hist-list button");
    await nav.getByRole("button", { name: "Sessions", exact: true }).click();
    await sessions.filter({ hasText: "Spa-Francorchamps" }).first().click();
    const toggle = page.getByRole("button", {
      name: "Recurring patterns",
      exact: true,
    });
    assert.equal(await toggle.getAttribute("aria-expanded"), "false");
    const endpoint = "**/recurrences";
    await page.route(endpoint, (route) => route.abort(), { times: 1 });
    await toggle.click();
    const retry = page.getByRole("button", { name: "Retry", exact: true });
    await retry.waitFor();
    await page.route(
      endpoint,
      (route) =>
        route.fulfill({
          json: {
            valid_laps: 3,
            excluded_laps: 0,
            analyzed_laps: 3,
            patterns: [],
          },
        }),
      { times: 1 },
    );
    await retry.click();
    await page.getByText("No recurring patterns detected.").waitFor();
    await page.getByText("Corner coverage unavailable.").waitFor();
    await toggle.click();
    await page.route(
      endpoint,
      (route) =>
        route.fulfill({
          json: {
            valid_laps: 3,
            excluded_laps: 0,
            analyzed_laps: 3,
            patterns: [
              {
                kind: "traction_loss",
                corner_id: 6,
                hits: [1, 2, 3].map((lap) => ({ lap, distance_m: 100 })),
                severity: null,
                priority: null,
              },
            ],
            carried_laps: [5],
            coverage: [
              {
                corner_id: 6,
                passes: [
                  {
                    lap: 1,
                    status: "valid",
                    invalidation: "none",
                    events: ["traction_loss"],
                  },
                  {
                    lap: 4,
                    status: "invalid",
                    invalidation: "during",
                    events: ["traction_loss"],
                  },
                  {
                    lap: 5,
                    status: "invalid_gap",
                    invalidation: "at_start",
                    incomplete: true,
                    carry_from: 4,
                    events: ["traction_loss"],
                  },
                ],
                skipped_laps: [6],
              },
            ],
          },
        }),
      { times: 1 },
    );
    await toggle.click();
    await page.getByText("Severity unavailable.", { exact: true }).waitFor();
    assert.equal(
      await page.getByText("Priority 1", { exact: true }).count(),
      0,
    );
    await page
      .getByRole("heading", { name: "All-attempt corner coverage" })
      .waitFor();
    await page.getByText(/Confirmed penalty carryovers.*4 → 5/).waitFor();
    const coverage = page.locator(".recurrences-coverage");
    await coverage.getByText("Observed passes: 3 · Skipped laps: 1").waitFor();
    const lapFilter = coverage.getByLabel("Filter passes by lap");
    await lapFilter.selectOption("5");
    await coverage
      .getByText("Lap 5 · Unfinished · Invalid with gap", { exact: true })
      .waitFor();
    await coverage.getByText("Game penalty carried from lap 4").waitFor();
    await lapFilter.selectOption("4");
    await coverage.getByText("Lap 4 · Invalid", { exact: true }).waitFor();
    await coverage
      .getByText("Invalidated during corner", { exact: true })
      .waitFor();
    assert.equal(
      await coverage.getByText("Lap 1 · Valid", { exact: true }).count(),
      0,
    );
    await lapFilter.selectOption("6");
    await coverage
      .getByText("Skipped laps: 6 · Insufficient corner coverage")
      .waitFor();
    assert.equal(await coverage.locator(".recurrences-passes li").count(), 0);
    await toggle.click();
    // Real data from an unmodified private snapshot for evidence navigation.
    for (const [track, corner, expectedLaps] of [
      ["Spa-Francorchamps", 6, [9, 11, 15]],
      ["Interlagos", 7, [5, 16, 17]],
    ]) {
      // Original series A is the oldest session for each track.
      await sessions.filter({ hasText: track }).last().click();
      assert.equal(await toggle.getAttribute("aria-expanded"), "false");
      const response = page.waitForResponse((response) =>
        response.url().endsWith("/recurrences"),
      );
      await toggle.click();
      const report = await (await response).json();
      const pattern = report.patterns.find(
        (pattern) =>
          pattern.kind === "traction_loss" &&
          pattern.corner_id === corner &&
          expectedLaps.every((lap) =>
            pattern.hits.some((hit) => hit.lap === lap),
          ),
      );
      assert.ok(
        pattern,
        `Expected traction loss in ${track} T${corner} on laps ${expectedLaps}`,
      );
      assert.deepEqual(
        pattern.hits.map((hit) => hit.lap),
        expectedLaps,
      );
      assert.equal(pattern.priority, 1);
      assert.ok(pattern.severity?.score > 0);
      assert.ok(pattern.severity.controls >= 3);
      const priority = page.getByText("Priority 1", { exact: true });
      await priority.waitFor();
      const card = page
        .locator(".recurrences-patterns > li")
        .filter({ has: priority });
      assert.equal(await card.count(), 1);
      for (const label of [
        "Typical minimum",
        "Baseline minimum",
        "Control laps",
        "Window",
        "Score",
      ]) {
        await card.getByText(label, { exact: true }).waitFor();
      }
      const hit = pattern.hits[0];
      const lapPath = new RegExp(`/laps/${hit.lap}/driving$`);
      const driving = page.waitForResponse((r) => lapPath.test(r.url()));
      const evidence = page
        .getByRole("button", {
          name: `View driving analysis · Lap ${hit.lap} · ${Math.round(hit.distance_m)} m`,
        })
        .first();
      await evidence.click();
      assert.equal((await driving).status(), 200);
      await page
        .getByRole("heading", { name: `Lap ${hit.lap}`, exact: true })
        .waitFor();
      assert.equal(
        await page
          .locator("details[open] > summary")
          .filter({ hasText: "Driving analysis" })
          .count(),
        1,
      );
      assert.ok(
        await page.evaluate(
          () => document.documentElement.scrollWidth <= innerWidth,
        ),
      );
      // Closing and reopening evidence on the already selected lap must work.
      const summary = page.locator(".driving > summary");
      await summary.click();
      assert.equal(await page.locator(".driving[open]").count(), 0);
      const reopened = page.waitForResponse((r) => lapPath.test(r.url()));
      await evidence.click();
      assert.equal((await reopened).status(), 200);
      assert.equal(await page.locator(".driving[open]").count(), 1);
      assert.ok(
        await summary.evaluate((element) => document.activeElement === element),
      );
      await toggle.click();
    }
    assert.deepEqual(pageErrors, []);
    console.log("recurrences", width, "passed");
    await page.close();
  } finally {
    if (browser) await browser.close();
    if (server && server.exitCode === null && server.signalCode === null) {
      const stopped = once(server, "exit");
      server.stdin.end();
      await stopped;
    }
    await rm(root, { force: true, recursive: true });
  }
}
