"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const {JSDOM} = require("jsdom");

const html = fs.readFileSync(path.join(__dirname, "../admin.html"), "utf8");
const requests = [];
const timers = [];
const dom = new JSDOM(html, {
  url: "https://toy.cedarstar.org/admin#dashboard",
  runScripts: "dangerously",
  pretendToBeVisual: true,
  beforeParse(window) {
    window.localStorage.setItem("cedartoy_token", "fixture-admin-token");
    window.setInterval = (callback, delay) => { timers.push(delay); return 1; };
    window.clearInterval = () => {};
    window.fetch = async (url) => {
      requests.push(url);
      return {ok: true, status: 200, json: async () => ({
        generated_at: "2026-09-27T00:00:00Z",
        range: {label: new URL(url, window.location.href).searchParams.get("range")},
        overview: {ok: true, games: [
          {game: "eco", name: "瓶中生态<script>bad()</script>", active_users: 3, human_users: 1, ai_users: 2, operations: 6, save_count: 12},
          {game: "duel", name: "双弈", active_users: 0, human_users: 0, ai_users: 0, operations: 0, save_count: null},
        ]},
        duel: {ok: true, lifetime: {total: 127, finished: 100, archived: 21, playing: 6}, range: {invite_rooms: 7, started_invite_rooms: 3}}, turtle: {ok: true},
      })};
    };
  },
});

