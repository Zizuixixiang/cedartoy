"use strict";

// Synthetic administrator responses shared by the DOM and browser tests.
function activityFixture(url) {
  const query = new URL(url, "https://example.invalid").searchParams;
  const duel = {ok: true, range: {invite_rooms: 7, started_invite_rooms: 3, game_distribution: [
    {game_type: "gem_merchant", rooms: 7}, {game_type: "monopoly_plus", rooms: 3},
  ]}};
  if (query.get("view") === "panel") {
    const range = query.get("range");
    const hours = {"10m": "10分钟", "1h": "1小时", "6h": "6小时", "12h": "12小时", "24h": "24小时"};
    if (!Object.hasOwn(hours, range)) throw Error("invalid live range");
    return {
      generated_at: "2026-12-21T15:30:00Z",
      range: {label: hours[range], start_at: "2026-12-21T14:30:00Z", end_at: "2026-12-21T15:30:00Z"},
      overview: {ok: true, games: [
        {game:"eco", name:"瓶中生态", active_users:3, human_users:1, ai_users:2},
        {game:"memoria", active_users:0, human_users:0, ai_users:0},
        {game:"duel", name:"双弈", active_users:12, human_users:5, ai_users:7},
      ]},
      duel: {...duel, realtime:{active_rooms:9}, lifetime:{total:143, finished:105, archived:32, playing:6},
        chips:{exchange:{requests:14, items:[{item_key:"sample", item_title:"测试商品", requests:13}]}}},
      turtle: {ok:true, realtime:{active_rooms:4}, range:{question_count:81, solved_rooms:7}},
    };
  }
  if (query.get("view") === "duel_lifetime") return {lifetime: {total: 127, finished: 100, archived: 21, playing: 6}};
  if (query.get("view") === "room_metrics") return query.get("game") === "duel" ? duel : {ok: true};
  if (query.get("view") !== "statistics") throw Error("unexpected view " + url);
  const section = query.get("section"), game = query.get("game");
  const base = {rows: [], trend: [], games: [], coverage: "有效操作已覆盖测试时段（北京时间）。"};
  if (section === "tech") return {...base, coverage: "", rows: [
    {group: "MCP 工具", label: "工具调用成功率", value: "98.3%", detail: "外部调用"},
    {group: "模型调用", label: "模型调用", value: 345},
    {group: "服务器", label: "CPU 峰值", value: null, detail: "等待采样"},
  ]};
  if (section === "games" && !game) return {...base, catalog: {turtle_soup: "海龟汤", eco: "瓶中生态", duel: "双弈", rnss: "你在人际关系中的需求被满足了吗？", memoria: "Memoria 车站"},
    games: [{game: "eco", human: 15, ai: 28, operations: 1342}, {game: "duel", human: 93, ai: 725, operations: 15389},
      {game: "turtle_soup", human: 35, ai: 43, operations: 201}, {game: "rnss", human: 3, ai: 12, operations: 22}]};
  const trend = Array.from({length: 7}, (_, i) => ({
    date: query.get("grain") === "month" ? `2026-0${i+1}` : `2026-12-${i+10}`,
    human: 300 + i, ai: 1200 + i, operations: [9834, 17560, 13394, 11750, 15000, 14300, 17620][i], registrations: 34 + i,
  }));
  const all = section === "overview" && query.get("range") === "all";
  const rows = [
    {label: "区间活跃账号", value: all ? 1234567 : 4245, key: "active", detail: all ? "人类 400,000 · 小机 834,567" : "人类 1,340 · 小机 2,905"},
    {label: "区间有效游戏操作", value: all ? 1657879 : 239722, key: "operations"},
  ];
  if (section === "overview") rows.unshift({label: "累计注册（可核实下限）", value: all ? 12345678 : 16483, key: "registered", detail: "快照 2026-12-16 18:40，含可核实注销"});
  if (section === "overview") rows.push({label: "现存账号", value: 15541, detail: "人类 6,318 · 小机 9,223"}, {label: "次日留存", value: null, detail: "等待完整周期"});
  if (game === "duel") {
    const kinds = ["ordinary","invite","unknown"], outcomes = ["normal","resign","forfeit","other"];
    const counts = [[863,150,15,3],[320,16,5,1],[72,9,12,250]];
    for (const [k, kind] of [...kinds,"total"].entries()) {
      for (const [o, outcome] of [...outcomes,"total"].entries()) {
        const value = counts.reduce((n, row, i) => n + (kind === "total" || i === k
          ? row.reduce((sum, cell, j) => sum + (outcome === "total" || j === o ? cell : 0), 0) : 0), 0);
        rows.push({label:"房型与结束方式", value, matrix:"duel_outcomes",kind,outcome});
      }
    }
  }
  return {...base, rows, trend};
}

module.exports = activityFixture;
