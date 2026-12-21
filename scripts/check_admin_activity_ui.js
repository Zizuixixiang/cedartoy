"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const {JSDOM} = require("jsdom");

const html = fs.readFileSync(path.join(__dirname, "../admin.html"), "utf8");
const activityFixture = require("./admin_activity_fixture.js");
const requests = [], timers = new Map();
let nextTimer = 0;
let activityResponse = url => ({ok:true, json:async () => activityFixture(url)});
const dom = new JSDOM(html, {
  url: "https://toy.cedarstar.org/admin#dashboard", runScripts: "dangerously", pretendToBeVisual: true,
  beforeParse(window) {
    window.localStorage.setItem("cedartoy_token", "fixture-admin-token");
    window.setInterval = (callback, delay) => { timers.set(++nextTimer, {callback, delay}); return nextTimer; };
    window.clearInterval = id => timers.delete(id);
    window.fetch = async url => {
      if (!url.startsWith("/api/admin/activity?")) return {ok:true,json:async () => ({})};
      requests.push(url);
      return activityResponse(url);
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
  assert.ok([...timers.values()].some(timer => timer.delay === 30000));
  window.renderReport(document.querySelector("#opsSummaryContent"), {rows:[{label:"<script>label</script>",value:"<img src=x>",detail:"<&>"}]}, "tech");
  assert.equal(document.querySelector("#opsSummaryContent script, #opsSummaryContent img"), null);
  assert.match(document.querySelector("#opsSummaryContent").textContent, /<script>label/);
  const section = name => document.querySelector(`[data-section="${name}"]`).click();
  const changeRange = (input, value) => {
    input.value = value;
    input.dispatchEvent(new window.Event("change"));
  };
  const live = document.getElementById("liveRange");
  const liveUrl = range => "/api/admin/activity?range=" + range + "&view=panel";
  const tableRows = () => Array.from(document.querySelectorAll("#livePanel [role=row]"), row =>
    Array.from(row.children, cell => cell.textContent));
  const mark = requests.length;
  section("live");
  await settle();
  assert.deepEqual(requests.slice(mark), [liveUrl("1h")]);
  assert.deepEqual(Array.from(live.options, o => o.value), ["10m","1h","6h","12h","24h"]);
  assert.deepEqual(tableRows(), [["游戏","活跃账号","人类","小机"],["双弈","12","5","7"],["瓶中生态","3","1","2"]]);
  assert.equal(window.location.hash, "#dashboard-live");
  assert.ok(document.getElementById("dashboardLastRefresh").textContent.includes(window.formatApiDateTime("2026-12-21T15:30:00Z")));
  const translatedInput = Object.freeze(translatedGames.map(([game, name]) =>
    Object.freeze({game, name, active_users:3, human_users:1, ai_users:2})));
  window.renderGameOverview({ok:true, games:translatedInput}, "1小时");
  assert.deepEqual(tableRows().slice(1), translatedGames.map(([, , label]) => [label, "3", "1", "2"]));
  window.renderGameOverview({ok:true, games:[]}, "1小时");
  assert.match(document.getElementById("gameOverviewContent").textContent, /暂无活跃游戏/);
  for (const range of ["10m","6h","12h","24h"]) {
    changeRange(live, range);
    await settle();
    assert.equal(requests.at(-1), liveUrl(range));
    for (const id of ["gameOverviewRangeLabel", "duelActivityRangeLabel", "duelRangeLabel", "chipsRangeLabel", "turtleActivityRangeLabel", "turtleRangeLabel"]) {
      assert.ok(document.getElementById(id).textContent.startsWith(live.selectedOptions[0].textContent));
    }
  }
  const beforeRefresh = requests.length;
  document.getElementById("dashboardRefreshBtn").click();
  await settle();
  assert.equal(timers.size, 1);
  const tick = [...timers.values()][0];
  assert.equal(tick.delay, 30000);
  tick.callback();
  await settle();
  assert.deepEqual(requests.slice(beforeRefresh), [liveUrl("24h"), liveUrl("24h")]);

  // Ignore a late response even from a transport which does not honor abort.
  const original = activityResponse;
  activityResponse = () => ({ok:false, status:503, json:async () => ({error:"临时不可用"})});
  document.getElementById("dashboardRefreshBtn").click();
  await settle();
  assert.match(document.getElementById("dashboardStatus").textContent, /保留上次成功数据/);
  assert.equal(document.querySelector("#duelLifetimeContent .metric-value").textContent, "143");
  changeRange(live, "1h");
  await settle();
  assert.equal(tableRows().length, 0);
  assert.match(document.getElementById("turtleContent").textContent, /临时不可用/);
  let finishOld;
  activityResponse = url => url === liveUrl("10m") ? new Promise(resolve => { finishOld = resolve; }) : original(url);
  changeRange(live, "10m");
  changeRange(live, "12h");
  await settle();
  finishOld({ok:false, status:401, json:async () => ({error:"滞后错误"})});
  await settle();
  assert.equal(document.getElementById("dashboardStatus").textContent, "");
  assert.match(document.getElementById("turtleRangeLabel").textContent, /12小时/);

  activityResponse = url => {
    if (url !== liveUrl("6h")) return original(url);
    const data = activityFixture(url);
    data.duel = {ok:false, error:"双弈读取失败"};
    return {ok:true, json:async () => data};
  };
  changeRange(live, "6h");
  await settle();
  assert.match(document.getElementById("duelLifetimeContent").textContent, /暂时不可用/);
  assert.match(document.getElementById("duelContent").textContent, /双弈读取失败/);
  assert.equal(tableRows().length, 3);
  assert.match(document.getElementById("turtleContent").textContent, /81/);
  activityResponse = url => url === liveUrl("10m") ? new Promise(resolve => { finishOld = resolve; }) : original(url);
  changeRange(live, "10m");
  section("games");
  await settle();
  finishOld(original(liveUrl("10m")));
  await settle();
  assert.equal(select.value, "1h");
  assert.equal(document.querySelector("#duelLifetimeContent .metric-value").textContent, "127");
  assert.ok(document.querySelector('#opsRoomDetails[open] #duelDashboard'));
  assert.ok(!document.getElementById("turtleDashboard").closest("#livePanel"));
  activityResponse = original;
  section("live");
  await settle();
  assert.equal(live.value, "10m");
  const count = requests.length;
  Object.defineProperty(document, "hidden", {configurable:true, value:true});
  document.dispatchEvent(new window.Event("visibilitychange"));
  tick.callback();
  assert.equal(timers.size, 0);
  assert.equal(requests.length, count);
  document.getElementById("usersTab").click();
  Object.defineProperty(document, "hidden", {configurable:true, value:false});
  document.dispatchEvent(new window.Event("visibilitychange"));
  tick.callback();
  assert.equal(requests.length, count);
  await settle();
  dom.window.close();
  console.log("Admin activity UI: reports, live table, range isolation, late responses and foreground refresh passed");
})().catch(error => { dom.window.close(); console.error(error); process.exitCode = 1; });
