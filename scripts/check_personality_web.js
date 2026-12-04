"use strict";
const assert = require("node:assert/strict");

// Called by check_research_scale_web.js --personality-tests with its real HTTP-handler bridge.
module.exports = async function checkPersonality({page, request, requests, until, choose, storage, homeTitles, $}) {
  const games = ["twelve_affection", "lbti", "fwti", "kuma", "ipip_big_five"];
  const sourceAuthors = {
    twelve_affection: "@宿醉羊", lbti: "YOU-k", fwti: "Innei",
    kuma: "Kuma Type Shindan", ipip_big_five: "International Personality Item Pool"
  };
  const intros = {
    twelve_affection: "想想你对一个人动心时，哪些感受会说出口，哪些会先藏在心里。按每句话和你的贴合程度选 1 到 5，没经历过的情境可以想象自己会怎么做。",
    kuma: "想象你要和喜欢的人约会，你会怎样联系对方、安排这一天？读每句话，选出它与你平时做法的符合程度。",
    ipip_big_five: "回想你最近和人相处、处理日常事务时的样子。请按你现在通常的表现判断每句话描述得有多准确，可参照你认识的同性别、年龄相近的人。",
    lbti: "把自己放进每个小场景里，想想对方的消息或举动会让你有什么反应。选你当时最可能有的念头或做法。",
    fwti: "想一想你在喜欢一个人时，面对暧昧、吃醋或争执会怎么做。先选择当前的感情状态，再按真实反应回答接下来的题目。"
  };
  const scaleValues = {twelve_affection: [1, 2, 3, 4, 5], kuma: [-2, -1, 0, 1, 2], ipip_big_five: [1, 2, 3, 4, 5]};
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
    grants[game] = state.pair_code;
  }
  for (const width of [360, 390, 430, 1280]) {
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
          // A local draft alone cannot establish the server's question branch.
          const key = `cedartoy_fwti_web_draft_${player}_${state.session_id}_${state.answer_revision}`;
          const pre = await page(game, {...saved, [key]: JSON.stringify({answers: [0], cursor: 1})}, options);
          assert.equal($(pre, "saveAnswerButton").textContent, "下一题");
          assert.equal($(pre, "saveAnswerButton").disabled, true);
          pre.window.close();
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
        saved[draftKey] = JSON.stringify({...draft, cursor: game === "kuma" ? state.total - 1 : draft.cursor});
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
      function assertQuestion(selectedValue) {
        const choices = Array.from(dom.window.eval("activeState.questions[cursor].options"));
        const buttons = Array.from(element("answers").querySelectorAll("button"));
        assert.equal(element("questionIntro").hidden, dom.window.eval("cursor") !== 0);
        if (!element("questionIntro").hidden) assert.equal(element("questionIntro").textContent, intros[game]);
        assert.ok(element("modeLabel").hidden && element("questionNumber").hidden);
        assert.deepEqual(Array.from(element("previousButton").parentElement.querySelectorAll("button:not([hidden])"), b => b.id),
          ["previousButton", "saveAnswerButton"]);
        assert.equal(element("previousButton").disabled, dom.window.eval("cursor === 0"));
        assert.equal(element("saveAnswerButton").disabled, !Number.isInteger(selectedValue));
        if (dom.window.eval("cursor < activeState.total - 1") || game === "fwti" && dom.window.eval("cursor === 0")) {
          assert.equal(element("saveAnswerButton").textContent, "下一题");
        }
        assert.equal(element("restartButton").closest("[hidden]"), element("resultPanel"));
        assert.equal(buttons.length, choices.length);
        const track = element("answers").querySelector(".research-scale-track");
        if (scaleValues[game]) {
          assert.ok(track);
          assert.equal(dom.window.getComputedStyle(track).gridTemplateColumns, "repeat(5, minmax(0, 1fr))");
          assert.deepEqual(Array.from(track.children), buttons);
          assert.deepEqual(buttons.map(b => b.textContent), scaleValues[game].map(String));
          assert.deepEqual(choices.map(o => o.value), scaleValues[game]);
          assert.deepEqual(buttons.map(b => b.getAttribute("aria-label")), choices.map(o => `${o.value}，${o.text}`));
          assert.deepEqual(Array.from(element("answers").querySelector(".research-scale-ends").children, n => n.textContent),
            [`${choices[0].value} · ${choices[0].text}`, ...(game === "ipip_big_five" ? [] : [choices[2].text]), `${choices[4].value} · ${choices[4].text}`]);
        } else {
          assert.equal(track, null);
          assert.ok(buttons.every(b => b.classList.contains("answer-button")));
          assert.deepEqual(buttons.map(b => b.textContent), choices.map((o, index) => `${index + 1}. ${o.text}`));
        }
        buttons.forEach((b, i) => {
          const selected = choices[i].value === selectedValue;
          assert.equal(b.classList.contains("selected"), selected);
          assert.equal(b.getAttribute("aria-pressed"), String(selected));
        });
      }
      function assertFirstQuestion() {
        assert.equal(element("modePanel").hidden, true);
        assert.equal(element("resumeDialog").open, false);
        assert.equal(element("questionPanel").hidden, false);
        assert.equal(dom.window.eval("activeState.mode"), "full");
        assert.equal(dom.window.eval("activeState.progress"), 0);
        assert.equal(dom.window.eval("cursor"), 0);
        assert.equal(element("progressLabel").textContent, game === "fwti" ? "前置题" : "1 / " + dom.window.eval("activeState.total"));
        assertQuestion(null);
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
        assertQuestion(null);
        await click("previousButton");
        assertQuestion(draft.answers[draft.cursor - 1]);
        const beforeNext = requests.length;
        await click("saveAnswerButton");
        assert.equal(dom.window.eval("cursor"), draft.cursor);
        assert.equal(requests.length, beforeNext);
      } else {
        assertFirstQuestion();
        const beforeNext = requests.length;
        await click("saveAnswerButton");
        assert.equal(dom.window.eval("cursor"), 0);
        assert.equal(requests.length, beforeNext);
      }
      if (scaleValues[game] && width === 390) {
        // Every displayed step must write its original value, including Kuma's zero.
        for (const [i, value] of scaleValues[game].entries()) {
          await choose(dom, i);
          assert.equal(dom.window.eval("cursor"), 1);
          await reload();
          assert.equal(dom.window.eval("activeState.saved_answers[0]"), value);
          await click("previousButton");
          assertQuestion(value);
        }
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
        assertQuestion(dom.window.eval("activeState.saved_answers[0]"));
        const beforeNext = requests.length;
        await click("saveAnswerButton");
        assert.equal(dom.window.eval("cursor"), 1);
        assert.equal(dom.window.eval("activeState.questions.at(-1).id"), 37);
        assert.equal(requests.length, beforeNext);
        await click("previousButton");
        await choose(dom, 0);
        assert.equal(dom.window.eval("activeState.questions.at(-1).id"), 32);
      }
      const index = dom.window.eval("cursor");
      assertQuestion(dom.window.eval("answers[cursor]"));
      const sessionId = dom.window.eval("activeState.session_id");
      const firstValue = dom.window.eval("activeState.questions[cursor].options[0].value");
      await choose(dom);
      const before = element("questionText").textContent;
      await reload();
      assert.equal(element("questionText").textContent, before);
      assert.equal(dom.window.eval("activeState.session_id"), sessionId);
      if (!legacyFast) {
        await click("previousButton");
        assert.equal(dom.window.eval("activeState.saved_answers[cursor]"), firstValue);
        assertQuestion(firstValue);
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
      // Return to the first unanswered question without selecting any option again.
      const target = game === "twelve_affection" ? 10 : 4;
      while (dom.window.eval("cursor") < target) {
        const previous = dom.window.eval("cursor");
        element("answers").querySelector("button").click();
        if (!legacyFast) {
          assert.equal(element("previousButton").disabled, true);
          assert.equal(element("saveAnswerButton").disabled, true);
          element("previousButton").click();
        }
        await settled();
        assert.equal(dom.window.eval("cursor"), previous + 1);
      }
      const snapshot = () => dom.window.eval("JSON.stringify([answers, activeState.saved_answers, activeState.answer_revision, activeState.progress, fwtiChanges])");
      const stateBefore = snapshot(), beforeNext = requests.length;
      const question = element("questionText").textContent, progress = element("progressLabel").textContent;
      await click("previousButton");
      await click("previousButton");
      for (let step = 0; step < 2; step++) {
        assertQuestion(dom.window.eval("answers[cursor]"));
        await click("saveAnswerButton");
      }
      assertQuestion(null);
      await click("saveAnswerButton");
      assert.equal(requests.length, beforeNext);
      assert.equal(snapshot(), stateBefore);
      assert.equal(dom.window.eval("cursor"), target);
      assert.equal(element("questionText").textContent, question);
      assert.equal(element("progressLabel").textContent, progress);
      await reload();
      assert.equal(dom.window.eval("cursor"), target);
      assert.equal(snapshot(), stateBefore);
      let steps = 0;
      while (!element("questionPanel").hidden) {
        assert.ok(++steps <= 60, game + " stuck on " + element("error").textContent);
        assertQuestion(dom.window.eval("answers[cursor]"));
        await choose(dom, game === "twelve_affection" ? 2 : 0);
      }
      if (legacyFast) {
        assert.equal(element("reviewPanel").hidden, false);
        const beforeReview = requests.length;
        await click("modifyButton");
        assertQuestion(dom.window.eval("answers[cursor]"));
        assert.equal(element("saveAnswerButton").textContent, element("reviewButton").textContent);
        await click("previousButton");
        await click("saveAnswerButton");
        await click("saveAnswerButton");
        assert.equal(element("reviewPanel").hidden, false);
        assert.equal(requests.length, beforeReview);
        await click("submitButton");
      }
      assert.equal(element("resultPanel").hidden, false, element("error").textContent);
      const report = element("resultStructured").textContent;
      assert.ok(report.length > 100 && !element("resultStructured").hidden);
      if (game === "fwti" && legacyFast) assert.ok(report.includes("附加称号") && report.includes("反复横跳"));
      if (game === "twelve_affection") {
        assert.ok(element("modePanel").hidden);
        assert.ok(!report.includes("@宿醉羊"));
        const root = element("resultStructured");
        const radar = root.querySelector("figure svg");
        assert.equal(radar.querySelectorAll("text").length, 24);
        const bars = [...root.querySelectorAll(".dimension-bars [role=progressbar]")];
        assert.equal(bars.length, 12);
        assert.ok(bars.every(bar => !bar.closest("details") && bar.getAttribute("aria-valuemax") === "1"));
        assert.equal(root.querySelector("table, details"), null);
        assert.deepEqual([...root.querySelectorAll(".personality-entries")].slice(-2).map(list => list.children.length), [3, 3]);
      } else if (game === "fwti" || game === "kuma") {
        const view = dom.window.eval("activeState.result_data");
        const axes = [...element("resultStructured").querySelectorAll(".open-axis")];
        assert.equal(axes.length, 4);
        axes.forEach((bar, i) => {
          const a = view.axes[i];
          const expected = game === "fwti"
            ? [Math.max(0, -a.value), Math.max(0, a.value)]
            : [a.left_score / a.maximum, a.right_score / a.maximum];
          assert.deepEqual([...bar.children].map(fill => parseFloat(fill.style.width)), expected.map(v => v * 50));
          assert.equal(bar.closest("details"), null);
        });
        if (game === "fwti") {
          assert.ok(!report.includes("你的答题片段"));
          assert.equal(element("resultStructured").querySelectorAll(".open-level-steps .filled").length, view.waste_level);
        }
      } else if (game === "lbti") {
        const tracks = [...element("resultStructured").querySelectorAll("[role=progressbar]")];
        assert.equal(tracks.length, 15);
        assert.ok(tracks.slice(0, 10).every(bar => bar.getAttribute("aria-valuemin") === "2" && bar.getAttribute("aria-valuemax") === "8"));
        assert.ok(tracks.slice(10).every(bar => bar.getAttribute("aria-valuemax") === "100"));
      } else if (game === "ipip_big_five") {
        const rows = [...element("resultStructured").querySelectorAll(".metric-bar-row")];
        assert.equal(rows.length, 5);
        for (const row of rows) {
          const track = row.querySelector("[role=progressbar]");
          assert.equal(track.getAttribute("aria-valuemin"), "10");
          assert.equal(track.getAttribute("aria-valuemax"), "50");
          assert.equal(row.querySelector("p"), null);
        }
        const notes = [...element("resultStructured").querySelectorAll(".open-trait")];
        const traits = Array.from(dom.window.eval("activeState.result_data.traits"));
        assert.deepEqual(notes.map(n => n.querySelector("h4").textContent), traits.map(t => `${t.label} ${t.value}/50`));
        assert.deepEqual(notes.map(n => n.querySelector("p").textContent), traits.map(t => t.explanation));
      }
      const completedCode = dom.window.eval("activeState.pair_code");
      if (completedCode && width === 430) {
        assert.equal((await api(game, player, "share", {session_id: sessionId})).pair_code, completedCode);
      }
      await reload();
      assert.equal(element("resultPanel").hidden, false);
      assert.equal(element("resumeDialog").open, false);
      assert.equal(element("resultStructured").textContent, report);
      assert.equal(element("compareBox").hidden, game === "ipip_big_five");
      assert.deepEqual([...element("resultActions").children].map(el => el.id), ["restartButton"]);
      if (game !== "ipip_big_five") {
        const code = element("ownCode").textContent;
        assert.match(code, /^pair-[\w-]{24}$/);
        assert.equal(code, completedCode);
        assert.equal(dom.window.eval("activeState.shared"), width === 430);
        assert.notEqual(code, grants[game]);
        const box = element("compareBox");
        if (width === 360 || width === 390) {
          const style = dom.window.getComputedStyle(element("ownCode"));
          assert.equal(style.maxWidth, "100%");
          assert.equal(style.overflowWrap, "anywhere");
          assert.equal(dom.window.getComputedStyle(element("ownCode").parentElement).flexWrap, "wrap");
        }
        assert.deepEqual([...box.querySelectorAll("button")].map(b => b.id), ["ownCode", "compareButton"]);
        assert.equal(box.querySelector("p").textContent, "输入小机对测码或 ID，查看匹配度。");
        assert.doesNotMatch(box.textContent, /停用|启用|关闭|允许绑定|持码|授权/);
        assert.equal(element("codeLabel").textContent, "我的对测码");
        const writes = [];
        const clipboard = {writeText: async value => { writes.push(value); }};
        Object.defineProperty(dom.window.navigator, "clipboard", {value: clipboard});
        const beforeCopy = requests.length;
        await click("ownCode");
        assert.deepEqual(writes, [code]);
        await until(() => element("codeLabel").textContent === "已复制", "copy feedback");
        clipboard.writeText = async () => { throw new Error("denied"); };
        await click("ownCode");
        await until(() => element("codeNotice").textContent === "请手动复制对测码", "manual copy");
        assert.equal(element("codeLabel").textContent, "我的对测码");
        assert.equal(dom.window.getSelection().toString(), code);
        assert.equal(requests.length, beforeCopy);
        element("comparePlayerId").value = grants[game];
        await click("compareButton");
        assert.ok(!element("pairReturn").hidden && element("compareBox").hidden, element("error").textContent);
        assert.notEqual(element("resultStructured").textContent, report);
        assert.equal(element("comparePlayerId").value, "");
        if (game === "twelve_affection") {
          const root = element("resultStructured");
          const factorBars = [...root.querySelectorAll(".factor-bars [role=progressbar]")];
          assert.equal(factorBars.length, 3);
          assert.deepEqual(factorBars.map(bar => bar.getAttribute("aria-valuemax")), ["40", "30", "30"]);
          assert.ok(factorBars.every(bar => Number(bar.getAttribute("aria-valuenow")) <= Number(bar.getAttribute("aria-valuemax"))));
          assert.equal(root.querySelectorAll(".dimension-pairs .metric-bar-row").length, 24);
          assert.equal(root.querySelector("table"), null);
        }
        if (width === 390) await api(game, player, "unshare", {session_id: sessionId});
        await click("returnToOwn");
        assert.equal(element("resultStructured").textContent, report);
        if (width === 390) assert.equal(element("ownCode").textContent, "生成对测码");
        else {
          assert.equal(element("ownCode").textContent, code);
          assert.equal(dom.window.eval("activeState.shared"), width === 430);
          await api(game, player, "unshare", {session_id: sessionId});
        }
        // Old unshared results and explicit revocations have the same stored state.
        const beforeReload = requests.length;
        await reload();
        assert.deepEqual(requests.slice(beforeReload).map(r => r.url), [`/api/${game}/result`]);
        assert.equal(element("ownCode").closest("[hidden]"), null);
        assert.equal(element("ownCode").textContent, "生成对测码");
        await click("ownCode");
        assert.equal(requests.at(-1).url, `/api/${game}/share`);
        assert.equal(requests.at(-1).body.code_only, true);
        assert.equal(requests.at(-1).body.session_id, sessionId);
        const generated = element("ownCode").textContent;
        assert.match(generated, /^pair-[\w-]{24}$/);
        assert.notEqual(generated, code);
        await reload();
        assert.equal(element("ownCode").textContent, generated);
        assert.equal(dom.window.eval("activeState.shared"), false);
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
    console.log(width + "px DOM · five tests · navigation without writes, resume, results, share, compare and retest passed");
  }
  const status = await request("/api/ipip_big_five/start",{mode:"full",player_id:"guest:webai"},{Authorization:"Bearer fixture-ai"});
  assert.equal(status.status,403);
};
