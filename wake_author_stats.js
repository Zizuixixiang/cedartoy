'use strict';

// Both entry points use the catalog feedback dialog shell and the same Wake rows.
function createWakeFeedback(token, canRead, onDenied) {
  const el = part => document.getElementById('candleFeedback' + part);
  const modal = el('Modal'), list = el('Content');
  const style = document.createElement('style');
  style.textContent = `
    #candleFeedbackModal.wake-feedback { place-items: center; padding: 18px; }
    body:has(.wake-feedback.show) { overflow: hidden; }
    .wake-feedback .modal-title { color: #925663; }
    .wake-feedback .modal-box { min-width: 0; }
    .wake-feedback .candle-feedback-line {
      display: grid; grid-template-columns: auto minmax(0, 1fr) auto;
      grid-template-areas: "time title status";
    }
    .wake-feedback time { grid-area: time; }
    .wake-feedback .ending-title {
      grid-area: title; white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
      border-inline-start: 1px solid #beb1d1; padding-inline-start: 6px;
    }
    .wake-feedback details[open] .candle-feedback-line {
      grid-template-areas: "time . status" "title title title";
    }
    .wake-feedback details[open] .ending-title {
      white-space: pre-wrap; overflow-wrap: anywhere; border: 0; padding: 0;
    }
    .wake-feedback .feedback-status { grid-area: status; white-space: nowrap; }
  `;
  document.head.append(style);
  let session, request, page, previousTitle, opener;

  function close() {
    if (!session) return;
    session.abort();
    session = null;
    request?.abort();
    request = null;
    modal.classList.remove('show', 'wake-feedback');
    list.replaceChildren();
    list.removeAttribute('aria-busy');
    list.removeAttribute('tabindex');
    el('Msg').textContent = '';
    el('Retry').hidden = true;
    el('Prev').disabled = el('Next').disabled = true;
    el('Page').textContent = '第 1 / 1 页';
    el('Title').textContent = previousTitle;
    opener?.focus({preventScroll: true});
    opener = null;
  }

  function row(item) {
    const entry = document.createElement('details');
    entry.className = 'candle-feedback-row';
    const line = document.createElement('summary');
    line.className = 'candle-feedback-line';
    const time = document.createElement('time');
    if (Number.isFinite(item.updated)) {
      const date = new Date(item.updated * 1000);
      time.dateTime = date.toISOString();
      time.textContent = date.toLocaleString('sv-SE', {year: 'numeric', month: '2-digit', day: '2-digit',
        hour: '2-digit', minute: '2-digit', hour12: false});
    } else {
      time.textContent = '—';
    }
    const title = document.createElement('strong');
    title.className = 'ending-title';
    title.textContent = item.title || '留白';
    const status = document.createElement('span');
    status.className = 'feedback-status';
    const hasComment = Boolean(item.comment?.trim());
    status.textContent = hasComment ? '有留言 ' : '未留言';
    if (hasComment) {
      const view = document.createElement('u');
      view.textContent = '查看';
      status.append(view);
    }
    line.append(time, title, status);
    entry.append(line);
    if (hasComment) {
      const body = document.createElement('p');
      body.textContent = item.comment;
      entry.append(body);
    }
    return entry;
  }

  function open(range) {
    if (!canRead() || !token() || document.hidden) return;
    close();
    const who = token();
    session = new AbortController();
    const events = {signal: session.signal};
    opener = document.activeElement;
    previousTitle = el('Title').textContent;
    el('Title').textContent = '《Wake》· 反馈';
    modal.classList.add('show', 'wake-feedback');
    list.tabIndex = -1;
    el('Close').focus();

    async function load(number) {
      request?.abort();
      const controller = new AbortController();
      request = controller;
      const timer = setTimeout(() => controller.abort(), 15000);
      const current = () => request === controller && canRead() && token() === who && !document.hidden;
      if ([el('Prev'), el('Next'), el('Retry')].includes(document.activeElement)) list.focus({preventScroll: true});
      page = number;
      list.replaceChildren();
      list.setAttribute('aria-busy', 'true');
      el('Prev').disabled = el('Next').disabled = true;
      el('Retry').hidden = true;
      el('Page').textContent = '—';
      el('Msg').textContent = '正在读取反馈…';
      try {
        const res = await fetch('/wake/author-stats/feedback', {method: 'POST', cache: 'no-store',
          credentials: 'omit', redirect: 'error', signal: controller.signal,
          headers: {'Content-Type': 'application/json', Authorization: 'Bearer ' + who},
          body: JSON.stringify({range, page: number})});
        if (!current()) return;
        if (res.status === 401 || res.status === 403) {
          close();
          onDenied();
          return;
        }
        if (!res.ok) throw Error();
        const data = await res.json();
        if (!current()) return;
        list.replaceChildren(...data.items.map(row));
        list.scrollTop = 0;
        page = data.page;
        el('Page').textContent = '第 ' + page + ' / ' + data.pages + ' 页';
        el('Prev').disabled = page <= 1;
        el('Next').disabled = page >= data.pages;
        el('Msg').textContent = data.items.length ? '' : '所选时段暂无结局反馈。';
      } catch {
        if (!current()) return;
        el('Msg').textContent = '反馈暂时无法读取，请重试。';
        el('Retry').hidden = false;
      } finally {
        clearTimeout(timer);
        if (request === controller) {
          request = null;
          list.removeAttribute('aria-busy');
        }
      }
    }

    el('Prev').addEventListener('click', () => load(page - 1), events);
    el('Next').addEventListener('click', () => load(page + 1), events);
    el('Retry').addEventListener('click', () => load(page), events);
    modal.addEventListener('keydown', event => {
      if (event.key === 'Escape') {
        event.stopPropagation();
        close();
      } else if (event.key === 'Tab') {
        const controls = [...modal.querySelectorAll('button:enabled, summary')].filter(node => !node.hidden);
        const first = controls[0], last = controls[controls.length - 1];
        if (event.shiftKey && document.activeElement === first || !event.shiftKey && document.activeElement === last) {
          event.preventDefault();
          (event.shiftKey ? last : first).focus();
        }
      }
    }, events);
    load(1);
  }
  return {open, close, get opened() { return Boolean(session); }};
}

