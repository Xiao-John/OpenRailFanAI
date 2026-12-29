// A same-origin, server-managed cookie identifies the active order. Keep secrets out of browser storage.
(() => {
  'use strict';
  const el = id => document.getElementById(id);
  const messages = {
    empty: ['支付宝付款', '本次为真实支付。付款后请返回本页，复制并保存激活码。'],
    queued: ['订单已创建', '请保存订单号。轮到你时将自动显示付款码。'],
    opening: ['订单已创建', '请先保存订单号。正在获取支付宝付款码，本页会自动更新。'],
    pending: ['支付宝扫码付款', '请保存订单号，核对金额 ¥8.90 后付款。回到本页取码，换浏览器可凭订单号和密码查单。'],
    checking: ['正在核对付款', '本页会自动查询支付结果，请勿重复付款。'],
    review: ['付款码已过期', '请勿使用旧码付款。请先查询支付结果，仅在确认未付款时重新下单。'],
    settled: ['已收到付款', '正在生成激活码，请稍候。本页会自动更新。'],
    delivered: ['月卡激活码', '请复制并保存激活码，在桌面版 RailFanAI 中输入即可激活。'],
    blocked: ['订单需要核实', '请保留订单号，加入下方 QQ 群联系管理员核实。请勿重复付款。'],
    declined: ['未能创建订单', '请稍后再试，或加入下方 QQ 群联系管理员购买。'],
    busy: ['收银台繁忙', '本页会自动检查通道状态，稍后可手动下单。'],
    unavailable: ['暂时无法查询订单', '请稍后重试。如已付款，请勿重复付款，保留订单号并联系下方 QQ 群管理员。']
  };
  const automatic = ['opening', 'pending', 'checking', 'settled'];
  const missing = '订单号或查单密码不正确，或订单已超过 12 小时。';
  const deadline = new Intl.DateTimeFormat('zh-CN', {
    timeZone:'Asia/Shanghai', month:'long', day:'numeric', hour:'2-digit', minute:'2-digit', hourCycle:'h23'
  });
  // Rate limits apply to one operation. A blocked creation must not prevent order recovery.
  const retryAt = {create:0, lookup:0, order:0, refresh:0};
  let state, order = '', inflight, pollAt = 0, qrExpiry = 0, waitExpiry = 0, timer, orderExpiry = 0, expiryTimer;
  const checking = () => state !== 'busy' && (order || automatic.includes(state)) ? 'refresh' : 'order';

  function alipayLink(value) {
    try {
      const url = new URL(value);
      if (url.origin === 'https://qr.alipay.com' && !url.username && !url.password && url.pathname.length > 1) {
        return url.href;
      }
    } catch { /* A missing mobile link still allows scanning a valid QR. */ }
  }

  function notice(id, text, success = false) {
    el(id).classList.toggle('copied', success);
    el(id).textContent = text;
  }

  function showReceipt(data) {
    if (data.state === 'empty' || (data.order && data.order !== order)) {
      order = data.state === 'empty' ? '' : data.order;
      orderExpiry = 0;
      retryAt.refresh = 0;
      clearTimeout(expiryTimer);
      el('retention').textContent = '';
    }
    el('receipt').hidden = !order;
    el('order').textContent = order;
    el('show-purchase').textContent = order ? '当前订单' : '购买月卡';
    if (order && (data.expires_at || !el('retention').textContent)) {
      const expiry = Number(data.expires_at) * 1000;
      // The service controls the lifetime. A clock set to another date should
      // neither extend the receipt nor hide a fresh order on this device.
      const now = Date.now();
      const remaining = Number.isFinite(data.retain_seconds) ? data.retain_seconds * 1000 : expiry - now;
      if (Number.isFinite(remaining)) {
        clearTimeout(expiryTimer);
        orderExpiry = Math.min(orderExpiry || Infinity, now + Math.max(0, remaining), now + 12 * 3600000);
        expiryTimer = setTimeout(tick, Math.max(0, orderExpiry - now));
      }
      const when = Number.isFinite(expiry) ? deadline.format(expiry) + '（北京时间）前' : '此期间';
      el('retention').textContent = '订单自创建起保留 12 小时，请在' + when + '保存激活码。月卡期限从首次激活起算。';
    }
  }

  function render(data) {
    showReceipt(data);
    if (!Object.hasOwn(messages, data.state) ||
        (data.state === 'pending' && data.amount !== '8.90') ||
        (data.state === 'delivered' && (typeof data.code !== 'string' || !data.code.trim()))) {
      data = {state: 'unavailable'};
    }
    const ready = state === 'queued' && ['opening', 'pending'].includes(data.state) && order === data.order;
    if (state !== data.state) {
      el('heading').textContent = messages[data.state][0];
      notice('feedback', '');
    }
    state = data.state;
    const pending = state === 'pending';
    const queued = state === 'queued';
    const delivered = state === 'delivered';
    const waiting = state === 'review' && data.create_after > 0;
    const qr = pending && /^data:image\/svg\+xml;base64,[A-Za-z0-9+/]+=*$/.test(data.qr) && data.qr;
    const link = pending && alipayLink(data.pay_url);
    const queueText = data.ahead > 0 ? '前面还有 ' + data.ahead + ' 笔订单。请保存订单号，保持本页打开，轮到你时会自动显示付款码。'
      : '正在为你准备支付宝付款码。请保存订单号，无需重新下单。';
    const text = queued ? queueText : waiting ? '请勿使用旧码付款。正在等待最后的付款通知，本页会自动核对结果。'
      : pending && !qr && !link ? '无法显示付款码，请重新查询订单。' : messages[state][1];
    if (el('message').textContent !== text) el('message').textContent = text;
    if (ready) notice('feedback', state === 'opening' ? '已轮到你，正在准备付款。' : '已轮到你付款，请核对金额。', true);
    if (data.detail && data.detail !== text) notice('feedback', data.detail);
    el('qr').hidden = !qr;
    if (qr) {
      if (el('qr').getAttribute('src') !== qr) el('qr').src = qr;
    } else el('qr').removeAttribute('src');
    el('open-alipay').hidden = !link;
    if (link) el('open-alipay').href = link;
    else el('open-alipay').removeAttribute('href');
    el('code').hidden = el('copy').hidden = !delivered;
    el('code').textContent = delivered ? data.code : '';
    el('create-form').hidden = waiting || !['empty', 'declined', 'review'].includes(state);
    el('pay').classList.toggle('btn', state !== 'review');
    el('check').hidden = ['empty', 'delivered', 'declined', 'blocked', 'queued', 'opening'].includes(state);
    el('check').classList.toggle('btn', !pending || !link);
    const now = Date.now();
    const retry = now + Math.max(0, Number(data.retry_after) || 0) * 1000;
    if (retry > now) {
      const action = queued || state === 'opening' ? 'refresh' : el('check').hidden ? 'create' : checking();
      retryAt[action] = Math.max(retryAt[action], retry);
    }
    pollAt = automatic.includes(state) ? now + 10000 : 0;
    if (state === 'opening') pollAt = retry > now ? retry : now + 1000;
    if (waiting) pollAt = now + Math.min(10, data.create_after) * 1000;
    if (state === 'busy' || queued) pollAt = retry > now ? retry : now + 4000;
    qrExpiry = pending ? now + Math.max(0, Number(data.seconds) || 0) * 1000 : 0;
    waitExpiry = queued && data.reserved_for > 0 ? now + data.reserved_for * 1000 : 0;
    el('timer').hidden = !pending && !waitExpiry;
  }

  function tick() {
    clearTimeout(timer);
    const now = Date.now();
    if (orderExpiry && now >= orderExpiry) {
      render({state: 'empty'});
      notice('feedback', '订单已超过 12 小时，本页已清除订单和激活码。');
    }
    if (waitExpiry) {
      const left = Math.ceil((waitExpiry - now) / 1000);
      el('timer').textContent = left > 0 ?
        '当前付款窗口剩余 ' + Math.floor(left / 60) + ':' + String(left % 60).padStart(2, '0') :
        '正在检查收款通道…';
    }
    if (qrExpiry) {
      const left = Math.ceil((qrExpiry - now) / 1000);
      if (left <= 0) {
        // Hide payment controls immediately. Only the server may permit another order.
        const due = pollAt;
        render({state: 'checking', detail: '付款码已过期，请勿使用旧码付款。请先查询支付结果。'});
        pollAt = due;
      } else {
        el('timer').textContent = '付款码剩余 ' + Math.floor(left / 60) + ':' + String(left % 60).padStart(2, '0');
      }
    }
    const check = checking();
    function setButton(id, action, label, running) {
      const wait = Math.ceil((retryAt[action] - now) / 1000);
      el(id).disabled = Boolean(inflight) || wait > 0;
      const text = wait > 0 ? label + '（' + wait + ' 秒后）' : inflight === action ? running : label;
      if (el(id).textContent !== text) el(id).textContent = text;
    }
    const recheck = state === 'pending' ? '我已付款，查询结果' : state === 'busy' ? '检查是否空闲' : order ? '查询支付结果' : '重试';
    setButton('check', check, recheck, '查询中…');
    setButton('pay', 'create', state === 'review' ? '确认未付款，重新下单' : '创建 ¥8.90 支付宝订单', '正在创建订单…');
    setButton('lookup-submit', 'lookup', '查询订单', '正在查单…');
    if (document.hidden) return;
    if (!inflight && el('lookup-form').hidden && pollAt && now >= Math.max(pollAt, retryAt[check])) {
      return update(check);
    }
    if (pollAt || Object.values(retryAt).some(t => t > now)) timer = setTimeout(tick, 1000);
  }

  function selectLookup(lookup) {
    el('purchase').hidden = lookup;
    el('lookup-form').hidden = !lookup;
    el('show-lookup').setAttribute('aria-pressed', String(lookup));
    el('show-purchase').setAttribute('aria-pressed', String(!lookup));
    if (lookup) el('lookup-order').focus();
    tick();
  }

  function mask(button, visible) {
    el(button.getAttribute('aria-controls')).type = visible ? 'text' : 'password';
    button.textContent = visible ? '隐藏' : '显示';
    button.setAttribute('aria-pressed', String(visible));
  }

  function resetForms() {
    el('lookup-form').reset();
    el('create-form').reset();
    for (const button of document.querySelectorAll('.password button')) mask(button, false);
  }

  function receive(action, ok, data) {
    const lookup = action === 'lookup';
    const target = lookup ? 'lookup-message' : 'feedback';
    if (['limited', 'invalid', 'missing'].includes(data.state)) {
      if (data.state === 'limited') retryAt[action] = Date.now() + (Number(data.retry_after) || 10) * 1000;
      if (!state || (!lookup && data.state === 'missing') || (data.state === 'invalid' && action !== 'create' && !lookup)) {
        render({state: 'unavailable'});
      }
      notice(target, data.state === 'missing' ? missing : data.detail || '请稍后重试。');
      return;
    }
    if (lookup && (!ok || !data.order || !Object.hasOwn(messages, data.state))) {
      notice(target, data.detail || '暂时无法查单，请稍后重试。');
      return;
    }
    if (!ok && !['busy', 'blocked', 'declined', 'unavailable'].includes(data.state)) {
      render({state: 'unavailable'});
      return;
    }
    if (lookup || action === 'create') resetForms();
    if (lookup) selectLookup(false);
    render(data);
  }

  async function update(action, body = {}) {
    if (inflight || Date.now() < retryAt[action]) return;
    inflight = action;
    notice(action === 'lookup' ? 'lookup-message' : 'feedback', '');
    tick();
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 16000);
    try {
      const options = {cache: 'no-store', mode: 'same-origin', signal: controller.signal};
      if (action !== 'order') Object.assign(options, {
        method: 'POST', headers: {'Content-Type': 'application/json', Prefer: 'respond-async'}, body: JSON.stringify(body)
      });
      const response = await fetch('/api/checkout/' + action, options);
      receive(action, response.ok, await response.json());
    } catch {
      if (action === 'lookup') notice('lookup-message', '无法连接收银台，请稍后重试。');
      else render({state: 'unavailable'});
    } finally {
      clearTimeout(timeout);
      inflight = null;
      tick();
    }
  }

  async function copy(id, status, label) {
    const target = el(id);
    try {
      await navigator.clipboard.writeText(target.textContent);
      notice(status, label + '已复制。', true);
    } catch {
      const range = document.createRange();
      range.selectNodeContents(target);
      const selection = getSelection();
      selection.removeAllRanges();
      selection.addRange(range);
      notice(status, '已选中' + label + '，请手动复制。');
    }
  }
  for (const button of document.querySelectorAll('.password button')) {
    button.onclick = () => mask(button, button.getAttribute('aria-pressed') !== 'true');
  }
  el('show-lookup').onclick = () => selectLookup(true);
  el('show-purchase').onclick = () => selectLookup(false);
  el('create-form').onsubmit = event => {
    event.preventDefault();
    const password = el('password').value;
    const length = [...password].length;
    if (!password.trim() || length < 8 || length > 64) {
      notice('feedback', '请设置 8–64 个字符的查单密码，不能全为空格。');
      el('password').focus();
      return;
    }
    update('create', {password});
  };
  el('lookup-form').onsubmit = event => {
    event.preventDefault();
    const order = el('lookup-order').value.trim();
    const password = el('lookup-password').value;
    if (!order || !password.trim()) return notice('lookup-message', '请填写订单号和查单密码。');
    update('lookup', {order, password});
  };
  el('check').onclick = () => update(checking());
  el('copy').onclick = () => copy('code', 'feedback', '激活码');
  el('copy-order').onclick = () => copy('order', 'feedback', '订单号');
  el('copy-group').onclick = () => copy('qq', 'copy-state', '群号');
  el('qr').onerror = () => {
    el('qr').hidden = true;
    el('qr').removeAttribute('src');
    notice('feedback', '付款码加载失败，请重新查询订单。');
  };
  document.addEventListener('visibilitychange', tick);
  window.addEventListener('pageshow', event => {
    if (event.persisted) update('order');
    else tick();
  });
  window.addEventListener('pagehide', () => {
    resetForms();
    el('code').textContent = '';
    el('code').hidden = el('copy').hidden = true;
  });
  update('order');
})();
