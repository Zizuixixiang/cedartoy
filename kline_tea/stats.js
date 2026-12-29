'use strict';

(() => {
  if (location.pathname !== '/kline-tea/author-stats') return;
  const compatible = typeof installTeaCompatibility === 'function' && installTeaCompatibility();
  const preview = /* preview */ false;
  const el = id => document.getElementById(id);
  const token = () => localStorage.getItem('cedartoy_token') || '';
  const tabs = [...el('tabs').querySelectorAll('button')];
  const feedbackList = el('feedback-list');
  const drafts = new Map(); // Memory only. Discard on logout, revocation or submission.
  let view = 'play', controller, displayedToken = '', grants;
  let feedbackRequest, feedbackPage = 1, feedbackBusy = false;
  const today = new Date().toLocaleDateString('sv-SE',{timeZone:'Asia/Shanghai'});

  function cell(tag, text, className) {
    const node = document.createElement(tag);
    node.textContent = text;
    if (className) node.className = className;
    return node;
  }

  async function post(path, body, who, signal) {
    const res = await fetch('/kline-tea/author-stats/' + path, {method:'POST', cache:'no-store',
      credentials:'omit', redirect:'error', signal,
      headers:{'Content-Type':'application/json', Authorization:'Bearer ' + who},
      body:JSON.stringify(body)});
    if (!res.ok) throw Object.assign(Error(), {status:res.status});
    return res;
  }

  function status(message, retry = false) {
    el('status').textContent = message;
    el('status').hidden = !message;
    el('retry').hidden = !retry;
  }

  function clearFeedback() {
    feedbackRequest?.abort();
    feedbackRequest = null;
    feedbackPage = 1;
    feedbackBusy = false;
    drafts.clear();
    feedbackList.replaceChildren();
    el('feedback-status').textContent = el('feedback-page').textContent = '';
    el('feedback-pages').hidden = el('feedback-retry').hidden = true;
  }

  function clear() {
    controller?.abort();
    displayedToken = '';
    grants = null;
    view = 'play';
    el('tabs').hidden = el('toolbar').hidden = el('report').hidden = true;
    el('private').hidden = true;
    el('tables').replaceChildren();
    clearFeedback();
  }

  function denied(code) {
    clear();
    status(code === 401 ? '登录已失效，请回到 4399 重新登录。' : '当前账号无权查看，请重新核验。', true);
  }

  function stamp(seconds) {
    const date = new Date(seconds*1000);
    const text = date.toLocaleString('sv-SE', {timeZone:'Asia/Shanghai', year:'numeric', month:'2-digit',
      day:'2-digit', hour:'2-digit', minute:'2-digit', hourCycle:'h23'});
    return text.slice(0,4) === today.slice(0,4) ? text.slice(5) : text;
  }

  function feedbackRow(item) {
    const entry = document.createElement('details');
    const line = document.createElement('summary');
    const time = cell('time',stamp(item.updated),'note');
    time.dateTime = new Date(item.updated*1000).toISOString();
    const state = item.closed ? 'closed' : item.replies.length ? 'answered' : 'waiting';
    line.append(time,cell('span',item.status,state),cell('strong',item.body));
    line.setAttribute('aria-label',time.textContent + ' ' + item.status + ' ' + item.body.slice(0,60));
    entry.append(line,cell('p',item.body));
    for (const reply of item.replies) {
      const text = cell('p','','reply');
      text.append(cell('span',(preview ? '试玩总管答复 · ' : '作者答复 · ') + stamp(reply.sent),'note'),reply.body);
      entry.append(text);
    }
    if (item.closed) entry.append(cell('p','结单于 ' + stamp(item.closed),'note'));
    if (item.ref && grants.handle) {
      entry.append(editor(item));
      entry.open = drafts.has(item.ref);
    }
    return entry;
  }

  function editor(item) {
    const form = document.createElement('form');
    const actions = cell('div','','actions');
    const input = document.createElement('textarea');
    input.setAttribute('aria-label','回复玩家');
    input.placeholder = '回复玩家，最多 600 字';
    input.rows = 3;
    input.maxLength = 600;
    input.value = drafts.get(item.ref) || '';
    input.oninput = () => {
      if (input.value) drafts.set(item.ref,input.value);
      else drafts.delete(item.ref);
    };
    const send = cell('button','发送回复','send');
    const close = cell('button','结单');
    close.type = 'button';
    const msg = cell('p','','note');
    msg.setAttribute('role','status');
    if (item.can_reply) {
      form.append(input);
      actions.append(send);
    } else form.append(cell('p','历史意见无提交人记录，仅可结单。'));
    actions.append(close);
    form.append(actions,msg);
    let pending;
    async function save(action) {
      const who = token(), body = input.value.trim();
      if (feedbackBusy || close.disabled || !who || who !== displayedToken || !grants?.handle) return;
      if (action === 'reply' && !body) {
        msg.textContent = '请先写下回复。';
        return input.focus();
      }
      if (action === 'close' && !confirm(body ? '未发送的回复将被舍弃。确定结单？' : '结单后无法再回复，确定结单？')) return;
      const text = action === 'reply' ? body : undefined;
      if (!pending || pending.action !== action || pending.body !== text) {
        try {
          if (!compatible) throw Error();
          pending = {action,ref:item.ref,revision:item.revision,body:text,client_id:crypto.randomUUID()};
        } catch {
          msg.textContent = '浏览器无法生成安全请求编号，未提交。请更新浏览器后重试。';
          return;
        }
      }
      feedbackBusy = input.disabled = send.disabled = close.disabled = true;
      msg.textContent = '正在提交…';
      try {
        await post('feedback',pending,who,AbortSignal.timeout(15000));
        if (who !== token() || !form.isConnected) return;
        drafts.delete(item.ref);
        feedbackBusy = false;
        await loadFeedback(feedbackPage, action === 'reply' ? '回复已发送。' : '已结单。');
      } catch (err) {
        if (who !== token() || !form.isConnected) return;
        if (preview && err.status === 403) {
          // Drop stale editors immediately, then check whether reading is still allowed.
          clearFeedback();
          el('private').hidden = true;
          return load();
        }
        if ([401,403,404].includes(err.status)) return denied(err.status);
        msg.textContent = err.status === 400 ? '意见已变化或内容无效，请刷新核对。' : '未确认提交结果，可原样重试。';
        feedbackBusy = input.disabled = send.disabled = close.disabled = false;
        el('feedback-retry').hidden = false;
      }
    }
    form.onsubmit = e => {e.preventDefault(); save('reply');};
    close.onclick = () => save('close');
    return form;
  }

  async function loadFeedback(number, message = '') {
    const who = token();
    if (feedbackBusy || !who || who !== displayedToken || !grants?.feedback) return;
    feedbackRequest?.abort();
    const request = new AbortController();
    feedbackRequest = request;
    const active = () => feedbackRequest === request && token() === who && displayedToken === who;
    const timer = setTimeout(() => request.abort(), 15000);
    const paging = el('feedback-pages').contains(document.activeElement);
    el('feedback-prev').disabled = el('feedback-next').disabled = true;
    el('feedback-retry').hidden = true;
    el('feedback-status').textContent = '正在读取意见…';
    feedbackList.inert = true;
    try {
      const res = await post('feedback', {page:number}, who, request.signal);
      const {items, page, pages} = await res.json();
      if (!active()) return;
      feedbackList.replaceChildren(...items.map(feedbackRow));
      feedbackPage = page;
      el('feedback-page').textContent = '第 ' + page + ' / ' + pages + ' 页';
      el('feedback-prev').disabled = page <= 1;
      el('feedback-next').disabled = page >= pages;
      el('feedback-pages').hidden = pages <= 1;
      el('feedback-status').textContent = message || (items.length ? '' : '暂无意见。');
      if ((paging || message) && view === 'feedback') el('privacy').focus();
    } catch (err) {
      if (!active()) return;
      if ([401,403,404].includes(err.status)) return denied(err.status);
      el('feedback-status').textContent = message + '意见暂时无法读取，请重试。';
      el('feedback-retry').hidden = false;
    } finally {
      clearTimeout(timer);
      if (feedbackRequest === request) {
        feedbackRequest = null;
        feedbackList.inert = false;
      }
    }
  }

  function tableWithHead(columns, className) {
    const table = document.createElement('table');
    table.className = className;
    const header = table.createTHead().insertRow();
    for (const key of columns) {
      const th = cell('th',key);
      th.scope = 'col';
      header.append(th);
    }
    table.createTBody();
    return table;
  }

  function figure(row, value) {
    const td = row.insertCell();
    const pair = typeof value === 'string' && value.match(/^(\d+) \/ (\d+\.\d+%)$/);
    if (pair) td.append(pair[1],cell('span',pair[2],'return-rate'));
    else td.textContent = value ?? '—';
  }

  function dailyMobile({columns,rows}) {
    const table = tableWithHead(['日期','身份','活跃','首玩','次日','7日'],'compact');
    const singleYear = rows.every(r => r[0].slice(0,4) === rows[0][0].slice(0,4));
    for (const values of rows) {
      for (const pos of [1,5]) {
        const row = table.tBodies[0].insertRow();
        if (pos === 1) {
          const date = cell('th',singleYear ? values[0].slice(5) : values[0].replace('-', '\n'));
          date.rowSpan = 2;
          date.title = values[0];
          row.append(date);
        }
        row.append(cell('th',columns[pos]));
        for (const value of values.slice(pos,pos+4)) figure(row,value);
      }
    }
    return table;
  }

  function metric(list, label, value, full = false) {
    const group = cell('div','',full ? 'full' : '');
    group.append(cell('dt',label),cell('dd',value ?? '—',typeof value === 'string' ? 'masked' : ''));
    list.append(group);
  }

  function communicationMobile(rows, linked) {
    const list = cell('div','','commands');
    for (const [cmd,count,average,total,perRound] of rows) {
      const block = document.createElement('article');
      const fields = cell('dl','','command');
      metric(fields,'调用',count,!linked);
      if (linked) metric(fields,'局均',perRound);
      metric(fields,'平均字节',average);
      metric(fields,'累计字节',total);
      block.append(cell('h3',cmd),fields);
      list.append(block);
    }
    return list;
  }

  function render({tables}) {
    const calls = view === 'calls';
    const sections = (calls ? tables.slice(5) : tables.slice(0,5)).map((data,i) => {
      const {title,columns,rows,note,summary} = data;
      const panel = cell('section','','panel');
      const daily = !calls && !i;
      const linked = calls && 'rounds' in summary;
      const head = cell('div','','panel-head');
      head.append(cell('h2',calls ? title.replace('游戏通信 · ','') : title));
      if (daily && rows.length) {
        const firstYear = rows.at(-1)[0].slice(0,4), lastYear = rows[0][0].slice(0,4);
        const years = firstYear === lastYear ? firstYear : firstYear + '–' + lastYear;
        head.append(cell('span',years + ' 年 · 北京时间','note'));
      }
      if (!calls && i === 4) head.append(cell('span',note.split('。')[0],'note'));
      panel.append(head);
      if (calls && !i) head.append(cell('span','单人样本隐藏字节与均值','note'));
      if (calls) {
        const metrics = cell('dl','','metrics');
        metric(metrics,'有效调用',summary.calls);
        if (linked) {
          metric(metrics,'涉及局数',summary.rounds);
          metric(metrics,'局均调用',summary.per_round);
        }
        panel.append(metrics);
      }
      if (rows.length) {
        const visible = calls && !linked ? columns.slice(0,-1) : columns;
        const table = tableWithHead(visible, daily ? 'daily' : calls ? 'wide-calls' : '');
        for (const values of rows) {
          const row = table.tBodies[0].insertRow();
          const th = cell('th',values[0]);
          th.scope = 'row';
          row.append(th);
          for (const v of values.slice(1,visible.length)) figure(row,v);
        }
        if (daily) {
          const box = cell('div','','scroll');
          box.tabIndex = 0;
          box.setAttribute('role','region');
          box.setAttribute('aria-label',title);
          box.append(table,dailyMobile(data));
          panel.append(box);
        } else if (calls) {
          const box = cell('div','','calls');
          box.append(table,communicationMobile(rows,linked));
          panel.append(box);
        } else panel.append(table);
      } else panel.append(cell('p','所选时段暂无记录。','note'));
      const method = cell('details','','method');
      method.append(cell('summary','统计口径'),cell('p',note));
      panel.append(method);
      return panel;
    });
    el('tables').replaceChildren(...sections);
  }

  function filters() {
    const range = el('range').value, mode = el('mode').value;
    if (range !== 'custom') return {range,mode};
    const start_date = el('start').value, end_date = el('end').value;
    if (!start_date || !end_date || start_date > end_date) return null;
    return {range,mode,start_date,end_date};
  }

  function showView() {
    const book = view === 'feedback';
    el('tabs').hidden = !grants.stats;
    for (const button of tabs) {
      button.hidden = button.dataset.view === 'feedback' ? !grants.feedback : !grants.stats;
      button.setAttribute('aria-pressed',String(button.dataset.view === view));
    }
    el('report').hidden = false;
    el('toolbar').hidden = el('tables').hidden = book;
    el('mode-label').hidden = view !== 'calls';
    el('dates').hidden = el('range').value !== 'custom';
    el('private').hidden = !book;
    el('feedback-heading').hidden = grants.stats;
    el('privacy').textContent = preview && grants.handle
      ? '本作意见 · 北京时间 · 临时可回复、结单'
      : '仅本作主动提交的意见 · 北京时间' + (grants.handle ? '' : ' · 只读');
    const mode = el('mode').selectedOptions[0].textContent;
    el('scope').textContent = '游玩统计及通信（' + mode + '）';
    el('scope').append(cell('span','仅含所选时段汇总，不含意见'));
  }

  // Revalidate even while someone is writing. A view switch does not destroy
  // the editor or reset controls. Only this account can keep a draft.
  async function load({download = false, refresh = false} = {}) {
    const who = token();
    if (!who || displayedToken !== who) clear();
    if (!who) return status('请先在 4399 登录人类账号，再打开本页。');
    if (!window.AbortController || !window.fetch) return status('浏览器版本过低，请更新后重试。',true);
    controller?.abort();
    const request = new AbortController();
    controller = request;
    const active = () => controller === request && token() === who && !document.hidden;
    const timer = setTimeout(() => request.abort(), 15000);
    if (!displayedToken) status('正在核验权限…');
    el('export').disabled = true;
    try {
      const access = await (await post('access',{},who,request.signal)).json();
      if (!active()) return;
      if (!access.allowed || !(access.feedback || access.stats)) return denied(403);
      if (!access.feedback || grants?.handle !== access.handle) clearFeedback();
      if (!access.stats) {
        view = 'feedback';
        el('tables').replaceChildren();
      } else if (view === 'feedback' && !access.feedback) view = 'play';
      grants = access;
      displayedToken = who;
      showView();
      if (view === 'feedback') {
        status('');
        if (!feedbackRequest && !feedbackBusy && !feedbackList.querySelector('details[open]') &&
            (!refresh || !feedbackList.childElementCount || feedbackPage === 1)) await loadFeedback(feedbackPage);
        return;
      }
      const query = filters();
      if (!query) {
        el('tables').replaceChildren();
        return status('请检查日期，开始日期不能晚于结束日期。');
      }
      if (download) {
        const blob = await (await post('csv',query,who,request.signal)).blob();
        if (!active()) return;
        const url = URL.createObjectURL(blob);
        const link = document.createElement('a');
        link.href = url;
        link.download = 'K线茶话会-统计汇总-' + query.range + '-' + query.mode + '.csv';
        link.click();
        setTimeout(() => URL.revokeObjectURL(url),1000);
      } else if (!(refresh && (el('tables').contains(document.activeElement) ||
                               el('tables').querySelector('details[open]')))) {
        const data = await (await post('stats',query,who,request.signal)).json();
        if (!active()) return;
        render(data);
      }
      el('export').disabled = false;
      status('');
    } catch (err) {
      if (!active()) return;
      if ([401,403,404].includes(err.status)) return denied(err.status);
      if (!download) el('tables').replaceChildren();
      status(download ? '导出失败，请重试。' : '暂时无法读取，请重试。',true);
      el('export').disabled = !download;
    } finally {
      clearTimeout(timer);
      if (controller === request) controller = null;
    }
  }

  function update() {
    el('tables').replaceChildren();
    el('private').hidden = true;
    el('dates').hidden = el('range').value !== 'custom';
    status('正在读取…');
    load();
  }
  for (const button of tabs) button.onclick = () => {
    if (view === button.dataset.view) return;
    view = button.dataset.view;
    el('toolbar').hidden = true;
    update();
  };
  for (const id of ['start','end']) el(id).value = today;
  for (const id of ['range','mode','start','end']) el(id).onchange = update;
  el('feedback-prev').onclick = () => loadFeedback(feedbackPage - 1);
  el('feedback-next').onclick = () => loadFeedback(feedbackPage + 1);
  el('feedback-retry').onclick = () => loadFeedback(feedbackPage);
  el('export').onclick = () => load({download:true});
  el('retry').onclick = () => load();
  window.addEventListener('storage', e => {
    if (e.key === null || e.key === 'cedartoy_token') load();
  });
  window.addEventListener('pagehide', clear);
  window.addEventListener('pageshow', e => { if (e.persisted) load(); });
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) {
      controller?.abort();
      el('report').hidden = el('toolbar').hidden = el('tabs').hidden = true;
    } else load();
  });
  setInterval(() => {
    if (!document.hidden && !controller && displayedToken) load({refresh:true});
  },60000);
  load();
})();
