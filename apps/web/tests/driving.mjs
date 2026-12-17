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
  "Usage: node tests/driving.mjs <three-track v0.6 database>",
);
for (const width of [1380, 390]) {
  let browser;
  let server;
  const root = await mkdtemp(join(tmpdir(), "telemetry-driving-"));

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

    try {
      await page.goto(url);
      await page.getByRole("button", { name: "Sessions", exact: true }).click();
      await page
        .locator(".hist-list button")
        .filter({ hasText: "Monza" })
        .click();
      await page
        .locator(".hist-laps button")
        .filter({ hasText: "1:22.717" })
        .click();
      const compare = page.locator(".cmp-panel");
      const open = compare.locator(":scope > summary");
      await open.click();
      await compare.locator(".cmp-corners button").first().waitFor();
      assert.equal(await compare.locator(".cmp-advice").count(), 0);
      const goal = page.getByLabel("Session goal", { exact: true });
      async function change(value) {
        const updated = page.waitForResponse(
          (r) => r.request().method() === "PATCH" && r.url().endsWith("/goal"),
        );
        await goal.selectOption(value);
        assert.equal((await updated).status(), 200);
      }
      await change("push");
      const turn = compare
        .locator(".cmp-corners li")
        .filter({ hasText: "Turn 4" });
      // ADR 007: the linked T4–T5 chicane gains 0.050 s overall.
      // Waiting for the new push classification also excludes stale strategy data.
      await turn
        .getByText("No supported classification", { exact: true })
        .waitFor();
      const fifth = compare
        .locator(".cmp-corners li")
        .filter({ hasText: "Turn 5" });
      await fifth.getByText("No significant loss", { exact: true }).waitFor();
      assert.equal(await turn.locator(".cmp-advice").count(), 0);
      assert.equal(await fifth.locator(".cmp-advice").count(), 0);
      await turn.locator("summary").press("Enter");
      assert.ok(await turn.locator("details").evaluate((el) => el.open));
      assert.ok(
        await page.evaluate(
          () => document.documentElement.scrollWidth <= innerWidth,
        ),
      );
      await change("consistency");
      await compare.locator(".cmp-coaching-note").waitFor();
      assert.equal(await compare.locator(".cmp-advice").count(), 0);
      await open.click();
      const panel = page.locator(".driving");
      await page.route("**/driving", (route) => route.abort(), { times: 1 });
      await panel.locator("summary").click();
      const retry = panel.getByRole("button", { name: "Retry" });
      const pending = page.waitForResponse((r) => r.url().endsWith("/driving"));
      await retry.click();
      const result = await (await pending).json();
      assert.deepEqual(result.missing, []);
      const events = result.events;
      const corrections = events.filter((e) =>
        e.types.includes("countersteer"),
      );
      for (const m of [1020, 2224])
        assert.ok(corrections.some((e) => e.start_m <= m && e.end_m >= m));
      assert.ok(!events.some((e) => e.types.includes("off_track")));
      const buttons = panel.locator(".driving-event > button");
      await buttons.first().waitFor();
      assert.equal(await buttons.count(), events.length);
      assert.ok(
        await page.evaluate(
          () => document.documentElement.scrollWidth <= innerWidth,
        ),
      );
      const event = corrections[0];
      await buttons.nth(events.indexOf(event)).click();
      await page.waitForFunction(
        (t) =>
          Math.abs(
            Number(document.querySelector(".apex-timeline input")?.value) - t,
          ) < 60,
        event.start_ms,
      );
      await page.getByRole("button", { name: "Sessions", exact: true }).click();
      await panel.locator("summary").click();
      await panel
        .locator(".driving-timeline button")
        .nth(events.indexOf(corrections[1]))
        .click();
      await page.waitForFunction(
        (t) =>
          Math.abs(
            Number(document.querySelector(".apex-timeline input")?.value) - t,
          ) < 60,
        corrections[1].start_ms,
      );
      await page.getByRole("button", { name: "Sessions", exact: true }).click();
      await panel.locator("summary").click();
      const breakdown = panel
        .locator(".driving-event")
        .nth(events.indexOf(event))
        .locator(".driving-breakdown");
      await breakdown.locator("summary").click();
      const observed = event.observations.find((o) =>
        o.types.includes("countersteer"),
      );
      assert.ok(observed.start_ms > event.start_ms);
      await breakdown.getByRole("button", { name: /Countersteer/ }).click();
      await page.waitForFunction(
        (t) =>
          Math.abs(
            Number(document.querySelector(".apex-timeline input")?.value) - t,
          ) < 60,
        observed.start_ms,
      );
      console.log(
        width,
        "Monza PB",
        events.length,
        "groups, group, timeline and correction replay OK",
      );
      assert.deepEqual(pageErrors, []);
    } finally {
      await page.close();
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
}