(() => {
  if (location.pathname !== '/wake/author-stats') return;
  const el = id => document.getElementById(id);
  const token = () => localStorage.getItem('cedartoy_token') || '';
  let generation = 0, controller, displayedToken = '';
  const reasons = {last: '正常结束', off: '主动关闭', bankrupt: '余额耗尽'};

  const reader = createWakeFeedback(token, () => displayedToken === token() && !el('private').hidden,
    () => { clear(); load(); });

  function clear() {
    generation++;
    controller?.abort();
    displayedToken = '';
    el('toolbar').hidden = el('report').hidden = el('private').hidden = el('export').hidden = true;
    reader.close();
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
    async function post(path, body) {
      const res = await fetch('/wake/author-stats/' + path, {method: 'POST',
        headers: {'Content-Type': 'application/json', Authorization: 'Bearer ' + who},
        body: JSON.stringify(body), signal: request.signal, cache: 'no-store', credentials: 'omit', redirect: 'error'});
      if (!res.ok) throw Object.assign(Error(), {status: res.status});
      return res;
    }
    if (!displayedToken) status('正在读取统计…');
    el('report').setAttribute('aria-busy', 'true');
    el('export').disabled = true;
    try {
      const access = await (await post('access', {})).json();
      if (!active()) return;
      if (!access.allowed) throw Object.assign(Error(), {status: 403});
      if (!access.author) {
        el('private').hidden = el('export').hidden = true;
        reader.close();
      }
      const stats = await (await post('stats', {range})).json();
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
      render(stats, access.author);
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

  el('range').onchange = () => { reader.close(); load(); };
  el('private').onclick = () => reader.open(el('range').value);
  el('candleFeedbackClose').onclick = reader.close;
  el('candleFeedbackModal').onclick = event => {
    if (event.target === el('candleFeedbackModal')) reader.close();
  };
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
