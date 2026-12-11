'use strict';

(() => {
  const byId = id => document.getElementById(id);
  const range = byId('range');
  const toolbar = byId('toolbar');
  const status = byId('status');
  const retry = byId('retry');
  const table = byId('activity');
  const metrics = ['ai_users', 'operations'];
  const modes = {tourist: '游客', walk: '轻松', welcome: '普通', king: '困难', green_hell: '绿色地狱', custom: '自定义'};
  const causes = {direct_damage: '直接伤害', snake_venom: '蛇咬', spider_venom: '蜘蛛咬伤', scorpion_venom: '蝎蜇',
    venom: '持续毒伤', dehydration: '脱水', bleeding: '流血', infection: '感染', nutrition_depletion: '营养耗尽',
    multiple: '多种因素', unknown: '未知'};
  const tokenKey = 'cedartoy_token';
  let generation = 0;
  let controller;
  let verifiedToken = '';

  function readToken() {
    try { return localStorage.getItem(tokenKey) || ''; }
    catch { return ''; }
  }

  function message(text, canRetry = false) {
    status.textContent = text;
    status.hidden = !text;
    retry.hidden = !canRetry;
  }

  function clearReport() {
    table.hidden = byId('definition').hidden = byId('snapshot').hidden = true;
    byId('lifecycle').hidden = true;
    byId('modes').replaceChildren();
    byId('causes').textContent = byId('duration').textContent = '';
    table.caption.textContent = '';
    for (const id of [...metrics, 'current_saves']) byId(id).textContent = '';
  }

  function reset() {
    generation++;
    controller?.abort();
    controller = undefined;
    verifiedToken = '';
    toolbar.hidden = true;
    clearReport();
    message('');
  }

  function showReport(data, period) {
    const count = n => Number.isSafeInteger(n) && n >= 0;
    const end = new Date(data.generated_at);
    if (data.range !== period || typeof data.generated_at !== 'string' || !Number.isFinite(end.getTime())
      || !metrics.every(id => count(data[id])) || data.ai_users > data.operations || !(data.current_saves === null || count(data.current_saves))) {
      throw Error('Invalid report');
    }
    const life = data.lifecycle;
    const rows = [];
    for (const [mode, label] of [...Object.entries(modes), [null, '合计']]) {
      const counts = mode ? life.by_difficulty[mode] : life;
      const tr = document.createElement('tr');
      const th = document.createElement('th');
      th.scope = 'row';
      th.textContent = label;
      tr.append(th);
      for (const kind of ['new', 'death', 'recover']) {
        if (!count(counts[kind])) throw Error('Invalid lifecycle count');
        tr.insertCell().textContent = counts[kind].toLocaleString('zh-CN');
      }
      rows.push(tr);
    }
    byId('modes').replaceChildren(...rows);
    byId('duration').textContent = life.avg_survival_hours === null ? '暂无样本' :
      life.avg_survival_hours.toLocaleString('zh-CN', {maximumFractionDigits: 2}) + ' 小时';
    const distribution = Object.entries(causes).filter(([key]) => life.death_causes[key] > 0)
      .map(([key, label]) => label + ' ' + life.death_causes[key]);
    byId('causes').textContent = '死因分布：' + (distribution.join('、') || '暂无记录');
    byId('lifecycle').hidden = false;
    table.caption.textContent = '截至 ' + end.toLocaleString('zh-CN', {hour12: false}) + '（本地时间）';
    for (const id of metrics) byId(id).textContent = data[id].toLocaleString('zh-CN');
    byId('current_saves').textContent = data.current_saves?.toLocaleString('zh-CN') ?? '暂时无法读取';
    table.hidden = byId('definition').hidden = byId('snapshot').hidden = false;
    message(data.operations ? '' : '所选范围暂无有效操作。', data.current_saves === null);
  }

  async function load({background = false} = {}) {
    const token = readToken();
    if (!token || token !== verifiedToken) reset();
    if (!token) {
      message('请先在 4399 登录人类账号，再打开本页。');
      return;
    }
    const version = ++generation;
    controller?.abort();
    const request = new AbortController();
    controller = request;
    const timer = setTimeout(() => request.abort(), 10000);
    const period = range.value;
    const current = () => version === generation && readToken() === token && !document.hidden;
    const post = (endpoint, body) => fetch('/jungle/author-stats/' + endpoint, {
      method: 'POST', headers: {'Content-Type': 'application/json', Authorization: 'Bearer ' + token},
      body: JSON.stringify(body), signal: request.signal, cache: 'no-store', credentials: 'omit', redirect: 'error',
    });
    async function json(endpoint, body) {
      const response = await post(endpoint, body);
      if (!response.ok) throw Object.assign(Error('Request failed'), {status: response.status});
      return response.json();
    }
    try {
      if (!background) {
        clearReport();
        message(verifiedToken ? '正在读取统计…' : '正在核验查看权限…');
      }
      if (!verifiedToken) {
        const access = await json('access', {});
        if (!current()) return;
        if (access.allowed !== true) throw Object.assign(Error('Access denied'), {status: 403});
        verifiedToken = token;
        toolbar.hidden = false;
        message('正在读取统计…');
      }
      const report = await json('stats', {range: period});
      if (current()) showReport(report, period);
    } catch (err) {
      if (!current()) return;
      clearReport();
      if (err.status === 401 || err.status === 403) {
        reset();
        message(err.status === 401 ? '登录已失效，请回到 4399 重新登录。' : '当前账号无权查看本游戏统计。');
      } else {
        message(verifiedToken ? '暂时无法读取统计，请重试。' : '暂时无法验证权限，请重试。', true);
      }
    } finally {
      clearTimeout(timer);
      if (controller === request) controller = undefined;
      if (version === generation && readToken() !== token) restart();
    }
  }

  function restart() {
    reset();
    if (!document.hidden) void load();
  }

  range.addEventListener('change', () => load());
  retry.addEventListener('click', () => load());
  window.addEventListener('storage', event => {
    if (event.key === tokenKey || event.key === null) restart();
  });
  window.addEventListener('pagehide', reset);
  window.addEventListener('pageshow', event => { if (event.persisted) restart(); });
  document.addEventListener('visibilitychange', restart);
  setInterval(() => {
    if (verifiedToken && !controller && !document.hidden) void load({background: true});
  }, 60000);
  if (!document.hidden) void load();
})();
