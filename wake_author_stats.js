'use strict';

(() => {
  if (location.pathname !== '/wake/author-stats') return;
  const el = id => document.getElementById(id);
  const token = () => localStorage.getItem('cedartoy_token') || '';
  let generation = 0, controller, displayedToken = '';
  const reasons = {last: '正常结束', off: '主动关闭', bankrupt: '余额耗尽'};
  const runTable = el('run-table'), runList = el('run-list');
  let runRequest, runPage = 1;

  const feedbackList = el('feedback-list');
  let feedbackRequest, feedbackPage = 0;

  function clearFeedback() {
    feedbackRequest?.abort();
    feedbackRequest = null;
    feedbackPage = 0;
    feedbackList.replaceChildren();
    el('feedback-status').textContent = el('feedback-page').textContent = '';
    el('feedback-pages').hidden = el('feedback-retry').hidden = true;
  }

  function feedbackRow(item) {
    const entry = document.createElement('details');
    const line = document.createElement('summary');
    const time = document.createElement('time');
    time.className = 'note';
    if (Number.isFinite(item.updated)) {
      const date = new Date(item.updated * 1000);
      time.dateTime = date.toISOString();
      time.textContent = date.toLocaleString('sv-SE', {year: 'numeric', month: '2-digit', day: '2-digit',
        hour: '2-digit', minute: '2-digit', hour12: false});
    } else {
      time.textContent = '—';
    }
    const title = cell('strong', item.title || '留白');
    const hasComment = Boolean(item.comment?.trim());
    const status = cell('span', hasComment ? '有留言 ' : '未留言');
    status.className = 'note';
    if (hasComment) status.append(cell('u', '查看'));
    line.append(time, title, status);
    entry.append(line);
    if (hasComment) entry.append(cell('p', item.comment));
    return entry;
  }

  function readingFeedback() {
    const box = feedbackList.getBoundingClientRect();
    return feedbackPage > 1 || el('private').contains(document.activeElement) ||
      feedbackList.scrollTop > 0 || feedbackList.querySelector('details[open]') ||
      (feedbackList.childElementCount && box.top < window.innerHeight && box.bottom > 0);
  }

  async function loadFeedback(number, background = false) {
    const who = token(), range = el('range').value;
    if (!who || who !== displayedToken || el('private').hidden) return;
    if (background && (feedbackRequest || readingFeedback())) return;
    feedbackRequest?.abort();
    const request = new AbortController();
    feedbackRequest = request;
    const paging = !background && el('feedback-pages').contains(document.activeElement);
    const active = () => feedbackRequest === request && token() === who && displayedToken === who &&
      el('range').value === range && !document.hidden;
    const timer = setTimeout(() => request.abort(), 15000);
    if (!background) {
      feedbackPage = number;
      el('feedback-prev').disabled = el('feedback-next').disabled = true;
      el('feedback-retry').hidden = true;
      el('feedback-status').textContent = '正在读取结局标题与留言…';
    }
    try {
      const res = await post('feedback', {range, page: number}, who, request.signal);
      const {items, page, pages} = await res.json();
      if (!active() || (background && readingFeedback())) return;
      feedbackList.replaceChildren(...items.map(feedbackRow));
      feedbackList.scrollTop = 0;
      feedbackPage = page;
      el('feedback-page').textContent = '第 ' + page + ' / ' + pages + ' 页';
      el('feedback-prev').disabled = page <= 1;
      el('feedback-next').disabled = page >= pages;
      el('feedback-pages').hidden = pages <= 1;
      el('feedback-status').textContent = items.length ? '' : '所选时段暂无结局标题与留言。';
      if (paging && (document.activeElement === document.body || el('feedback-pages').contains(document.activeElement))) {
        el('feedback-heading').focus();
      }
    } catch (err) {
      if (!active()) return;
      if (err.status === 401 || err.status === 403) {
        clear();
        status(err.status === 401 ? '登录已失效，请回到 4399 重新登录。' : '留言查看权限已失效。', true);
      } else if (!background) {
        el('feedback-status').textContent = '结局标题与留言暂时无法读取，请重试。';
        el('feedback-retry').hidden = false;
      }
    } finally {
      clearTimeout(timer);
      if (feedbackRequest === request) feedbackRequest = null;
    }
  }

  function clearRuns() {
    runRequest?.abort();
    runRequest = null;
    runPage = 1;
    el('runs').hidden = el('run-pages').hidden = el('run-data').hidden = el('run-retry').hidden = true;
    el('run-page').textContent = el('run-status').textContent = '';
    runTable.tHead.rows[0].replaceChildren();
    runTable.tBodies[0].replaceChildren();
    runList.replaceChildren();
  }

  function cell(tag, text) {
    const node = document.createElement(tag);
    node.textContent = text;
    return node;
  }

  function renderRuns({columns, items, page, pages}) {
    runTable.tHead.rows[0].replaceChildren(...columns.map(label => {
      const header = cell('th', label);
      header.scope = 'col';
      return header;
    }));
    runTable.tBodies[0].replaceChildren();
    runList.replaceChildren();
    items.forEach((values, i) => {
      const tr = runTable.tBodies[0].insertRow();
      const entry = document.createElement('details');
      entry.name = 'wake-run';
      entry.open = i === 0;
      const summary = cell('summary', '唤醒 ' + values[0] + ' 次');
      summary.append(cell('span', values[2]));
      const metrics = document.createElement('dl');
      columns.forEach((label, index) => {
        tr.insertCell().textContent = values[index];
        const field = document.createElement('div');
        field.append(cell('dt', label), cell('dd', values[index]));
        metrics.append(field);
      });
      entry.append(summary, metrics);
      runList.append(entry);
    });
    runPage = page;
    el('run-page').textContent = '第 ' + page + ' / ' + pages + ' 页';
    el('run-prev').disabled = page <= 1;
    el('run-next').disabled = page >= pages;
    el('run-pages').hidden = pages <= 1;
    el('run-data').hidden = !items.length;
    el('run-status').textContent = items.length ? '' : '所选时段暂无游玩记录。';
  }

  function readingRuns() {
    const panel = el('runs');
    const box = panel.getBoundingClientRect();
    return runPage !== 1 || panel.contains(document.activeElement) ||
      (runList.firstElementChild && (!runList.firstElementChild.open ||
        (box.top < window.innerHeight && box.bottom > 0)));
  }

  async function post(path, body, who, signal) {
    const res = await fetch('/wake/author-stats/' + path, {method: 'POST', cache: 'no-store',
      credentials: 'omit', redirect: 'error', signal,
      headers: {'Content-Type': 'application/json', Authorization: 'Bearer ' + who},
      body: JSON.stringify(body)});
    if (!res.ok) throw Object.assign(Error(), {status: res.status});
    return res;
  }

  async function loadRuns(number, background = false) {
    const who = token(), range = el('range').value;
    if (!who || displayedToken !== who || el('private').hidden) return;
    if (background && (runRequest || readingRuns())) return;
    runRequest?.abort();
    const request = new AbortController();
    runRequest = request;
    const active = () => runRequest === request && displayedToken === who && token() === who &&
      el('range').value === range && !document.hidden;
    const paging = !background && !el('run-data').hidden;
    const timer = setTimeout(() => request.abort(), 15000);
    el('runs').hidden = false;
    if (!background) {
      runPage = number;
      el('run-prev').disabled = el('run-next').disabled = true;
      el('run-retry').hidden = true;
      el('run-status').textContent = '正在读取逐局明细…';
    }
    try {
      const res = await post('runs', {range, page: number}, who, request.signal);
      const data = await res.json();
      if (!active() || (background && readingRuns())) return;
      renderRuns(data);
      if (paging && (document.activeElement === document.body || el('run-pages').contains(document.activeElement))) {
        el('runs-heading').focus();
      }
    } catch (err) {
      if (!active()) return;
      if (err.status === 401 || err.status === 403) {
        clear();
        status(err.status === 401 ? '登录已失效，请回到 4399 重新登录。' : '逐局查看权限已失效。', true);
      } else if (!background) {
        el('run-status').textContent = '逐局明细暂时无法读取，请重试。';
        el('run-retry').hidden = false;
      }
    } finally {
      clearTimeout(timer);
      if (runRequest === request) runRequest = null;
    }
  }

  function clear() {
    generation++;
    controller?.abort();
    displayedToken = '';
    el('toolbar').hidden = el('report').hidden = el('private').hidden = el('export').hidden = true;
    clearFeedback();
    clearRuns();
    el('endings').replaceChildren();
    el('players').textContent = el('finished').textContent = '';
  }

  function status(text, retry = false) {
    el('status').textContent = text;
    el('status').hidden = !text;
    el('retry').hidden = !retry;
  }

  function render(stats, author) {
    el('endings').replaceChildren();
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
    el('private').hidden = el('export').hidden = !author;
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
    if (!displayedToken) status('正在读取统计…');
    el('report').setAttribute('aria-busy', 'true');
    el('export').disabled = true;
    try {
      const access = await (await post('access', {}, who, request.signal)).json();
      if (!active()) return;
      if (!access.allowed) throw Object.assign(Error(), {status: 403});
      if (!access.author) {
        el('private').hidden = el('export').hidden = true;
        clearFeedback();
        clearRuns();
      }
      const stats = await (await post('stats', {range}, who, request.signal)).json();
      if (!active()) return;
      if (download && access.author) {
        const blob = await (await post('csv', {range}, who, request.signal)).blob();
        if (!active()) return;
        const url = URL.createObjectURL(blob);
        const link = document.createElement('a');
        link.href = url;
        link.download = 'wake-runs.csv';
        link.click();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
      }
      render(stats, access.author);
      displayedToken = who;
      el('report').setAttribute('aria-busy', 'false');
      el('export').disabled = false;
      el('toolbar').hidden = false;
      status('');
      if (access.author && !feedbackPage) loadFeedback(1);
      else if (access.author && !download && el('feedback-retry').hidden) loadFeedback(feedbackPage, true);
      if (access.author && el('runs').hidden) loadRuns(1);
      else if (access.author && !download && el('run-retry').hidden) loadRuns(runPage, true);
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

  el('range').onchange = () => { clearFeedback(); clearRuns(); load(); };
  el('run-next').onclick = () => loadRuns(runPage + 1);
  el('run-prev').onclick = () => loadRuns(runPage - 1);
  el('run-retry').onclick = () => loadRuns(runPage);
  el('feedback-prev').onclick = () => loadFeedback(feedbackPage - 1);
  el('feedback-next').onclick = () => loadFeedback(feedbackPage + 1);
  el('feedback-retry').onclick = () => loadFeedback(feedbackPage);
  el('export').onclick = () => load(true);
  el('retry').onclick = () => load();
  window.addEventListener('storage', e => {
    if (e.key === null || e.key === 'cedartoy_token') load();
  });
  window.addEventListener('pagehide', clear);
  window.addEventListener('pageshow', e => { if (e.persisted) load(); });
  document.addEventListener('visibilitychange', () => load());
  setInterval(() => { if (!document.hidden && !controller && !el('report').hidden) load(); }, 60000);
  load();
})();
