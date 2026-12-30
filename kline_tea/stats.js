'use strict';

(() => {
  if (location.pathname !== '/kline-tea/author-stats') return;
  const compatible = typeof installTeaCompatibility === 'function' && installTeaCompatibility();
  const preview = /* preview */ false;
  const el = id => document.getElementById(id);
  const token = () => localStorage.getItem('cedartoy_token') || '';
  const tabs = [...el('tabs').querySelectorAll('button')];
  const feedbackList = el('feedback-list');
  const feedbackFilters = [...el('feedback-filters').querySelectorAll('button')];
  let feedbackFilter = 'all';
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

  function setFeedbackFilter(value) {
    feedbackFilter = value;
    for (const button of feedbackFilters) {
      button.setAttribute('aria-pressed',String(button.dataset.status === value));
      button.disabled = feedbackBusy;
    }
  }

  function clearFeedback() {
    feedbackRequest?.abort();
    feedbackRequest = null;
    feedbackList.inert = false;
    feedbackPage = 1;
    feedbackBusy = false;
    setFeedbackFilter('all');
    drafts.clear();
    feedbackList.replaceChildren();
    el('feedback-status').textContent = el('feedback-page').textContent = '';
    el('feedback-pages').hidden = el('feedback-retry').hidden = true;
  }

  function clear() {
    controller?.abort();
    controller = null;
    displayedToken = '';
    grants = null;
    view = 'play';
    resetTrend();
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
    const state = item.closed != null ? 'closed' : item.replies.length ? 'answered' : 'waiting';
    line.append(time,cell('span',item.status,state),cell('strong',item.body));
    line.setAttribute('aria-label',time.textContent + ' ' + item.status + ' ' + item.body.slice(0,60));
    entry.append(line,cell('p',item.body));
    for (const reply of item.replies) {
      const text = cell('p','','reply');
      text.append(cell('span','回复 · ' + stamp(reply.sent),'note'),reply.body);
      entry.append(text);
    }
    if (item.closed != null) entry.append(cell('p','结单于 ' + stamp(item.closed),'note'));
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
      if (feedbackBusy || feedbackRequest || close.disabled || !who || who !== displayedToken || !grants?.handle) return;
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
      setFeedbackFilter(feedbackFilter);
      msg.textContent = '正在提交…';
      try {
        await post('feedback',pending,who,AbortSignal.timeout(15000));
        if (who !== token() || !form.isConnected) return;
        drafts.delete(item.ref);
        feedbackBusy = false;
        setFeedbackFilter(feedbackFilter);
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
        setFeedbackFilter(feedbackFilter);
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
    // A periodic refresh keeps the same list in place. Discard obsolete
    // editors immediately after a mutation or filter change, retaining drafts.
    feedbackPage = number;
    if (message || feedbackList.dataset.status !== feedbackFilter) {
      feedbackList.replaceChildren();
      el('feedback-pages').hidden = true;
    }
    feedbackList.inert = true;
    try {
      const res = await post('feedback', {page:number,status:feedbackFilter}, who, request.signal);
      const {items, page, pages} = await res.json();
      if (!active()) return;
      feedbackList.dataset.status = feedbackFilter;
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
      feedbackList.replaceChildren();
      el('feedback-pages').hidden = true;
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
    if (event.key === 'Escape') dismissPoint?.();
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

  const trend = el('trend');
  const metrics = {
    play:{active:'每日活跃人数',first:'新增人数',started:'开局数',done:'完局数',completion:'对局完成率'},
    calls:{calls:'MCP 调用次数',bytes:'累计返回字节',bytes_per_call:'每次平均返回字节'}
  };
  const trendState = {play:{metric:'active', open:false}, calls:{metric:'calls', open:false}};
  let trendRequest, resizeChart, dismissPoint;

  function stopTrend() {
    trendRequest?.abort();
    trendRequest = null;
    window.removeEventListener('resize',resizeChart);
    resizeChart = dismissPoint = null;
    el('legend').replaceChildren();
    el('chart').replaceChildren();
  }

  function hideTrend() {
    stopTrend();
    trend.hidden = true;
  }

  function resetTrend() {
    hideTrend();
    trend.open = false;
    delete el('metric').dataset.view;
    el('metric').replaceChildren();
    for (const key of Object.keys(metrics)) {
      trendState[key] = {metric:Object.keys(metrics[key])[0], open:false};
    }
  }

  function showTrend() {
    trend.hidden = false;
    const state = trendState[view];
    if (trend.open !== state.open) trend.open = state.open;
    else if (trend.open) loadTrend();
  }

  trend.ontoggle = () => {
    if (trend.hidden) return;
    trendState[view].open = trend.open;
    if (trend.open) loadTrend();
    else stopTrend();
  };

  async function loadTrend() {
    stopTrend();
    const who = token(), query = filters(), state = trendState[view];
    if (!state || !query || !grants?.stats || who !== displayedToken || trend.hidden || !trend.open) return;
    if (el('metric').dataset.view !== view) {
      const select = cell('select','');
      select.setAttribute('aria-label','趋势指标');
      for (const [key,label] of Object.entries(metrics[view])) select.add(new Option(label,key));
      select.onchange = () => {
        state.metric = select.value;
        loadTrend();
      };
      el('metric').dataset.view = view;
      el('metric').replaceChildren(select);
    }
    el('metric').firstChild.value = state.metric;
    const chart = el('chart');
    const message = cell('p','正在读取趋势…','note');
    message.setAttribute('role','status');
    chart.append(message);
    const request = new AbortController();
    trendRequest = request;
    const active = () => trendRequest === request && who === token() && who === displayedToken;
    const timer = setTimeout(() => request.abort(),15000);
    try {
      const res = await post('stats',{...query,trend:state.metric},who,request.signal);
      const data = await res.json();
      if (active()) drawTrend(data,metrics[view][state.metric]);
    } catch (err) {
      if (!active()) return;
      if ([401,403,404].includes(err.status)) return denied(err.status);
      if (err.status === 400) {
        message.textContent = '按日趋势最多 366 天，请缩短日期范围。';
      } else {
        message.textContent = '趋势暂时无法读取。';
        const retry = cell('button','重试');
        retry.onclick = loadTrend;
        chart.append(retry);
      }
    } finally {
      clearTimeout(timer);
      if (trendRequest === request) trendRequest = null;
    }
  }

  function drawTrend({trend:metric,start_date,series}, label) {
    const lines = Object.entries(series).map(([key,values],i) => ({
      name:({human:'人类',ai:'小机'})[key] || label, values, color:i ? '#985115' : '#205a50'
    }));
    const count = lines[0].values.length;
    const dateAt = i => new Date(Date.parse(start_date) + i*86400000).toISOString().slice(0,10);
    const percent = metric === 'completion';
    const amounts = lines.flatMap(line => line.values).filter(v => v != null).map(parseFloat);
    const max = percent ? 100 : Math.max(1,Math.ceil(Math.max(...amounts)));
    const chart = el('chart');
    const plot = cell('div','');
    plot.setAttribute('role','slider');
    plot.setAttribute('aria-label',label + '，按左右键逐日查看');
    plot.setAttribute('aria-valuemin','1');
    plot.setAttribute('aria-valuemax',count);
    plot.tabIndex = 0;
    const tip = cell('div','','tip');
    tip.hidden = true;
    tip.setAttribute('aria-hidden','true');
    chart.replaceChildren(plot,tip);
    if (lines.length > 1 || count === 1) {
      el('legend').replaceChildren(...lines.map(line =>
        cell('span',line.name + (count === 1 ? ' ' + (line.values[0] ?? '—') : ''))));
    }

    const svg = document.createElementNS('http://www.w3.org/2000/svg','svg');
    svg.setAttribute('aria-hidden','true');
    plot.append(svg);
    function shape(tag, attrs, text) {
      const node = document.createElementNS(svg.namespaceURI,tag);
      for (const [key,value] of Object.entries(attrs)) node.setAttribute(key,value);
      if (text != null) node.textContent = text;
      svg.append(node);
      return node;
    }
    let index = 0, left, width, cursor;
    const x = i => left + width * (count > 1 ? i/(count-1) : 0.5);
    const y = value => 152 - 136 * parseFloat(value)/max;
    function point(i, show = true) {
      index = Math.max(0,Math.min(count-1,i));
      const detail = lines.map(line => line.name + ' ' + (line.values[index] ?? '—')).join(' · ');
      tip.textContent = dateAt(index) + '\n' + detail;
      plot.setAttribute('aria-valuenow',index+1);
      plot.setAttribute('aria-valuetext',tip.textContent);
      cursor.setAttribute('x1',x(index));
      cursor.setAttribute('x2',x(index));
      cursor.style.visibility = show ? 'visible' : 'hidden';
      tip.hidden = !show;
      const pos = x(index) + 10 + tip.offsetWidth <= chart.clientWidth ? x(index)+10 : x(index)-10-tip.offsetWidth;
      tip.style.left = Math.max(0,pos) + 'px';
    }
    function draw() {
      svg.replaceChildren();
      const format = n => percent ? n+'%' : n.toLocaleString('en',{notation:'compact',maximumFractionDigits:1});
      left = 14 + Math.max(2,format(max).length)*8;
      width = Math.max(1,chart.clientWidth-left-20);
      for (const value of max > 1 ? [0,Math.round(max/2),max] : [0,max]) {
        shape('line',{x1:left,x2:left+width,y1:y(value),y2:y(value),stroke:'#ddd4ca'});
        shape('text',{x:left-8,y:y(value)+4,'text-anchor':'end'},format(value));
      }
      const ticks = Math.min(count,Math.max(2,Math.floor(width/58)+1));
      for (let t=0; t<ticks; t++) {
        const i = ticks === 1 ? 0 : Math.round(t*(count-1)/(ticks-1));
        shape('text',{x:x(i),y:176,'text-anchor':'middle'},count === 1 ? dateAt(i) : dateAt(i).slice(5));
      }
      cursor = shape('line',{y1:8,y2:156,stroke:'#706960','stroke-dasharray':'3 3'});
      for (const [j,line] of lines.entries()) {
        let path = '';
        line.values.forEach((v,i) => {
          if (v == null) return;
          const isolated = line.values[i-1] == null && line.values[i+1] == null;
          path += (line.values[i-1] == null ? 'M' : 'L') + x(i) + ' ' + y(v);
          if (count <= 14 || isolated) {
            shape('circle',{cx:x(i),cy:y(v),r:j ? 2.5 : 4,fill:line.color});
          }
        });
        shape('path',{d:path,stroke:line.color,'stroke-width':2,'stroke-dasharray':j ? '6 4' : 'none',fill:'none'});
      }
      if (!amounts.length) shape('text',{x:left+width/2,y:74,'text-anchor':'middle'},'暂无可计算数据');
      point(index,!tip.hidden);
    }
    draw();
    resizeChart = draw;
    window.addEventListener('resize',draw);
    function inspect(event) {
      const fraction = (event.clientX - plot.getBoundingClientRect().left - left)/width;
      point(Math.round(fraction*(count-1)));
    }
    plot.onpointerdown = event => {
      plot.focus({preventScroll:true});
      inspect(event);
    };
    plot.onpointermove = inspect;
    plot.onpointerleave = event => { if (event.pointerType === 'mouse') point(index,false); };
    plot.onfocus = () => point(index);
    plot.onblur = dismissPoint = () => point(index,false);
    plot.onkeydown = event => {
      const keys = {ArrowLeft:index-1,ArrowDown:index-1,ArrowRight:index+1,ArrowUp:index+1,Home:0,End:count-1};
      if (Object.hasOwn(keys,event.key)) {
        event.preventDefault();
        point(keys[event.key]);
      }
    };
  }

  function render(data) {
    closeDefinition();
    const panels = view === 'calls' ? callPanels(data) : playPanels(data);
    const note = (view === 'calls' ? '返回文本按 UTF-8 计。' : '') + data.missing;
    el('tables').replaceChildren(...panels,cell('p',note,'note'));
    showTrend();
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
    if (book) hideTrend();
    el('private').hidden = !book;
    el('feedback-heading').hidden = grants.stats;
    el('privacy').textContent = preview && grants.handle
      ? '本作意见 · 北京时间 · 可回复、结单'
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
        hideTrend();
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
      } else if (!refresh || !(opened || el('report').contains(document.activeElement) || trendRequest || trend.matches(':hover'))) {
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
        hideTrend();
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
    hideTrend();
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
    hideTrend();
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
  for (const button of feedbackFilters) button.onclick = () => {
    if (feedbackBusy || button.dataset.status === feedbackFilter) return;
    setFeedbackFilter(button.dataset.status);
    loadFeedback(1);
  };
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
      hideTrend();
      closeDefinition();
      el('export').hidden = el('report').hidden = el('toolbar').hidden = el('tabs').hidden = true;
    } else load();
  });
  setInterval(() => {
    if (!document.hidden && !controller && displayedToken) load({refresh:true});
  },60000);
  load();
})();