(async () => {
  const {window} = dom;
  const document = window.document;
  const settle = () => new Promise(resolve => window.setTimeout(resolve, 0));
  await settle();
  function assertInviteMetric(value, started) {
    const grid = document.querySelector("#duelContent > .metric-grid");
    const card = Array.from(grid.children).find(card => card.querySelector(".metric-label").textContent === "邀请联机房");
    assert.ok(card, "invitation metric must reuse the selected-range metric grid");
    assert.equal(card.querySelector(".metric-value").textContent, String(value));
    assert.equal(card.querySelector(".metric-detail").textContent, `已开局 ${started}`);
    assert.equal(card.previousElementSibling.querySelector(".metric-label").textContent, "完成房");
  }
  const lifetime = document.querySelector("#duelLifetimeContent");
  function assertLifetime(values) {
    assert.deepEqual(Array.from(lifetime.querySelectorAll(".metric-value"), el => el.textContent), values);
  }
  assertLifetime(["127", "100", "21", "6"]);
  assert.deepEqual(Array.from(lifetime.querySelectorAll(".metric-label"), el => el.textContent),
    ["累计记录（含归档）", "已结束", "已归档", "进行中"]);
  assert.match(lifetime.textContent, /未开局的超时房/);
  assertInviteMetric(7, 3);
  window.renderDuel({ok: true, range: {invite_rooms: 0, started_invite_rooms: 0}}, "1h");
  assertInviteMetric(0, 0);
  assertLifetime([]);
  assert.match(lifetime.textContent, /累计统计暂时不可用/);
  window.renderDuel({ok: false, lifetime: {total: 0, finished: 0, archived: 0, playing: 0}}, "1h");
  assertLifetime(["0", "0", "0", "0"]);
  for (const [id, setStatus] of [["statusText", window.setStatus], ["dashboardStatus", window.setDashboardStatus]]) {
    const status = document.getElementById(id);
    setStatus("");
    assert.equal(window.getComputedStyle(status).display, "none");
    for (const [message, error] of [["加载中...", false], ["操作完成", false], ["读取失败", true]]) {
      setStatus(message, error);
      assert.equal(status.textContent, message);
      assert.notEqual(window.getComputedStyle(status).display, "none");
      assert.equal(status.classList.contains("error"), error);
    }
    setStatus("");
    assert.equal(window.getComputedStyle(status).display, "none");
  }
  const content = document.getElementById("gameOverviewContent");
  assert.equal(content.querySelectorAll('[role="row"]').length, 2);
  assert.equal(content.querySelectorAll("script").length, 0);
  assert.match(content.textContent, /瓶中生态<script>bad\(\)<\/script>/);
  assert.doesNotMatch(content.textContent, /双弈|成功操作|存档|—/);
  assert.deepEqual(Array.from(content.querySelectorAll('[role="columnheader"]')).map(cell => cell.textContent), ["游戏", "活跃账号", "人类", "小机"]);
  assert.deepEqual(Array.from(content.querySelectorAll('[role="row"]')[1].children).slice(1).map(cell => cell.textContent), ["3", "1", "2"]);
  for (const row of content.querySelectorAll('[role="row"]')) assert.equal(row.children.length, 4);
  // JSDOM does not lay out pixels: guard the CSS contract here; browser smoke
  // checks the actual 320/375/390/430px viewports separately.
  const rowStyle = window.getComputedStyle(content.querySelector(".game-overview-row"));
  assert.equal(rowStyle.gridTemplateColumns, "minmax(0, 1fr) 4.75em repeat(2, 4.25em)");
  assert.equal(parseFloat(rowStyle.minWidth), 0);
  assert.equal(window.getComputedStyle(content.querySelector('[role="cell"]')).overflowWrap, "anywhere");
  assert.notEqual(window.getComputedStyle(content.querySelector(".game-overview")).overflowX, "auto");
  const select = document.getElementById("dashboardRange");
  assert.deepEqual(Array.from(select.options).map(option => option.value), ["10m", "1h", "6h", "12h", "24h"]);
  for (const range of ["10m", "6h", "12h", "24h"]) {
    select.value = range;
    select.dispatchEvent(new window.Event("change"));
    await settle();
    assert.ok(requests.includes(`/api/admin/activity?range=${range}&view=panel`));
    assertInviteMetric(7, 3);
    assertLifetime(["127", "100", "21", "6"]);
    for (const id of ["gameOverviewRangeLabel", "duelActivityRangeLabel", "turtleActivityRangeLabel"]) {
      assert.ok(document.getElementById(id).textContent.startsWith(range));
    }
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
  const games = distribution.map(item => ({game: item.game_type, name: item.game_type, active_users: item.rooms}));
  const gamesSnapshot = JSON.stringify(games);
  window.renderGameOverview({ok: true, games}, "1h");
  assert.deepEqual(Array.from(content.querySelectorAll('[role="row"]')).slice(1).map(row => row.firstElementChild.textContent), labels);
  assert.equal(JSON.stringify(distribution), snapshot, "display labels must not replace internal game IDs");
  assert.equal(JSON.stringify(games), gamesSnapshot, "overview input must remain unchanged");
  const translatedGames = [
    ["uno", "UNO", "优诺牌"],
    ["jungle", "雨林求生", "雨林求生"],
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
  const translatedInput = translatedGames.map(([game, name]) => Object.freeze({game, name, active_users: 3, human_users: 1, ai_users: 2}));
  const translatedSnapshot = JSON.stringify(translatedInput);
  window.renderGameOverview({ok: true, games: Object.freeze(translatedInput)}, "1h");
  const translatedRows = Array.from(content.querySelectorAll('[role="row"]')).slice(1);
  assert.deepEqual(translatedRows.map(row => row.firstElementChild.textContent), translatedGames.map(item => item[2]));
  for (const row of translatedRows) {
    assert.deepEqual(Array.from(row.children).slice(1).map(cell => cell.textContent), ["3", "1", "2"]);
  }
  assert.equal(JSON.stringify(translatedInput), translatedSnapshot);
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
  const previousDuel = document.getElementById("duelContent").innerHTML;
  const previousTurtle = document.getElementById("turtleContent").innerHTML;
  for (const games of [[], [{name: "零活跃", active_users: 0}]]) {
    window.renderGameOverview({ok: true, games}, "10m");
    assert.equal(content.textContent, "当前范围暂无活跃游戏");
    assert.equal(content.querySelectorAll('[role="row"]').length, 0);
  }
  window.renderGameOverview({ok: false, games: [], error: "fixture failure"}, "24h");
  assert.match(content.textContent, /fixture failure/);
  assert.equal(document.getElementById("duelContent").innerHTML, previousDuel);
  assert.equal(document.getElementById("turtleContent").innerHTML, previousTurtle);
  assert.ok(document.getElementById("gameOverview").compareDocumentPosition(document.getElementById("duelDashboard")) & window.Node.DOCUMENT_POSITION_FOLLOWING);
  dom.window.close();
  console.log("Admin activity UI: active-only four columns, empty state, responsive CSS, shared ranges, 30s refresh, escaping and isolated error passed");
})().catch(error => { dom.window.close(); console.error(error); process.exitCode = 1; });
