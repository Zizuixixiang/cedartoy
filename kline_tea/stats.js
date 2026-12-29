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
    closeDefinition();
    el('export').hidden = el('tabs').hidden = el('toolbar').hidden = el('report').hidden = true;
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

  const tools = {
    player_profiles:'查档案', game_start:'开局', game_state:'查盘面', game_move:'落子',
    game_wait:'等待', game_chat:'对局聊天', game_mark:'标记', game_review:'复盘',
    tea_scene:'查工具', tea_training:'成绩单', tea_notes:'笔记', tea_gallery:'图鉴',
    tea_marker_style:'装扮与分享', tea_social:'茶友动态', tea_board:'闲话',
    'tea_board.feedback':'提交意见', game_notifications:'通知', tea_guide:'玩法说明',
    tea_credits:'来源鸣谢'
  };

  const definitions = {
    新增人数:'历史上首次游玩发生在所选日期内的账号数。',
    次日回访率:'期内活跃后，恰好在次日再次活跃的账号占比。',
    第7日回访率:'期内活跃后，恰好在第 7 天再次活跃的账号占比。',
    对局完成率:'所选日期内开局并在期内完成的对局数，除以同期开局数。',
    使用率:'期内使用过该功能的去重账号数，除以同期活跃账号数。',
    已走天数:'期内满 7 天未推进且至今未续玩的对局，双人按共同进度计算。',
    每局调用次数:'只计能确认对局的调用。各工具统一除以筛选范围内的去重局数。'
  };
  const observation = '观察日可超出结束日期，须已完整结束。每个账号只计一次，任一次命中即算回访。';
  let opened;
  function closeDefinition() {
    if (!opened) return;
    opened.button.setAttribute('aria-expanded','false');
    opened.button.removeAttribute('aria-describedby');
    opened.tip.remove();
    opened = null;
  }

  function headerLabel(label) {
    const split = {活跃人数:2,新增人数:2,次日回访率:2,第7日回访率:3}[label];
    const text = cell('span',label,'term');
    if (split) text.replaceChildren(cell('span',label.slice(0,split)),cell('span',label.slice(split)));
    if (!Object.hasOwn(definitions,label)) return text;
    const button = cell('button','','definition');
    button.type = 'button';
    button.append(text);
    button.setAttribute('aria-label',label + '说明');
    button.setAttribute('aria-expanded','false');
    button.onclick = () => {
      const wasOpen = opened?.button === button;
      closeDefinition();
      if (wasOpen) return;
      const note = definitions[label] + (label.endsWith('回访率') ? observation : '');
      const tip = cell('div',note,'tip');
      tip.id = 'metric-help';
      tip.setAttribute('role','tooltip');
      button.setAttribute('aria-describedby',tip.id);
      const panel = button.closest('.panel');
      panel.append(tip);
      const box = button.getBoundingClientRect(), parent = panel.getBoundingClientRect();
      const left = box.left - parent.left + (box.width - tip.offsetWidth) / 2;
      tip.style.left = Math.max(8,Math.min(left,panel.clientWidth - tip.offsetWidth - 8)) + 'px';
      const above = box.bottom + tip.offsetHeight + 8 > innerHeight && box.top > tip.offsetHeight + 8;
      tip.style.top = ((above ? box.top - tip.offsetHeight - 4 : box.bottom + 4) - parent.top) + 'px';
      button.setAttribute('aria-expanded','true');
      opened = {button,tip};
    };
    return button;
  }
  document.addEventListener('click',event => {
    if (opened && !opened.button.contains(event.target) && !opened.tip.contains(event.target)) closeDefinition();
  });
  document.addEventListener('keydown',event => {
    if (opened && (event.key === 'Escape' || event.key === 'Tab')) closeDefinition();
  });
  window.addEventListener('resize',closeDefinition);

  function panel(title, columns, rows, style, totalIndex = -1) {
    const section = cell('section','','panel ' + style);
    section.append(cell('h2',title));
    if (!rows.length) {
      section.append(cell('p','暂无符合条件的对局。','note'));
      return section;
    }
    const table = cell('table','');
    table.setAttribute('aria-label',title);
    const head = table.createTHead().insertRow();
    for (const label of columns) {
      const th = cell('th','');
      th.scope = 'col';
      th.append(headerLabel(label));
      head.append(th);
    }
    const body = table.createTBody();
    rows.forEach((values,index) => {
      const row = body.insertRow();
      if (index === totalIndex) row.className = 'total';
      values.forEach((value,i) => {
        const key = i === 0 && style !== 'rounds';
        const item = cell(key ? 'th' : 'td',value ?? '—');
        if (key) item.scope = 'row';
        if (style === 'calls') {
          if (key && Object.hasOwn(tools,value)) {
            item.replaceChildren(tools[value],cell('span',value,'note'));
          } else if (!key) {
            const label = cell('span','','mobile-label');
            label.append(index === 0 ? headerLabel(columns[i]) : columns[i]);
            item.prepend(label);
          }
        }
        row.append(item);
      });
    });
    section.append(table);
    return section;
  }

  function playPanels({summary:s,tables}) {
    const [,modes,lengths,stalled,features] = tables;
    const people = [['人类',s.human],['小机',s.ai],['合计',s]].map(([name,counts]) =>
      [name,counts.active,counts.first,counts.next_day.rate,counts.day7.rate]);
    const sections = [
      panel('玩家统计',['身份','活跃人数','新增人数','次日回访率','第7日回访率'],people,'players',2),
      panel('对局统计',['开局数','完局数','对局完成率'],[[s.started,s.done,s.completion]],'rounds')
    ];
    for (const data of [modes,lengths]) {
      const rows = data.rows.filter(row => row[1]);
      if (rows.length) sections.push(panel(data.title,data.columns,rows,'distribution'));
    }
    sections.push(panel(stalled.title,stalled.columns,stalled.rows,'stalled'),
                  panel(features.title,features.columns,features.rows,'features'));
    return sections;
  }

  function callPanels({communication:c,tables}) {
    const data = tables[5];
    const rows = data.rows.map(([cmd,count,average,size,perRound]) =>
      [cmd,count,data.rounds_by_tool[cmd],perRound,average,size]);
    rows.unshift(['合计',c.calls,c.rounds,c.per_round,c.bytes_per_call,c.bytes]);
    return [panel(data.title,['工具','调用次数','涉及局数','每局调用次数','每次返回字节','累计返回字节'],rows,'calls',0)];
  }

  function render(data) {
    closeDefinition();
    const panels = view === 'calls' ? callPanels(data) : playPanels(data);
    const note = (view === 'calls' ? '返回文本按 UTF-8 计。' : '') + data.missing;
    el('tables').replaceChildren(...panels,cell('p',note,'note'));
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
    el('export').hidden = el('toolbar').hidden = el('tables').hidden = book;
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
        closeDefinition();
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
      } else if (!refresh || !(opened || el('tables').contains(document.activeElement))) {
        const data = await (await post('stats',query,who,request.signal)).json();
        if (!active()) return;
        render(data);
      }
      el('export').disabled = false;
      status('');
    } catch (err) {
      if (!active()) return;
      if ([401,403,404].includes(err.status)) return denied(err.status);
      if (!download) {
        closeDefinition();
        el('tables').replaceChildren();
      }
      status(download ? '导出失败，请重试。' : '暂时无法读取，请重试。',true);
      el('export').disabled = !download;
    } finally {
      clearTimeout(timer);
      if (controller === request) controller = null;
    }
  }

  function update() {
    closeDefinition();
    el('tables').replaceChildren();
    el('private').hidden = true;
    status('正在读取…');
    load();
  }
  for (const button of tabs) button.onclick = () => {
    if (view === button.dataset.view) return;
    view = button.dataset.view;
    el('export').hidden = view === 'feedback';
    el('mode-label').hidden = view !== 'calls';
    el('toolbar').hidden = view === 'feedback';
    update();
  };
  // Date inputs use UTC midnight for valueAsNumber, independent of the browser's zone.
  el('end').value = today;
  el('start').valueAsNumber = el('end').valueAsNumber - 6 * 86400000;
  function dateChanged(event) {
    const valid = filters();
    if (valid && event.type === 'change') return update();
    closeDefinition();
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
      closeDefinition();
      el('export').hidden = el('report').hidden = el('toolbar').hidden = el('tabs').hidden = true;
    } else load();
  });
  setInterval(() => {
    if (!document.hidden && !controller && displayedToken) load({refresh:true});
  },60000);
  load();
})();
