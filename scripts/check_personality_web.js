"use strict";
const assert = require("node:assert/strict");

// Called by check_research_scale_web.js --personality-tests with its real HTTP-handler bridge.
module.exports = async function checkPersonality({page, request, until, choose, storage, homeTitles, $}) {
  const games = ["twelve_affection", "lbti", "fwti", "kuma", "ipip_big_five"];
  const sourceAuthors = {
    twelve_affection: "@宿醉羊", lbti: "YOU-k", fwti: "Innei",
    kuma: "Kuma Type Shindan", ipip_big_five: "International Personality Item Pool"
  };
  const grants = {};
  async function api(game, player_id, action, args) {
    const response = await request("/api/" + game + "/" + action, {player_id, ...args});
    assert.equal(response.status, 200, response.body);
    return JSON.parse(response.body);
  }
  for (const game of games.filter(id => id !== "ipip_big_five")) {
    const player = "guest:webpeer" + game.replace(/_/g, "");
    let state = await api(game, player, "start", {mode: "full_fast"});
    while (!state.complete) {
      state = await api(game, player, "answer_batch", {
        session_id: state.session_id, expected_revision: state.answer_revision,
        answers: state.questions.slice(state.progress).map(q => q.options[0].value)
      });
    }
    grants[game] = (await api(game, player, "share", {session_id: state.session_id})).pair_code;
  }
  for (const width of [360, 430, 1280]) {
    await homeTitles(width, "?tab=test", true);
    for (const game of games) {
      const player = "guest:web" + game.replace(/_/g, "") + width;
      const options = {width};
      const saved = {cedartoy_guest_web_player_id: player};
      // Reopen a pre-fix fast session with a choice that exists only on this device.
      const legacyFast = width === 1280;
      let legacySession, draftKey, draft;
      if (legacyFast) {
        let state = await api(game, player, "start", {mode: "full_fast"});
        if (game === "fwti") {
          state = await api(game, player, "answer", {session_id: state.session_id, expected_revision: state.answer_revision,
            question_id: state.questions[0].id, answer: state.questions[0].options[0].value});
        }
        legacySession = state.session_id;
        const answers = Array(state.total).fill(null);
        state.saved_answers.forEach((v, i) => { answers[i] = v; });
        answers[state.progress] = state.questions[state.progress].options[1].value;
        draft = {game, session_id: legacySession, edition: "full_fast", total: state.total,
          answers, cursor: state.progress + 1, ...(game === "fwti" ? {changes: []} : {})};
        draftKey = `cedartoy_${game}_web_draft_${player}_${legacySession}_${state.answer_revision}`;
        saved[draftKey] = JSON.stringify(draft);
      }
      let dom = await page(game, saved, options);
      const element = id => $(dom, id);
      const source = element("source");
      assert.equal(source.previousElementSibling, element("questionPanel").parentElement);
      assert.equal(source.closest("[hidden]"), null);
      assert.ok(source.textContent.includes(sourceAuthors[game]));
      assert.deepEqual(Array.from(source.querySelectorAll("a"), a => a.href),
        Array.from(dom.window.eval("CONFIG.source").matchAll(/https:\/\/[^\s]+/g), match => match[0]));
      if (game === "twelve_affection") {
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
      function assertFirstQuestion() {
        assert.equal(element("modePanel").hidden, true);
        assert.equal(element("resumeDialog").open, false);
        assert.equal(element("questionPanel").hidden, false);
        assert.equal(dom.window.eval("activeState.mode"), "full");
        assert.equal(dom.window.eval("activeState.progress"), 0);
        assert.equal(dom.window.eval("cursor"), 0);
        assert.equal(element("questionNumber").textContent, game === "fwti" ? "前置题" : "QUESTION 1");
      }
      if (legacyFast) {
        assert.equal(element("questionPanel").hidden, false);
        assert.equal(element("modePanel").hidden, true);
        assert.equal(element("resumeDialog").open, false);
        assert.equal(dom.window.eval("activeState.session_id"), legacySession);
        assert.equal(dom.window.eval("activeState.mode"), "full_fast");
        assert.equal(dom.window.eval("cursor"), draft.cursor);
        assert.deepEqual(Array.from(dom.window.eval("answers")), draft.answers);
        assert.equal(storage(dom)[draftKey], saved[draftKey]);
      } else {
        assertFirstQuestion();
      }
      if (game === "fwti") {
        if (legacyFast) {
          await click("previousButton");
          await click("previousButton");
          await choose(dom, 3);
          assert.ok(element("resumeDialog").open);
          element("resumeChoices").children[1].click();
          await settled();
        } else {
          await choose(dom, 3);
        }
        assert.equal(dom.window.eval("activeState.questions.at(-1).id"), 37);
        await click("previousButton");
        await choose(dom, 0);
        assert.equal(dom.window.eval("activeState.questions.at(-1).id"), 32);
      }
      const index = dom.window.eval("cursor");
      const sessionId = dom.window.eval("activeState.session_id");
      await choose(dom);
      const before = element("questionText").textContent;
      await reload();
      assert.equal(element("questionText").textContent, before);
      assert.equal(dom.window.eval("activeState.session_id"), sessionId);
      if (!legacyFast) {
        await click("previousButton");
        const changed = dom.window.eval("activeState.questions[cursor].options[1].value");
        await choose(dom, 1);
        // Recover the edit from the server with only the guest identity on the device.
        dom.window.close();
        dom = await page(game, {cedartoy_guest_web_player_id: player}, options);
        assert.equal(dom.window.eval("activeState.saved_answers")[index], changed);
        assert.equal(dom.window.eval("cursor"), index + 1);
        assert.equal(element("questionText").textContent, before);
      }
      if (game === "fwti" && legacyFast) {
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
      if (legacyFast) {
        assert.equal(element("reviewPanel").hidden, false);
        await click("submitButton");
      }
      assert.equal(element("resultPanel").hidden, false, element("error").textContent);
      const report = element("resultStructured").textContent;
      assert.ok(report.length > 100 && !element("resultStructured").hidden);
      if (game === "fwti" && legacyFast) assert.ok(report.includes("附加称号") && report.includes("反复横跳"));
      if (game === "twelve_affection") {
        assert.ok(element("modePanel").hidden);
        assert.ok(!report.includes("@宿醉羊"));
        assert.ok(element("resultStructured").querySelector("canvas"));
        assert.equal(element("resultStructured").querySelectorAll(".metric-bar-row").length,24);
        assert.equal(element("resultStructured").querySelectorAll("section:last-child li").length,3);
      }
      await reload();
      assert.equal(element("resultPanel").hidden, false);
      assert.equal(element("resumeDialog").open, false);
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
      await settled();
      assertFirstQuestion();
      assert.notEqual(dom.window.eval("activeState.session_id"), sessionId);
      dom.window.close();
    }
    console.log(width + "px DOM · five tests · entry/resume, results, share, compare and direct retest passed");
  }
  const status = await request("/api/ipip_big_five/start",{mode:"full",player_id:"guest:webai"},{Authorization:"Bearer fixture-ai"});
  assert.equal(status.status,403);
};
