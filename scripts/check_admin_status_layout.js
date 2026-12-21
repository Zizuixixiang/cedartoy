"use strict";
// Requires Playwright + Chromium. No server or real account is used.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const {chromium} = require("playwright");
const activityFixture = require("./admin_activity_fixture.js");
const html = fs.readFileSync(path.join(__dirname, "../admin.html"), "utf8");

(async () => {
  const browser = await chromium.launch({headless: true, args: ["--no-sandbox"]});
  try {
    const page = await browser.newPage();
    await page.clock.setFixedTime(new Date("2026-12-21T15:30:00Z"));
    const errors = [], requests = [];
    let failRoom = false;
    page.on("pageerror", error => errors.push(error.message));
    await page.addInitScript(() => localStorage.setItem("cedartoy_token", "fixture-only"));
    await page.route("**/*", route => {
      const url = new URL(route.request().url());
      if (url.pathname === "/admin") return route.fulfill({contentType: "text/html", body: html});
      if (url.pathname === "/api/admin/users") return route.fulfill({json: {
        users: [{id: 1, username: "布局测试", is_ai: false}], total: 1, page: 1, page_size: 50,
      }});
      if (url.pathname === "/api/admin/activity") {
        requests.push(url.searchParams.toString());
        if (url.searchParams.get("format") === "csv") return route.fulfill({contentType:"text/csv", body:"指标,数值"});
        if (failRoom && url.searchParams.get("view") === "room_metrics") return route.fulfill({status:503,json:{error:"测试读取失败"}});
        return route.fulfill({json: activityFixture(url)});
      }
      return route.abort();
    });
    await page.goto("https://toy.cedarstar.org/admin");
    await page.waitForFunction(() => document.getElementById("countText").textContent.includes("1"));
    for (const width of [320, 360, 375, 390, 430, 1280]) {
      await page.setViewportSize({width, height: 844});
      for (const tab of ["users", "dashboard"]) {
        await page.locator(`#${tab}Tab`).click();
        const statusId = tab === "users" ? "statusText" : "dashboardStatus";
        await page.waitForFunction(id => document.getElementById(id).textContent === "", statusId);
        const measure = () => page.evaluate(({tab, statusId}) => {
          const panel = document.getElementById(`${tab}Panel`);
          const toolbar = panel.children[0].getBoundingClientRect();
          const status = document.getElementById(statusId);
          const rect = status.getBoundingClientRect();
          const card = panel.children[2].getBoundingClientRect();
          return {
            statusHeight: rect.height, statusWidth: rect.width,
            statusDisplay: getComputedStyle(status).display,
            gap: card.top - toolbar.bottom, gridGap: parseFloat(getComputedStyle(panel).rowGap),
            pageWidth: document.documentElement.scrollWidth, viewport: innerWidth,
          };
        }, {tab, statusId});
        const empty = await measure();
        assert.equal(empty.statusHeight, 0, `${width}px ${tab}: ${JSON.stringify(empty)}`);
        assert.equal(empty.statusDisplay, "none");
        assert.equal(empty.gap, empty.gridGap, "empty status must not leave a grid row or margins");
        assert.equal(empty.pageWidth, width, "page must not overflow horizontally");
        if (tab === "dashboard") {
          assert.equal(await page.locator(".ops-headlines strong").count(), 3);
          assert.ok(await page.locator("#opsSummary").isVisible());
          assert.equal(await page.locator(".ops-bars span").count(), 7);
          assert.ok(requests.every(q => q.includes("section=overview")));
          await page.selectOption("#dashboardRange", "all");
          await page.waitForFunction(() => document.querySelector(".ops-headlines > :last-child strong")?.textContent === "1,657,879");
          const measureHeadlines = (values, probe) => values.map(value => {
            const text = value.textContent;
            if (probe) value.textContent = probe;
            const range = document.createRange();
            range.selectNodeContents(value);
            const cell = value.parentElement.getBoundingClientRect();
            const box = value.getBoundingClientRect();
            const glyphs = range.getBoundingClientRect();
            const metric = {
              text: value.textContent, lines: range.getClientRects().length,
              fits: glyphs.left >= Math.max(0, cell.left, box.left)
                && glyphs.right <= Math.min(innerWidth, cell.right, box.right),
            };
            if (probe) value.textContent = text;
            return metric;
          });
          const headlines = page.locator(".ops-headlines strong");
          const metrics = await headlines.evaluateAll(measureHeadlines);
          assert.deepEqual(metrics.map(m => m.text), ["12,345,678", "1,234,567", "1,657,879"]);
          const eightDigits = await headlines.evaluateAll(measureHeadlines, "88,888,888");
          for (const metric of [...metrics, ...eightDigits]) {
            assert.equal(metric.lines, 1, `${width}px: ${metric.text} wrapped`);
            assert.ok(metric.fits, `${width}px: ${metric.text} exceeds its column`);
          }
          assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width);
        }
        if (process.env.SCREENSHOT_DIR) {
          fs.mkdirSync(process.env.SCREENSHOT_DIR, {recursive: true});
          await page.screenshot({path: path.join(process.env.SCREENSHOT_DIR, `admin-${tab}-${width}.png`), fullPage: true});
        }
        for (const [message, error] of [["加载中...", false], ["操作完成", false], ["读取失败，请重试", true]]) {
          await page.evaluate(({tab, message, error}) => {
            (tab === "users" ? setStatus : setDashboardStatus)(message, error);
          }, {tab, message, error});
          const filled = await measure();
          assert.ok(filled.statusHeight > 0);
          assert.ok(filled.gap > empty.gap);
          assert.equal(await page.locator(`#${statusId}`).innerText(), message);
          assert.equal(await page.locator(`#${statusId}`).evaluate(el => el.classList.contains("error")), error);
        }
        await page.evaluate(tab => (tab === "users" ? setStatus : setDashboardStatus)(""), tab);
        assert.deepEqual(await measure(), empty, "clearing status must restore the compact layout");
        console.log(`${width}px ${tab}: empty status 0px; toolbar/card gap ${empty.gap}px; loading, notice and error visible`);
      }
    }
    const loaded = () => page.waitForFunction(() => !document.getElementById("dashboardRefreshBtn").disabled);
    await page.locator('[data-section="games"]').click();
    await loaded();
    assert.equal(await page.locator("#opsGamesFeatured > details").count(), 3);
    assert.ok(requests.every(q => !q.includes("view=room_metrics") && !q.includes("view=duel_lifetime")));
    await page.locator('details[data-game="duel"] > summary').click();
    await page.waitForSelector("#duelLifetimeContent .metric-value");
    assert.ok(requests.every(q => !q.includes("view=room_metrics")));
    await page.selectOption("#dashboardRange", "1h");
    await page.locator("#opsRoomDetails > summary").click();
    await page.waitForSelector("#duelContent .bar-row");
    assert.equal(await page.locator("#duelContent .bar-row").first().getAttribute("title"), "宝石商人: 7");
    assert.ok(requests.every(q => !q.includes("view=room_metrics&game=turtle_soup")));
    for (const width of [360,430,1280]) {
      await page.setViewportSize({width,height:844});
      assert.equal(await page.locator('.ops-matrix [role="row"]').count(), 5);
      const tops = await page.locator("#duelLifetimeContent .metric-card").evaluateAll(els => els.map(el => el.getBoundingClientRect().top));
      assert.equal(new Set(tops).size, width <= 760 ? 2 : 1);
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width);
      if (process.env.SCREENSHOT_DIR) await page.screenshot({path:path.join(process.env.SCREENSHOT_DIR, `ops-game-${width}.png`), fullPage:true});
    }
    failRoom = true;
    await page.selectOption("#dashboardRange", "6h");
    await page.waitForFunction(() => document.getElementById("dashboardStatus").textContent.includes("测试读取失败"));
    assert.equal(await page.locator("#duelLifetimeContent .metric-value").first().textContent(), "127");
    assert.match(await page.locator("#opsGameReport").innerText(), /有效游戏操作/);
    failRoom = false;
    await page.locator('[data-section="tech"]').click();
    await loaded();
    assert.ok(await page.getByText("CPU 峰值").isVisible());
    assert.ok(!await page.locator("#opsGameDetail").isVisible());
    await page.selectOption("#dashboardRange", "custom");
    await loaded();
    await page.locator("#opsStart").fill("2026-10-14");
    await page.locator("#opsEnd").fill("2026-10-31");
    await loaded();
    assert.ok(requests.at(-1).includes("section=tech&range=custom&start=2026-10-14&end=2026-10-31"));
    await page.setViewportSize({width:360,height:800});
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), 360);
    if (process.env.SCREENSHOT_DIR) await page.screenshot({path:path.join(process.env.SCREENSHOT_DIR, "ops-tech-custom.png"),fullPage:true});
    const download = page.waitForEvent("download");
    await page.locator("#opsExport").click();
    assert.equal((await download).suggestedFilename(), "cedartoy-tech-custom.csv");
    await page.locator("#opsEnd").fill("2026-10-01");
    await page.waitForFunction(() => document.getElementById("opsExport").disabled);
    assert.match(await page.locator("#dashboardStatus").textContent(), /有效/);
    await page.locator('[data-section="live"]').click();
    await loaded();
    assert.ok(await page.locator("#liveRange").isVisible());
    assert.ok(await page.locator("#opsExport").isHidden());
    assert.ok(await page.locator("#opsDates").isHidden());
    await page.selectOption("#liveRange", "6h");
    await loaded();
    await page.locator('[data-section="tech"]').click();
    await page.waitForFunction(() => document.getElementById("dashboardStatus").textContent.includes("有效"));
    assert.equal(await page.inputValue("#dashboardRange"), "custom");
    assert.equal(await page.inputValue("#opsEnd"), "2026-10-01");
    await page.selectOption("#dashboardRange", "month");
    await loaded();
    assert.equal(await page.locator("#dashboardStatus").textContent(), "");
    // A fresh deep link requests only the legacy panel, with both games visible.
    await page.goto("https://toy.cedarstar.org/admin?layout-test=setup");
    const firstLive = requests.length;
    await page.goto("https://toy.cedarstar.org/admin#dashboard-live");
    await page.waitForSelector("#livePanel .game-overview-row");
    assert.deepEqual(requests.slice(firstLive), ["range=1h&view=panel"]);
    assert.equal(await page.locator('#dashboardRefreshBtn').innerText(), "立即刷新");
    assert.deepEqual(await page.locator("#livePanel h2").allTextContents(), ["全站游戏活跃","双弈","海龟汤"]);
    const liveSections = ["#liveGameOverview","#opsDuelLifetime","#duelActivityMetrics","#duelContent","#chipsContent","#turtleActivityMetrics","#turtleContent"];
    for (const id of liveSections) assert.ok(await page.locator("#livePanel " + id).isVisible(), id);
    assert.equal(await page.locator("#duelLifetimeTitle").innerText(), "双弈 · 累计统计");
    assert.equal(await page.locator("#duelLifetimeContent .metric-value").first().textContent(), "143");
    assert.equal(await page.locator("#duelActivityMetrics .metric-value").first().textContent(), "9");
    assert.match(await page.locator("#duelContent").innerText(), /已开局 3/);
    assert.equal(await page.locator("#duelContent .bar-row").first().getAttribute("title"), "宝石商人: 7");
    assert.match(await page.locator("#chipsContent .aggregate-item").innerText(), /测试商品[\s\S]*13/);
    assert.equal(await page.locator("#turtleActivityMetrics .metric-value").first().textContent(), "4");
    assert.match(await page.locator("#turtleContent").innerText(), /提问次数\s*81/);
    for (const width of [320,360,375,390,430,1280]) {
      await page.setViewportSize({width,height:844});
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width);
      assert.ok(await page.locator("[data-section=live]").isVisible());
      const navRows = await page.locator(".ops-controls [data-section]").evaluateAll(buttons =>
        buttons.map(button => button.getBoundingClientRect().top));
      assert.equal(new Set(navRows).size, 1, `${width}px: all four dashboard views should be on one row`);
      const layout = await page.locator("#livePanel").evaluate((el, ids) => ({
        sections: ids.map(id => el.querySelector(id).getBoundingClientRect().top),
        columns: [...el.querySelectorAll(".game-overview-row")].map(row => [...row.children].map(cell => cell.getBoundingClientRect().left)),
      }), liveSections);
      assert.deepEqual(layout.sections, [...layout.sections].sort((a,b) => a-b));
      assert.ok(layout.columns.every(columns => columns.length === 4 && columns.every((x,i) => x === layout.columns[0][i])));
      if (process.env.SCREENSHOT_DIR && [360,430,1280].includes(width)) {
        await page.locator(".ops-controls").scrollIntoViewIfNeeded();
        await page.screenshot({path:path.join(process.env.SCREENSHOT_DIR, `live-${width}.png`)});
      }
    }
    assert.deepEqual(errors, []);
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
