'use strict';

(() => {
  if (location.pathname !== '/wake/author-stats') return;
  const el = id => document.getElementById(id);
  const token = () => localStorage.getItem('cedartoy_token') || '';
  let generation = 0, controller, displayedToken = '';
  const reasons = {last: '正常结束', off: '主动关闭', bankrupt: '余额耗尽'};
  const milestones = {replica_exists: '已创建副本', sealed: '已封存', project_complete: '已完成项目', wake_off: '已关闭定时唤醒'};
  const overview = ['players', 'finished', 'total_runs', 'ongoing_runs', 'ended_runs'];
  const meanUnits = {turn: '次', gig_income: '元', balance: '元'};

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

  function cell(tag, text) {
    const node = document.createElement(tag);
    node.textContent = text;
    return node;
  }

  async function post(path, body, who, signal) {
    const res = await fetch('/wake/author-stats/' + path, {method: 'POST', cache: 'no-store',
      credentials: 'omit', redirect: 'error', signal,
      headers: {'Content-Type': 'application/json', Authorization: 'Bearer ' + who},
      body: JSON.stringify(body)});
    if (!res.ok) throw Object.assign(Error(), {status: res.status});
    return res;
  }

  function clear() {
    generation++;
    controller?.abort();
    displayedToken = '';
    el('toolbar').hidden = el('report').hidden = el('private').hidden = el('export').hidden = true;
    clearFeedback();
    for (const id of [...overview, ...Object.keys(meanUnits), 'endings', 'milestones']) el(id).replaceChildren();
  }

  function status(text, retry = false) {
    el('status').textContent = text;
    el('status').hidden = !text;
    el('retry').hidden = !retry;
  }

  function render(stats, author) {
    for (const key of overview) el(key).textContent = stats[key];
    for (const [group, labels] of [['endings', reasons], ['milestones', milestones]]) {
      const body = el(group);
      body.replaceChildren();
      for (const [key, label] of Object.entries(labels)) {
        const row = body.insertRow();
        const head = cell('th', label);
        head.scope = 'row';
        row.append(head);
        row.insertCell().textContent = stats[group][key];
        const percent = stats.percentages[key];
        row.insertCell().textContent = percent == null ? '—' : percent.toFixed(1) + '%';
      }
    }
    for (const [key, unit] of Object.entries(meanUnits)) {
      const mean = stats.averages[key];
      el(key).textContent = typeof mean === 'number' ? mean.toFixed(2) + ' ' + unit : mean ?? '—';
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
      }
      const stats = await (await post('stats', {range}, who, request.signal)).json();
      if (!active()) return;
      if (download && access.author) {
        const blob = await (await post('csv', {range}, who, request.signal)).blob();
        if (!active()) return;
        const url = URL.createObjectURL(blob);
        const link = document.createElement('a');
        link.href = url;
        link.download = 'Wake-统计汇总-' + range + '.csv';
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

  el('range').onchange = () => { clearFeedback(); load(); };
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
