'use strict';

(() => {
  const el = id => document.getElementById(id);
  const token = () => localStorage.getItem('cedartoy_token') || '';
  let generation = 0, page = 1, controller, displayedToken = '';
  const reasons = {last: '正常结束', off: '主动关闭', bankrupt: '余额耗尽'};

  function clear() {
    generation++;
    controller?.abort();
    displayedToken = '';
    el('toolbar').hidden = el('report').hidden = el('private').hidden = el('export').hidden = true;
    el('items').replaceChildren();
    el('endings').replaceChildren();
    el('players').textContent = el('finished').textContent = '';
  }

  function status(text, retry = false) {
    el('status').textContent = text;
    el('status').hidden = !text;
    el('retry').hidden = !retry;
  }

  function render(stats, feedback) {
    el('endings').replaceChildren();
    el('items').replaceChildren();
    el('players').textContent = stats.players;
    el('finished').textContent = stats.finished;
    const total = Object.values(stats.endings).reduce((a, b) => a + b, 0);
    for (const [reason, label] of Object.entries(reasons)) {
      const row = document.createElement('tr');
      const head = document.createElement('th');
      head.scope = 'row';
      head.textContent = label;
      row.append(head);
      const count = stats.endings[reason];
      row.insertCell().textContent = count;
      row.insertCell().textContent = total ? (100 * count / total).toFixed(1) + '%' : '—';
      el('endings').append(row);
    }
    if (feedback) {
      for (const item of feedback.items) {
        const entry = document.createElement('article');
        entry.className = 'entry';
        const title = document.createElement('strong');
        title.textContent = item.title ?? '（留白）';
        const message = document.createElement('p');
        message.textContent = item.comment || '未留言';
        entry.append(title, message);
        el('items').append(entry);
      }
      if (!feedback.items.length) el('items').textContent = '所选时段暂无已命名或留白的结局。';
      page = feedback.page;
      el('page').textContent = '第 ' + page + ' / ' + feedback.pages + ' 页';
      el('prev').disabled = page <= 1;
      el('next').disabled = page >= feedback.pages;
      el('pager').hidden = feedback.pages <= 1;
    }
    el('private').hidden = el('export').hidden = !feedback;
    el('report').hidden = false;
  }

  async function load(download = false) {
    const who = token(), range = el('range').value;
    if (document.hidden || !who || displayedToken !== who) clear();
    if (document.hidden) return;
    const current = ++generation;
    controller?.abort();
    if (!who) return status('请先在 4399 登录人类账号，再打开本页。');
    const active = () => current === generation && token() === who && !document.hidden;
    const request = new AbortController();
    controller = request;
    const timer = setTimeout(() => request.abort(), 15000);
    async function post(path, body) {
      const res = await fetch('/wake/author-stats/' + path, {method: 'POST',
        headers: {'Content-Type': 'application/json', Authorization: 'Bearer ' + who},
        body: JSON.stringify(body), signal: request.signal, cache: 'no-store', credentials: 'omit', redirect: 'error'});
      if (!res.ok) throw Object.assign(Error(), {status: res.status});
      return res;
    }
    if (!displayedToken) status('正在读取统计…');
    el('report').setAttribute('aria-busy', 'true');
    for (const id of ['prev', 'next', 'export']) el(id).disabled = true;
    try {
      const access = await (await post('access', {})).json();
      if (!active()) return;
      if (!access.allowed) throw Object.assign(Error(), {status: 403});
      if (!access.author) {
        el('private').hidden = el('export').hidden = true;
        el('items').replaceChildren();
      }
      const stats = await (await post('stats', {range})).json();
      const feedback = access.author ? await (await post('feedback', {range, page})).json() : null;
      if (!active()) return;
      if (download && access.author) {
        const blob = await (await post('csv', {range})).blob();
        if (!active()) return;
        const url = URL.createObjectURL(blob);
        const link = document.createElement('a');
        link.href = url;
        link.download = 'wake-runs.csv';
        link.click();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
      }
      render(stats, feedback);
      displayedToken = who;
      el('report').setAttribute('aria-busy', 'false');
      el('export').disabled = false;
      el('toolbar').hidden = false;
      status('');
    } catch (err) {
      if (!active()) return;
      clear();
      if (err.status === 401) status('登录已失效，请回到 4399 重新登录。');
      else if (err.status === 403) status('当前账号无权查看此项统计。', true);
      else status('暂时无法读取统计，请重试。', true);
    } finally {
      clearTimeout(timer);
      if (request === controller) controller = null;
    }
  }

  el('range').onchange = () => { page = 1; load(); };
  el('prev').onclick = () => { page--; load(); };
  el('next').onclick = () => { page++; load(); };
  el('export').onclick = () => load(true);
  el('retry').onclick = () => load();
  window.addEventListener('storage', e => {
    if (e.key === null || e.key === 'cedartoy_token') { page = 1; load(); }
  });
  window.addEventListener('pagehide', clear);
  window.addEventListener('pageshow', e => { if (e.persisted) load(); });
  document.addEventListener('visibilitychange', () => load());
  setInterval(() => { if (!document.hidden && !controller && !el('report').hidden) load(); }, 60000);
  load();
})();
