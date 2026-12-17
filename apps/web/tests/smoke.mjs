import { chromium } from "playwright-core";
import { spawn } from "node:child_process";
import { once } from "node:events";
import { createInterface } from "node:readline";
import { mkdtemp, copyFile } from "node:fs/promises";
import assert from "node:assert/strict";
const dir = await mkdtemp("../../local/ui-");
const browser = await chromium.launch({ channel: "chrome" });
try {
  for (const replay of [true, false]) {
    const db = dir + "/" + replay + ".sqlite";
    if (replay) await copyFile("../../local/telemetry.sqlite", db);
    const child = spawn(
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
      ],
      {
        env: { ...process.env, PYTHONPATH: "../server/src" },
        stdio: ["ignore", "pipe", "inherit"],
      },
    );
    try {
      const lines = createInterface({ input: child.stdout });
      const [line] = await Promise.race([
        once(lines, "line"),
        once(child, "exit"),
      ]);
      const page = await browser.newPage({
        viewport: { width: 1380, height: 875 },
        hasTouch: true,
      });
      page.setDefaultTimeout(5000);
      page.on("pageerror", (err) => console.error(err.message));
      await page.addInitScript(() => {
        window.WebSocket = class extends WebSocket {
          constructor(...args) {
            super(...args);
            window.testSocket = this;
          }
        };
      });
      await page.goto(JSON.parse(line).url);
      await page.waitForTimeout(900);
      console.log((await page.locator("body").innerText()).slice(0, 320));
      if (replay) {
        await page.locator(".circuit").waitFor();
        await page.screenshot({
          path: "../../local/dashboard.png",
          fullPage: true,
        });
        await page.getByLabel("Play", { exact: true }).click();
        await page.waitForTimeout(350);
        await page.getByLabel("Pause", { exact: true }).click();
        await page.locator("select").nth(1).selectOption("7");
        await page.getByText("1:23.564", { exact: true }).first().waitFor();
        await page.locator("select").first().selectOption("1");
        await page.getByText("1:24.618", { exact: true }).first().waitFor();
        await page.evaluate(() => window.testSocket.close());
        await page
          .getByText("Disconnected", { exact: false })
          .first()
          .waitFor();
        await page.getByText("UDP standby", { exact: false }).first().waitFor();
        await page.setViewportSize({ width: 390, height: 844 });
        await page.screenshot({
          path: "../../local/mobile.png",
          fullPage: true,
        });
        assert.ok(
          await page.evaluate(
            () => document.documentElement.scrollWidth <= 390,
          ),
        );
      } else await page.locator(".apex-empty").waitFor();
      await page.close();
    } finally {
      if (child.exitCode === null) {
        child.kill();
        await once(child, "exit");
      }
    }
  }
} finally {
  await browser.close();
}
