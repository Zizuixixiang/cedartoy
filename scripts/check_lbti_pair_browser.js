#!/usr/bin/env node
// Usage: node scripts/check_lbti_pair_browser.js fixture.html screenshot-directory
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const {pathToFileURL} = require("node:url");
const {chromium} = require("playwright");

async function main() {
  const [fixture, output] = process.argv.slice(2);
  assert.ok(fixture && output, "Pass the generated fixture.html and a screenshot directory");
  const browser = await chromium.launch(process.env.CHROMIUM_PATH ? {executablePath: process.env.CHROMIUM_PATH} : {});
  try {
    fs.mkdirSync(output, {recursive: true});
    const page = await browser.newPage({reducedMotion: "reduce"});
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    const url = pathToFileURL(path.resolve(fixture));
    for (const width of [360, 390, 430, 1280]) {
      await page.setViewportSize({width, height: 900});
      for (const key of ["moon-dazi", "dazi-moon", "same-type", "middle", "risk", "range", "history", "prototype"]) {
        url.searchParams.set("case", key);
        await page.goto(url.href);
        await page.locator(".lbti-pair-analysis").waitFor();
        const problems = await page.evaluate(() => {
          const {web} = record;
          const {dimensions, fit, friction, advice} = web.result_data.analysis;
          const problems = [];
          const check = (ok, message) => { if (!ok) problems.push(message); };
          const grid = document.querySelector(".lbti-dimensions");
          const chart = grid.parentElement;
          const analysis = chart.nextElementSibling;
          const rect = node => node.getBoundingClientRect();
          check(chart.previousElementSibling.matches(".result-hero") && analysis.matches(".lbti-pair-analysis"), "report order");
          check(chart.querySelector("h3").textContent.includes("2～8"), "scale title");
          check(!chart.querySelector("button, details, hr"), "unexpected chart control");
          check(document.documentElement.scrollWidth <= innerWidth, "page overflow");
          check(grid.children.length === 10 && getComputedStyle(grid).gridTemplateColumns.split(" ").length === 2, "two-column cards");
          const source = document.getElementById("source");
          check(source.checkVisibility() && source.textContent.includes("YOU-k") && source.querySelector("a"), "source footer");
          [fit, friction, advice].forEach(text => check(analysis.textContent.includes(text), "analysis text"));
          dimensions.forEach(({name, a, b}, i) => {
            const card = grid.children[i];
            const heading = card.querySelector("h4");
            const gap = heading.querySelector("small");
            check(heading.firstChild.textContent === name, name);
            check((gap?.textContent ?? "") === (Number.isInteger(a) && Number.isInteger(b) ? "差 " + Math.abs(a-b) : ""), name + " gap");
            const tracks = [];
            const rows = card.querySelectorAll(".metric-bar-row");
            check(rows.length === 2, name + " row count");
            [a, b].forEach((value, index) => {
              const row = rows[index];
              const who = index ? "对方" : "我";
              check(row.querySelector(".metric-bar-name").textContent === who, name + who);
              check(row.querySelector(".metric-bar-value").textContent === String(value ?? "缺失"), name + " value");
              const track = row.querySelector('[role="progressbar"]');
              if (!Number.isInteger(value)) {
                check(!track, name + " fabricated bar");
                return;
              }
              const fill = track.firstElementChild;
              const trackWidth = rect(track).width;
              tracks.push(rect(track));
              check(trackWidth > 0 && Math.abs(rect(fill).width - trackWidth * (value - 2) / 6) < 0.6, name + " pixel length");
              check(track.getAttribute("aria-valuemin") === "2" && track.getAttribute("aria-valuemax") === "8" &&
                Number(track.getAttribute("aria-valuenow")) === value, name + " accessible scale");
              const expectedColor = index ? "rgb(194, 139, 147)" : "rgb(155, 141, 181)";
              check(getComputedStyle(fill).backgroundColor === expectedColor, name + " color");
            });
            if (tracks.length === 2) {
              check(Math.abs(tracks[0].x - tracks[1].x) < 0.1 && Math.abs(tracks[0].width - tracks[1].width) < 0.1, name + " unequal axes");
            }
            const ranges = [heading.firstChild, ...card.querySelectorAll("small, .metric-bar-name, .metric-bar-value")];
            for (const node of ranges) {
              const range = document.createRange();
              range.selectNodeContents(node);
              const boxes = range.getClientRects();
              check(boxes.length === 1 && boxes[0].left >= rect(card).left && boxes[0].right <= rect(card).right, name + " wrapped/clipped text");
            }
            if (gap) {
              const label = document.createRange();
              label.selectNodeContents(heading.firstChild);
              check(label.getBoundingClientRect().right <= rect(gap).left, name + " heading overlap");
            }
          });
          return problems;
        });
        assert.deepEqual(problems, [], width + "px " + key + " " + problems.join(", "));
        if (key === "moon-dazi") await page.screenshot({path: path.join(output, "lbti-" + width + ".png"), fullPage: true});
      }
      console.log(width + "px OK");
    }
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
}
main().catch(error => { console.error(error); process.exitCode = 1; });
