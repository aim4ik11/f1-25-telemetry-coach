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
  "Usage: node tests/track-maps.mjs <EXP-02 snapshot>",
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

    await page.goto(url);
    const nav = page.getByRole("navigation");
    const sessions = page.locator(".hist-list button");
    const laps = page.locator(".hist-laps button");
    await nav.getByRole("button", { name: "Sessions", exact: true }).click();
    for (const [name, slug, lap, turn] of [
      ["Spa-Francorchamps", "spa", "1:46.665", 6],
      ["Interlagos", "interlagos", "1:11.154", 2],
      ["Montréal", "montreal", "1:15.877", 8],
    ]) {
      const catalog = JSON.parse(
        await readFile(
          new URL(
            "../../../data/tracks/" + slug + ".draft.json",
            import.meta.url,
          ),
          "utf8",
        ),
      );
      await sessions.filter({ hasText: name }).first().click();
      await laps.filter({ hasText: lap }).click();
      const panel = page.locator(".cmp-panel");
      await panel
        .locator("summary")
        .filter({ hasText: "Compare laps" })
        .click();
      const map = panel.locator(".corner-map");
      const markers = map.locator(".corner-map-marker");
      await markers.last().waitFor();
      assert.equal(await markers.count(), catalog.corners.length);
      const positions = await markers
        .locator("text")
        .evaluateAll((nodes) =>
          nodes.map((el) => el.getBoundingClientRect().toJSON()),
        );
      for (const [i, a] of positions.entries())
        for (const b of positions.slice(i + 1)) {
          assert.ok(
            a.right <= b.left ||
              b.right <= a.left ||
              a.bottom <= b.top ||
              b.bottom <= a.top,
          );
        }
      const target = markers.nth(turn - 1);
      if (width < 500) await target.tap();
      else await target.click();
      await map.locator(".corner-map-linked").waitFor();
      assert.equal(await target.getAttribute("aria-current"), "location");
      assert.equal(
        await panel.locator(".cmp-map strong").innerText(),
        catalog.corners[turn - 1].apex_m + " m",
      );
      if (process.env.MAP_SCREEN)
        await map.screenshot({ path: join(tmpdir(), slug + width + ".png") });
      await markers.last().press("Enter");
      assert.equal(
        await panel.locator(".cmp-map strong").innerText(),
        catalog.corners.at(-1).apex_m + " m",
      );
      await page.getByRole("button", { name: "Label corners" }).click();
      const blind = page.getByRole("dialog");
      await blind.locator(".annotation-map summary").click();
      await blind
        .locator(".corner-map-marker")
        .nth(turn - 1)
        .click();
      await blind
        .getByRole("heading", { name: new RegExp("Corner " + turn + " ·") })
        .waitFor();
      await blind.getByRole("slider").press("End");
      assert.equal(
        await blind
          .locator(".corner-map-marker")
          .nth(turn - 1)
          .getAttribute("aria-current"),
        "location",
      );
      assert.equal(await blind.locator(".cmp-coaching").count(), 0);
      await blind.getByRole("button", { name: "Close" }).click();
      // Simulate a dropout on side A at the apex, with a second gap between metres.
      await panel
        .locator("summary")
        .filter({ hasText: "Compare laps" })
        .click();
      await map.waitFor({ state: "detached" });
      await page.route(
        "**/compare",
        async (route) => {
          const response = await route.fetch();
          const json = await response.json();
          const apex = catalog.corners[turn - 1].apex_m;
          delete json.points.find((row) => row.distance_m === apex).a.x_m;
          json.points.find((row) => row.distance_m === apex - 10).break_before =
            true;
          await route.fulfill({ response, json });
        },
        { times: 1 },
      );
      await panel
        .locator("summary")
        .filter({ hasText: "Compare laps" })
        .click();
      await target.waitFor();
      assert.match(
        await target.getAttribute("aria-description"),
        /reference lap B/,
      );
      await target.click();
      const selected = await map
        .locator(".corner-map-selected")
        .getAttribute("d");
      assert.ok((selected.match(/M/g) ?? []).length >= 3);
      assert.deepEqual(pageErrors, []);
      console.log(name, width, "passed");
    }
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
