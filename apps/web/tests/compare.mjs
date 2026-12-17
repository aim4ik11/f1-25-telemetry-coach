import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { existsSync } from "node:fs";
import { once } from "node:events";
import { copyFile, readFile, mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { createInterface } from "node:readline";
import { chromium } from "playwright-core";

assert.equal(
  process.argv.length,
  3,
  "Usage: node tests/compare.mjs <Monza database>",
);
const monza = JSON.parse(
  await readFile(
    new URL("../../../data/tracks/monza.draft.json", import.meta.url),
    "utf8",
  ),
);
for (const width of [1380, 390]) {
  let browser;
  let server;
  const root = await mkdtemp(join(tmpdir(), "telemetry-compare-"));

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
      await laps.filter({ hasText: "1:22.843" }).click();
      const panel = page.locator(".cmp-panel");
      await panel
        .locator("summary")
        .filter({ hasText: "Compare laps" })
        .click();
      await panel.getByText(/compound: 17 vs 16/).waitFor();
      await panel
        .getByLabel("Reference", { exact: true })
        .selectOption("?session=4&lap=1");
      await panel.getByText(/Manual selection/).waitFor();
      const grid = panel.locator(".cmp-grid");
      await grid.waitFor();
      await panel.getByText("Finish delta -1.136 s").waitFor();
      const slider = grid.getByLabel("Distance");
      const label = grid.locator(".cmp-map strong");
      const initial = await label.innerText();
      if (process.env.COMPARE_SCREEN)
        await panel.screenshot({
          path: "../../local/compare" + width + ".png",
        });
      const corners = panel.locator(".cmp-corners");
      await corners.waitFor();
      assert.equal(
        await corners.getByRole("button").count(),
        monza.corners.length,
      );
      for (const corner of monza.corners) {
        const button = corners.getByRole("button", {
          name: new RegExp("^Turn " + corner.id + "\\b"),
        });
        await button.click();
        assert.equal(await label.innerText(), corner.apex_m + " m");
        assert.equal(await button.getAttribute("aria-current"), "location");
      }
      await slider.press("End");
      assert.notEqual(await label.innerText(), initial);
      assert.equal(await slider.inputValue(), await slider.getAttribute("max"));
      const cursors = await grid
        .locator(".cmp-row svg line")
        .evaluateAll((lines) => lines.map((l) => l.getAttribute("x1")));
      assert.ok(cursors.length >= 2 && cursors.every((x) => x === "1000"));
      assert.ok(
        await page.evaluate(
          () => document.documentElement.scrollWidth <= innerWidth,
        ),
      );

      for (const kind of ["lap", "session"]) {
        const [file] = await Promise.all([
          page.waitForEvent("download"),
          page
            .getByRole("button", { name: "Export " + kind, exact: true })
            .click(),
        ]);
        const path = join(root, kind + ".apex");
        await file.saveAs(path);
        const doc = JSON.parse(await readFile(path, "utf8"));
        assert.equal(doc.version, 1);
        assert.equal(doc.laps.length, kind === "lap" ? 1 : 3);
      }
      const input = page.locator(".exchange input[type=file]");
      const path = join(root, "lap.apex");
      await input.setInputFiles(path);
      await page.getByText(/Imported session #/).waitFor();
      await sessions.nth(4).waitFor();
      await input.setInputFiles(path);
      await page.getByText(/already been imported/).waitFor();
      assert.equal(await sessions.count(), 5);
      await panel.getByLabel("Reference").selectOption("?session=5&lap=2");
      await panel.getByText(/Imported data is excluded/).waitFor();
      await grid.waitFor();
      await sessions.nth(2).click();
      await laps.filter({ hasText: "1:23.311" }).click();
      await panel.locator(":scope > summary").click();
      await panel.getByText(/Fastest previous lap/).waitFor();
      await grid.waitFor();

      const [first, second] = monza.corners;
      await page.route("**/compare", async (route) => {
        const response = await route.fetch();
        const comparison = await response.json();
        await route.fulfill({
          response,
          json: {
            ...comparison,
            points: [
              {
                distance_m: first.apex_m,
                delta_ms: 0,
                a: { elapsed_ms: 42000, speed_kmh: 72 },
                b: { elapsed_ms: 42000, speed_kmh: 90 },
              },
            ],
            corners: [
              {
                ...first,
                elapsed_delta_s: 0.125,
                speed_delta_s: -0.25,
                apex_speed_a_kmh: 72,
                apex_speed_b_kmh: 90,
              },
              {
                ...second,
                elapsed_delta_s: 0.125,
                speed_delta_s: null,
                apex_speed_a_kmh: null,
                apex_speed_b_kmh: null,
              },
            ],
          },
        });
      });
      const summary = panel.locator(":scope > summary");
      await summary.click();
      await grid.waitFor({ state: "detached" });
      await summary.click();
      const firstTurn = corners.getByRole("button", { name: /^Turn 1\b/ });
      const secondTurn = corners.getByRole("button", { name: /^Turn 2\b/ });
      const signWarning = "Opposite signs · use timed delta";
      const outsideTrace = "Apex outside recorded trace";
      await firstTurn.getByText(signWarning, { exact: true }).waitFor();
      assert.equal(await firstTurn.getByText(outsideTrace).count(), 0);
      assert.equal(await firstTurn.isDisabled(), true);
      await firstTurn.getByText("72.0 km/h", { exact: true }).waitFor();
      await secondTurn.getByText(outsideTrace, { exact: true }).waitFor();
      assert.equal(await secondTurn.getByText(signWarning).count(), 0);
      assert.deepEqual(pageErrors, []);
      console.log("Comparison and exchange passed at " + width + "px");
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
