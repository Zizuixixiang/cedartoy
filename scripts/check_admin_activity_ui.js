"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const {JSDOM} = require("jsdom");

const html = fs.readFileSync(path.join(__dirname, "../admin.html"), "utf8");
const activityFixture = require("./admin_activity_fixture.js");
const requests = [], timers = [];
const dom = new JSDOM(html, {
  url: "https://toy.cedarstar.org/admin#dashboard", runScripts: "dangerously", pretendToBeVisual: true,
  beforeParse(window) {
    window.localStorage.setItem("cedartoy_token", "fixture-admin-token");
    window.setInterval = (callback, delay) => { timers.push(delay); return 1; };
    window.clearInterval = () => {};
    window.fetch = async url => {
      if (!url.startsWith("/api/admin/activity?")) return {ok:true,json:async () => ({})};
      requests.push(url);
      return {ok: true, json: async () => activityFixture(url)};
    };
  },
});

(async () => {
  const {window} = dom;
  const document = window.document;
  const settle = () => new Promise(resolve => window.setTimeout(resolve, 5));
  await settle();
  const select = document.getElementById("dashboardRange");
  assert.deepEqual(Array.from(select.options, o => o.value), ["10m","1h","6h","12h","24h","7d","30d","month","all","custom"]);
  assert.ok(requests.every(url => url.includes("section=overview")));
  assert.equal(document.querySelectorAll(".ops-headlines strong").length, 3);
  assert.match(document.querySelector("#opsSummaryContent").textContent, /239,722/);
  document.querySelector('[data-section="games"]').click();
  await settle();
  assert.equal(document.querySelectorAll("#opsGamesFeatured > details").length, 3);
  assert.equal(requests.some(url => url.includes("view=room_metrics")), false);
  document.querySelector('details[data-game="duel"]').open = true;
  await settle();
  assert.deepEqual(Array.from(document.querySelectorAll("#duelLifetimeContent .metric-value"), e => e.textContent), ["127","100","21","6"]);
  assert.ok(!requests.some(url => url.includes("view=room_metrics")));
  select.value = "1h";
  select.dispatchEvent(new window.Event("change"));
  await settle();
  assert.ok(!requests.some(url => url.includes("view=room_metrics")));
  document.getElementById("opsRoomDetails").open = true;
  await settle();
  assert.ok(requests.some(url => url.includes("view=room_metrics&game=duel&range=1h")));
  assert.ok(!requests.some(url => url.includes("view=room_metrics&game=turtle_soup")));
  assert.match(document.querySelector("#duelContent").textContent, /已开局 3/);
  window.renderDuelLifetime(null);
  assert.equal(document.querySelectorAll("#duelLifetimeContent .metric-value").length, 0);
  window.renderDuelLifetime({total:0, playing:0, finished:0, archived:0});
  assert.deepEqual(Array.from(document.querySelectorAll("#duelLifetimeContent .metric-value"), e => e.textContent), ["0","0","0","0"]);
  for (const [id, setStatus] of [["statusText", window.setStatus], ["dashboardStatus", window.setDashboardStatus]]) {
    const status = document.getElementById(id);
    setStatus("");
    assert.equal(window.getComputedStyle(status).display, "none");
    for (const [message, error] of [["加载中...", false], ["读取失败", true]]) {
      setStatus(message, error);
      assert.notEqual(window.getComputedStyle(status).display, "none");
      assert.equal(status.classList.contains("error"), error);
    }
    setStatus("");
  }
  const distribution = [
    {game_type: "gem_merchant", rooms: 7},
    {game_type: "monopoly_plus", rooms: 3},
    {game_type: "gomoku", rooms: 2},
    {game_type: "four_color_qunhu", rooms: 2},
    {game_type: "four_color_tenhu", rooms: 1},
    {game_type: "four_color_jiuzhi", rooms: 1},
    {game_type: "future_game", rooms: 1},
  ];
  const snapshot = JSON.stringify(distribution);
  const labels = ["宝石商人", "大富翁·改", "五子棋", "四色牌·群胡", "四色牌·十胡", "四色牌·九支十仔", "未知游戏"];
  window.renderDuel({ok: true, range: {game_distribution: distribution}}, "1h");
  const bars = Array.from(document.querySelectorAll("#duelContent .bar-row"));
  assert.deepEqual(bars.map(bar => bar.querySelector(".bar-label").textContent), labels);
  assert.deepEqual(bars.map(bar => bar.title), labels.map((label, i) => `${label}: ${distribution[i].rooms}`));
  assert.equal(JSON.stringify(distribution), snapshot);
  const translatedGames = [
    ["uno", "UNO", "优诺牌"],
    ["jungle", "雨林求生", "雨林求生"],
    ["wake", "Wake", "唤醒叙事"],
    ["memoria", "Memoria 车站", "记忆车站"],
    ["deeptalk", "DeepTalk（旧记录未细分）", "深聊问答（旧记录未细分）"],
    ["ai_life", "AI人生桌游", "小机人生桌游"],
    ["fishing", "AI钓鱼", "小机钓鱼"],
    ["workkk", "AI打工人", "小机打工人"],
    ["mbti", "MBTI 人格", "十六型人格"],
    ["sins_virtues", "七宗罪 VS 七美德", "七宗罪与七美德"],
    ["bdsmtest", "BDSM倾向测试", "支配与臣服倾向测试"],
    ["aidep", "学习时，你有多依赖 AI？", "学习时，你有多依赖人工智能？"],
    ["ipip_adhd", "ADHD 相关特征", "注意缺陷多动相关特征"],
    ["dt_know100", "关于你，我还想知道100件事", "关于你，我还想知道100件事"],
    ["future_game", "Future Game", "未知游戏"],
    ["constructor", "", "未知游戏"],
  ];
  for (const [id, name, label] of translatedGames) assert.equal(window.gameLabel(id, name), label);
  // Check the installed Duel catalog so newly added games cannot silently show IDs.
  const duelDir = path.join(__dirname, "../vendor/duel/app/games");
  const modules = Array.from(fs.readFileSync(path.join(duelDir, "__init__.py"), "utf8").matchAll(/^from \.(\w+) import /gm), match => match[1]);
  const allDuelGames = modules.map(module => {
    const source = fs.readFileSync(path.join(duelDir, `${module}.py`), "utf8");
    const id = source.match(/^    game_type = ["']([^"']+)["']/m)?.[1];
    assert.ok(id, `missing game_type in ${module}`);
    const label = window.duelGameLabel(id);
    if (id === "jungle") assert.equal(label, "斗兽棋");
    assert.match(label, /[\u4e00-\u9fff]/);
    assert.doesNotMatch(label, /[a-zA-Z]|未知游戏/, `${id} needs a Chinese label`);
    return {game_type: id, rooms: 2};
  });
  window.renderDuel({ok: true, range: {game_distribution: allDuelGames}}, "1h");
  for (const bar of document.querySelectorAll("#duelContent .bar-row")) {
    assert.equal(bar.title, `${bar.querySelector(".bar-label").textContent}: 2`);
  }
  assert.ok(timers.includes(30000));
  window.renderReport(document.querySelector("#opsSummaryContent"), {rows:[{label:"<script>label</script>",value:"<img src=x>",detail:"<&>"}]}, "tech");
  assert.equal(document.querySelector("#opsSummaryContent script, #opsSummaryContent img"), null);
  assert.match(document.querySelector("#opsSummaryContent").textContent, /<script>label/);
  dom.window.close();
  console.log("Admin activity UI: section loading, game expansion, ranges, labels, escaping and 30s refresh passed");
})().catch(error => { dom.window.close(); console.error(error); process.exitCode = 1; });
