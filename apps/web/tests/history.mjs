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
  "Usage: node tests/history.mjs <Monza database>",
);
const root = await mkdtemp(join(tmpdir(), "telemetry-history-"));
let browser;
let server;

function responseFor(page, method, path) {
  return page.waitForResponse(
    (response) =>
      response.request().method() === method &&
      path.test(new URL(response.url()).pathname),
  );
}

async function chooseGoal(page, field, goal) {
  const response = responseFor(page, "PATCH", /^\/api\/sessions\/\d+\/goal$/);
  await page.getByLabel(field, { exact: true }).selectOption(goal);
  assert.equal((await response).status(), 200);
}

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
  for (const width of [1380, 390]) {
    const page = await browser.newPage({
      viewport: { width, height: 875 },
      hasTouch: width < 500,
    });
    const pageErrors = [];
    page.on("pageerror", (error) => pageErrors.push(error.message));
    page.setDefaultTimeout(5000);

    const nav = page.getByRole("navigation");
    const sessions = page.locator(".hist-list button");
    const laps = page.locator(".hist-laps button");
    async function openPractice() {
      await nav.getByRole("button", { name: "Sessions", exact: true }).click();
      await sessions.nth(3).waitFor();
      assert.equal(await sessions.count(), 4);
      await sessions.first().click();
      await laps.nth(2).waitFor();
      assert.equal(await laps.count(), 3);
    }

    try {
      await page.goto(url);
      await openPractice();
      for (const [index, time] of [
        "1:22.843",
        "1:24.090",
        "1:23.311",
        "1:24.618",
      ].entries()) {
        await sessions.nth(index).click();
        await page
          .locator(".hist-stats")
          .getByText(time, { exact: true })
          .first()
          .waitFor();
      }
      await sessions.first().click();
      await page.getByText("1:22.843", { exact: true }).first().waitFor();
      assert.ok(
        await page.evaluate(
          () => document.documentElement.scrollWidth <= innerWidth,
        ),
      );

      const replay = page.getByRole("button", { name: "Replay", exact: true });
      await replay.waitFor();
      await page.getByText("Surface °C").waitFor();
      if (process.env.HISTORY_SCREEN)
        await page.screenshot({
          path: "../../local/history" + width + ".png",
          fullPage: true,
        });
      assert.ok(await replay.isEnabled());
      await laps.last().click();
      assert.ok(
        await replay.isDisabled(),
        "The unfinished pit lap cannot be replayed",
      );

      const fastest = laps.filter({ hasText: "1:22.843" });
      await fastest.click();
      const sessionGoal = width === 1380 ? "race_pace" : "consistency";
      const lapGoal = width === 1380 ? "qualifying" : "push";
      await chooseGoal(page, "Session goal", sessionGoal);
      await chooseGoal(page, "Lap goal", lapGoal);

      await page.reload();
      await openPractice();
      assert.equal(
        await page.getByLabel("Session goal", { exact: true }).inputValue(),
        sessionGoal,
      );
      assert.equal(
        await page.getByLabel("Lap goal", { exact: true }).inputValue(),
        lapGoal,
      );
      await replay.click();
      await page.locator(".circuit").waitFor();
      await page.getByRole("button", { name: "Play", exact: true }).waitFor();

      await openPractice();
      const profile = page.getByRole("button", {
        name: "Driver profile",
        exact: true,
      });
      const dialog = page.getByRole("dialog", { name: "Driver profile" });
      const profileName = dialog.getByLabel("Profile name", { exact: true });
      const name = `Test driver ${width}`;
      if (width === 390) {
        await page.route("**/api/profile", (route) => route.abort(), {
          times: 1,
        });
        await profile.click();
        await dialog
          .getByText(
            "Could not load the profile. Check the server connection and retry.",
          )
          .waitFor();
        await dialog
          .getByRole("button", { name: "Retry", exact: true })
          .click();
      } else {
        await profile.click();
      }
      await profileName.fill(name);
      const saved = responseFor(page, "PUT", /^\/api\/profile$/);
      await dialog
        .getByRole("button", { name: "Save profile", exact: true })
        .click();
      assert.equal((await saved).status(), 200);
      await dialog
        .getByText("Profile saved for your next session.", { exact: true })
        .waitFor();
      assert.ok(
        await page.evaluate(
          () => document.documentElement.scrollWidth <= innerWidth,
        ),
      );

      await page.reload();
      await openPractice();
      await profile.click();
      await page.waitForFunction(
        (expected) =>
          document.querySelector("dialog input")?.value === expected,
        name,
      );
      assert.equal(await profileName.inputValue(), name);
      assert.deepEqual(pageErrors, []);
      console.log(`History, Replay and Profile passed at ${width}px`);
    } finally {
      await page.close();
    }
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
