"use strict";
const assert = require("node:assert/strict");

// Called by check_research_scale_web.js --personality-tests with its real HTTP-handler bridge.
module.exports = async function checkPersonality({page, request, until, choose, storage, homeTitles, $}) {
  const games = ["twelve_affection", "lbti", "fwti", "kuma", "ipip_big_five"];
  const grants = {};
  for (const game of games.filter(id => id !== "ipip_big_five")) {
    const player_id = "guest:webpeer" + game.replace(/_/g, "");
    async function peerAction(action, args) {
      const response = await request("/api/" + game + "/" + action, {player_id, ...args});
      assert.equal(response.status, 200, response.body);
      return JSON.parse(response.body);
    }
    let state = await peerAction("start", {mode: "full_fast"});
    while (!state.complete) {
      state = await peerAction("answer_batch", {
        session_id: state.session_id, expected_revision: state.answer_revision,
        answers: state.questions.slice(state.progress).map(q => q.options[0].value)
      });
    }
    grants[game] = (await peerAction("share", {session_id: state.session_id})).pair_code;
  }
  for (const width of [360, 430, 1280]) {
    await homeTitles(width, "?tab=test", true);
    for (const game of games) {
      const player = "guest:web" + game.replace(/_/g, "") + width;
      const options = {width};
      let dom = await page(game, {cedartoy_guest_web_player_id: player}, options);
      const element = id => $(dom, id);
      if (game === "twelve_affection") {
        const source = element("source");
        assert.equal(source.parentElement, element("modePanel"));
        assert.equal(element("modePanel").lastElementChild, source);
        assert.ok(source.textContent.startsWith("人格分类灵感来源于 @宿醉羊的《十二系情感人设》，题库参考 LAS 爱情态度理论，计分规则、人格解读及配对分析由 CedarToy 独立设计。"));
        assert.deepEqual(Array.from(source.querySelectorAll("a"), a => a.href), [
          "https://4mexrkuzd1fqu.doubao.link/app/app_17hjyrxb10q",
          "https://doi.org/10.1037/0022-3514.50.2.392"
        ]);
      }
      const settled = () => until(() => !dom.window.eval("busy"), game + " write");
      async function reload() {
        const saved = storage(dom);
        dom.window.close();
        dom = await page(game, saved, options);
      }
      async function click(id) {
        element(id).click();
        await settled();
      }
      const mode = width === 430 ? "full" : "full_fast";
      element("modes").children[mode === "full" ? 0 : 1].click();
      await settled();
      if (game === "fwti") {
        assert.equal(element("questionNumber").textContent, "前置题");
        await choose(dom, 3);
        assert.equal(dom.window.eval("activeState.questions.at(-1).id"), 37);
        await click("previousButton");
        await choose(dom, 0);
        assert.equal(dom.window.eval("activeState.questions.at(-1).id"), 32);
      }
      await choose(dom);
      const before = element("questionText").textContent;
      await reload();
      assert.equal(element("questionText").textContent, before);
      if (game === "fwti" && mode === "full_fast") {
        for (const value of [1, 2, 0]) {
          await click("previousButton");
          await choose(dom, value);
        }
        await reload();
      }
      let steps = 0;
      while (!element("questionPanel").hidden) {
        assert.ok(++steps <= 60, game + " stuck on " + element("error").textContent);
        await choose(dom, game === "twelve_affection" ? 2 : 0);
      }
      if (mode === "full_fast") {
        assert.equal(element("reviewPanel").hidden, false);
        await click("submitButton");
      }
      assert.equal(element("resultPanel").hidden, false, element("error").textContent);
      const report = element("resultStructured").textContent;
      assert.ok(report.length > 100 && !element("resultStructured").hidden);
      if (game === "fwti" && mode === "full_fast") assert.ok(report.includes("附加称号") && report.includes("反复横跳"));
      if (game === "twelve_affection") {
        assert.ok(element("modePanel").hidden);
        assert.ok(!report.includes("@宿醉羊"));
        assert.ok(element("resultStructured").querySelector("canvas"));
        assert.equal(element("resultStructured").querySelectorAll(".metric-bar-row").length,24);
        assert.equal(element("resultStructured").querySelectorAll("section:last-child li").length,3);
      }
      await reload();
      assert.equal(element("resultStructured").textContent, report);
      assert.equal(element("compareBox").hidden, game === "ipip_big_five");
      await click("shareButton");
      assert.ok(!element("shareOutput").hidden && !element("shareOutput").textContent.includes("guest:"));
      if (game !== "ipip_big_five") {
        const code = element("shareOutput").textContent.match(/pair-[\w-]+/)[0];
        assert.notEqual(code, grants[game]);
        element("comparePlayerId").value = grants[game];
        await click("compareButton");
        assert.equal(element("compareButton").dataset.view,"pair",element("error").textContent);
        assert.notEqual(element("resultStructured").textContent,report);
        await click("compareButton");
        assert.equal(element("resultStructured").textContent,report);
        await click("unshareButton");
      }
      await click("restartButton");
      assert.ok(element("resumeDialog").open);
      element("resumeChoices").children[0].click();
      assert.equal(element("resultStructured").textContent, report);
      await click("restartButton");
      element("resumeChoices").children[1].click();
      element("modes").children[0].click();
      await settled();
      assert.equal(dom.window.eval("activeState.progress"),0);
      dom.window.close();
    }
    console.log(width + "px DOM · five modes/results, refresh, share, compare and retest passed");
  }
  const status = await request("/api/ipip_big_five/start",{mode:"full",player_id:"guest:webai"},{Authorization:"Bearer fixture-ai"});
  assert.equal(status.status,403);
};
