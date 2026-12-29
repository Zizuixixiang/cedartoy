"use strict";
// Offline admin.html navigation, request isolation and phone layout.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const {chromium} = require("playwright");
const activityFixture = require("./admin_activity_fixture");
const html = fs.readFileSync(path.join(__dirname, "../admin.html"), "utf8");

(async () => {
  const browser = await chromium.launch({executablePath: process.env.CHROMIUM_PATH, args: ["--no-sandbox"]});
  try {
    const page = await browser.newPage({hasTouch: true, reducedMotion: "reduce"});
    const calls = [], errors = [];
    let fail = false, pending;
    page.on("pageerror", error => errors.push(error.message));
    await page.addInitScript(() => {
      localStorage.setItem("cedartoy_token", "fixture");
      window.intervals = new Map();
      let id = 0;
      window.setInterval = (fn, ms) => { intervals.set(++id, ms); return id; };
      window.clearInterval = key => intervals.delete(key);
    });
    await page.route("**/*", async route => {
      const url = new URL(route.request().url());
      if (url.pathname === "/admin") return route.fulfill({contentType: "text/html", body: html});
      if (url.pathname !== "/api/admin/activity") return route.fulfill({json: {}});
      calls.push(url.searchParams.toString());
      if (url.searchParams.get("view") !== "annual") return route.fulfill({json: activityFixture(url)});
      if (pending) await pending;
      if (fail) return route.fulfill({status: 503, json: {error: "年度最爱汇总暂不可用"}});
      const year = Number(url.searchParams.get("year") || 2027);
      const games = year === 2027 ? [] : [
        {game: "eco", name: "瓶中生态", total: 10998, human: 6000, ai: 4998, same_pairs: 2000},
        {game: "long", name: "长名称示例 <img src=x> 关于你，我还想知道100件事", total: 1234, human: 1233, ai: 1, same_pairs: 0},
      ];
      const totals = games.length ? {total: 12232, human: 7233, ai: 4999, same_pairs: 2000}
        : {total: 0, human: 0, ai: 0, same_pairs: 0};
      return route.fulfill({json: {years: [2027, 2026], year, games, totals}});
    });
    const loaded = () => page.waitForFunction(() => !document.querySelector("#dashboardRefreshBtn").disabled,
                                               null, {polling: 20, timeout: 5000});
    const activate = selector => page.locator(selector).evaluate(el => { el.focus(); el.click(); });
    const select = (selector, value) => page.locator(selector).evaluate((el, value) => {
      el.value = value;
      el.dispatchEvent(new Event("change", {bubbles: true}));
    }, value);
    await page.goto("https://example.invalid/admin#dashboard-annual");
    await loaded();
    assert.deepEqual(calls, ["view=annual"]);
    assert.equal(await page.inputValue("#annualYear"), "2027");
    assert.match(await page.innerText("#opsSummaryContent"), /暂无投票/);
    assert.equal(await page.evaluate(() => intervals.size), 0);
    for (const id of ["dashboardRange", "liveRange", "opsDates", "opsGrain", "opsExport", "dashboardLastRefresh"]) {
      assert.ok(await page.locator("#" + id).isHidden(), id);
    }
    await select("#annualYear", "2026");
    await loaded();
    assert.equal(calls.at(-1), "view=annual&year=2026");
    const table = page.locator("#opsSummaryContent [role=table]");
    assert.deepEqual(await table.locator("[role=row]").last().locator("span").allTextContents(),
                     ["合计", "12,232", "7,233", "4,999", "2,000"]);
    assert.equal(await table.locator("img").count(), 0);
    for (const width of [320, 360, 375, 390, 430, 1280]) {
      await page.setViewportSize({width, height: 844});
      const info = await page.evaluate(() => {
        const buttons = [...document.querySelectorAll("[data-section]")];
        const rows = [...document.querySelectorAll("#opsSummaryContent [role=row]")];
        return {
          width: document.documentElement.scrollWidth,
          tops: buttons.map(b => b.offsetTop),
          fits: [...buttons, ...document.querySelectorAll("#annualYear,#dashboardRefreshBtn")]
            .every(el => el.offsetHeight >= 34 && el.scrollWidth <= el.clientWidth),
          columns: rows.map(row => [...row.children].map(cell => cell.offsetLeft)),
          singleLine: rows.every(row => [...row.children].slice(1).every(cell => cell.offsetHeight < 26)),
        };
      });
      assert.equal(info.width, width);
      assert.equal(new Set(info.tops).size, 1);
      assert.ok(info.fits && info.singleLine, width + "px");
      for (const cols of info.columns) assert.deepEqual(cols, info.columns[0]);
      if (process.env.SCREENSHOT_DIR) {
        fs.mkdirSync(process.env.SCREENSHOT_DIR, {recursive: true});
        await page.screenshot({path: path.join(process.env.SCREENSHOT_DIR, "annual-" + width + ".png")});
      }
    }
    fail = true;
    await activate("#dashboardRefreshBtn");
    await loaded();
    assert.equal(calls.at(-1), "view=annual&year=2026");
    assert.equal(await table.count(), 0);
    assert.match(await page.innerText("#dashboardStatus"), /暂不可用/);
    fail = false;
    await activate("#dashboardRefreshBtn");
    await loaded();
    assert.equal(await table.count(), 1);
    let finish;
    pending = new Promise(resolve => { finish = resolve; });
    await activate("#dashboardRefreshBtn");
    await page.waitForFunction(() => document.querySelector("#dashboardRefreshBtn").disabled, null, {polling: 20});
    await activate("[data-section=games]");
    finish();
    await loaded();
    assert.equal(await page.evaluate(() => intervals.size), 1);
    assert.ok(await page.locator("#gameOverview").isVisible());
    await select("#dashboardRange", "custom");
    await loaded();
    await activate("[data-section=annual]");
    await loaded();
    assert.ok(page.url().endsWith("#dashboard-annual"));
    assert.equal(calls.at(-1), "view=annual&year=2026");
    assert.equal(await page.evaluate(() => intervals.size), 0);
    await activate("[data-section=live]");
    await loaded();
    assert.ok(page.url().endsWith("#dashboard-live"));
    assert.equal(calls.at(-1), "range=1h&view=panel");
    assert.deepEqual(errors, []);
    console.log("Annual favorites: navigation, manual refresh, errors, yearly totals and phone layout passed");
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
