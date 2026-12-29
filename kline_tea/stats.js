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
  const invalidDates = '请检查日期，需填全且开始日不能晚于结束日。';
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

  function metric(list, label, value, detail) {
    const group = document.createElement('div');
    const number = cell('dd',value ?? '—');
    if (detail) number.append(cell('span',detail,'note'));
    group.append(cell('dt',label),number);
    list.append(group);
  }

  const tools = {
    player_profiles:'查档案', game_start:'开局', game_state:'查盘面', game_move:'落子',
    game_wait:'等待', game_chat:'对局聊天', game_mark:'标记', game_review:'复盘',
    tea_scene:'查工具', tea_training:'成绩单', tea_notes:'笔记', tea_gallery:'图鉴',
    tea_marker_style:'装扮与分享', tea_social:'茶友动态', tea_board:'闲话',
    'tea_board.feedback':'提交意见', game_notifications:'通知', tea_guide:'玩法说明',
    tea_credits:'来源鸣谢', 'web.new':'开局', 'web.restart':'重开', 'web.move':'落子',
    'web.change-mode':'换玩法', 'web.change-length':'换局长', 'web.observe':'围观',
    'web.review':'复盘', 'web.training':'成绩单', 'web.gallery':'图鉴', 'web.notes':'笔记',
    'web.tea-social':'茶友动态', 'web.round-chat':'对局聊天', 'web.review-thread':'复盘讨论',
    'web.feedback':'提交意见', 'web.tea-notes':'茶间笔记', 'web.human-card-color':'卡片配色'
  };

  function commandName(tag, cmd) {
    const name = Object.hasOwn(tools,cmd) ? tools[cmd] : '';
    const source = cmd.startsWith('web.') ? '网页' : '小机';
    const node = cell(tag,source + ' · ' + (name || cmd));
    if (name) node.append(cell('span',cmd,'note'));
    return node;
  }

  function communicationMobile({rows,columns}, linked) {
    const list = cell('div','','commands');
    for (const row of rows) {
      const block = document.createElement('article');
      const fields = cell('dl','','command');
      for (const i of linked ? [1,4,2,3] : [1,2,3]) metric(fields,columns[i],row[i]);
      block.append(commandName('h3',row[0]),fields);
      list.append(block);
    }
    return list;
  }

  function makeTable({columns,rows}, style = '') {
    const table = tableWithHead(columns,style);
    for (const values of rows) {
      const row = table.tBodies[0].insertRow();
      const th = style === 'wide-calls' ? commandName('th',values[0]) : cell('th',values[0]);
      th.scope = 'row';
      row.append(th);
      for (const v of values.slice(1)) figure(row,v);
    }
    return table;
  }

  function dailyDetails(data) {
    const details = cell('details','','breakdown daily-details');
    details.append(cell('summary',data.title));
    details.addEventListener('toggle',() => {
      if (!details.open || details.querySelector('.scroll')) return;
      const box = cell('div','','scroll');
      box.tabIndex = 0;
      box.setAttribute('role','region');
      box.setAttribute('aria-label',data.title);
      box.append(makeTable(data,'daily'),dailyMobile(data));
      details.append(box);
    });
    return details;
  }

  function emptyPanel(message) {
    const panel = cell('section','','panel');
    panel.append(cell('h2','时段汇总'),cell('p',message,'note'));
    return [panel];
  }

  function playPanels({summary:s,tables,missing}) {
    const [daily,modes,lengths,stalled,features] = tables;
    if (!s.active && !s.started && !stalled.rows.length) return emptyPanel('所选时段暂无游玩记录。');
    const panel = cell('section','','panel');
    const people = cell('dl','','metrics people');
    for (const [key,label] of [['active','活跃'],['first','首玩']]) {
      metric(people,label,s[key],'人类 ' + s.human[key] + ' · 小机 ' + s.ai[key]);
    }
    const rounds = cell('dl','','metrics');
    metric(rounds,'开局',s.started);
    metric(rounds,'完局',s.done);
    metric(rounds,'完成率',s.completion);
    const visits = cell('dl','','metrics visits');
    for (const [label,item] of [['次日回访',s.next_day],['7 日回访',s.day7]]) {
      metric(visits,label,item.rate,item.rate ? item.returned + ' / ' + item.eligible + ' 人' : '');
    }
    const overview = cell('div','','overview');
    overview.append(people,rounds,visits);
    panel.append(cell('h2','时段汇总'),overview,cell('p',s.note,'note'),cell('p',missing,'note'));
    if (s.active) panel.append(dailyDetails(daily));
    const panels = [panel];
    for (const data of [modes,lengths,stalled,features]) {
      const rows = data === stalled ? data.rows : data.rows.filter(row => row[1]);
      if (!rows.length) continue;
      const section = cell('section','','panel');
      const head = cell('div','','panel-head');
      head.append(cell('h2',data.title));
      if (data === stalled || data === features) head.append(cell('span',data.note,'note'));
      section.append(head,makeTable({...data,rows}));
      panels.push(section);
    }
    return panels;
  }

  function commandList(data, linked) {
    const box = cell('div','','calls');
    const {columns,rows} = data;
    const visible = linked ? data : {columns:columns.slice(0,-1),rows:rows.map(row => row.slice(0,-1))};
    box.append(makeTable(visible,'wide-calls'),communicationMobile(data,linked));
    return box;
  }

  function callPanels({communication:c,tables,mode,missing}) {
    if (!c.calls) return emptyPanel('所选日期暂无调用。');
    const panel = cell('section','','panel');
    const counts = cell('dl','','metrics');
    metric(counts,'总调用次数',c.calls);
    metric(counts,'网页请求',c.web);
    metric(counts,'小机工具',c.tools);
    panel.append(cell('h2','通信汇总'),counts,cell('p','按 UTF-8 计。' + missing,'note'));

    const [game,other] = tables.slice(5);
    if (mode === 'all' && c.unlinked) {
      const details = cell('details','','breakdown other-calls');
      details.append(cell('summary',other.title.replace('游戏通信 · ','') + ' · ' + c.unlinked + ' 次'),cell('p',other.note,'note'));
      details.addEventListener('toggle',() => {
        if (details.open && !details.querySelector('.calls')) details.append(commandList(other,false));
      });
      panel.append(details);
    }
    if (!c.linked) return [panel];
    const section = cell('section','','panel');
    const metrics = cell('dl','','metrics');
    if (mode === 'all') metric(metrics,'玩法调用次数',c.linked);
    else if (c.addressed < c.calls) metric(metrics,'涉及对局的调用',c.addressed);
    metric(metrics,'涉及局数',c.rounds);
    metric(metrics,'每局调用次数',c.per_round);
    const note = mode === 'all' && c.rounds && c.addressed < c.linked
      ? '其中 ' + c.addressed + ' 次涉及对局，按去重局数计算。' : game.note;
    section.append(cell('h2',game.title.replace('游戏通信 · ','')),metrics,cell('p',note,'note'),commandList(game,true));
    return [panel,section];
  }

  function render(data) {
    el('tables').replaceChildren(...(view === 'calls' ? callPanels(data) : playPanels(data)));
  }

  function filters() {
    const start = el('start'), end = el('end');
    if (!start.validity.valid || !end.validity.valid || start.value > end.value) return null;
    return {range:'custom',mode:el('mode').value,start_date:start.value,end_date:end.value};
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
    el('private').hidden = !book;
    el('feedback-heading').hidden = grants.stats;
    el('privacy').textContent = preview && grants.handle
      ? '本作意见 · 北京时间 · 临时可回复、结单'
      : '仅本作主动提交的意见 · 北京时间' + (grants.handle ? '' : ' · 只读');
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
        return status(invalidDates);
      }
      if (download) {
        const blob = await (await post('csv',query,who,request.signal)).blob();
        if (!active()) return;
        const url = URL.createObjectURL(blob);
        const link = document.createElement('a');
        link.href = url;
        link.download = 'K线茶话会-' + query.start_date + '-' + query.end_date + '-' + query.mode + '.csv';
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
    status('正在读取…');
    load();
  }
  for (const button of tabs) button.onclick = () => {
    if (view === button.dataset.view) return;
    view = button.dataset.view;
    el('toolbar').hidden = true;
    update();
  };
  // Date inputs use UTC midnight for valueAsNumber, independent of the browser's zone.
  el('end').value = today;
  el('start').valueAsNumber = el('end').valueAsNumber - 6 * 86400000;
  function dateChanged(event) {
    const valid = filters();
    if (valid && event.type === 'change') return update();
    // Clear stale results while typing, including when a date is incomplete.
    controller?.abort();
    controller = null;
    el('export').disabled = true;
    el('tables').replaceChildren();
    status(valid ? '' : invalidDates);
  }
  for (const input of [el('start'),el('end')]) {
    input.oninput = input.onchange = dateChanged;
  }
  el('mode').onchange = update;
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
