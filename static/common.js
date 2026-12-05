'use strict';
/* Dùng chung cho trang người chơi và trang admin. */

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => Array.from(el.querySelectorAll(s));

async function api(path, { method = 'GET', body } = {}) {
  const opt = { method, headers: { Accept: 'application/json' }, credentials: 'same-origin' };
  if (body !== undefined) {
    opt.headers['Content-Type'] = 'application/json';
    opt.body = JSON.stringify(body);
  }
  let res;
  try {
    res = await fetch(path, opt);
  } catch (e) {
    throw new Error('Mất kết nối, thử lại sau.');
  }
  let data = {};
  try { data = await res.json(); } catch (e) { /* không phải JSON */ }
  if (!res.ok) {
    const e = new Error(data.error || `Lỗi ${res.status}`);
    e.status = res.status;
    e.data = data;
    throw e;
  }
  return data;
}

function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

/* Bỏ dấu tiếng Việt + chữ thường để tìm kiếm: "Kiếm Rồng" ~ "kiem rong" */
function fold(s) {
  return String(s ?? '').normalize('NFD').replace(/[̀-ͯ]/g, '')
    .replace(/đ/g, 'd').replace(/Đ/g, 'D').toLowerCase().trim();
}

function fmtDate(iso) {
  if (!iso) return '';
  const [y, m, d] = iso.split('-');
  return `${d}-${m}-${y}`;
}

function fmtTime(ts) {           // "2026-12-05T20:31:04+07:00" -> "20:31"
  return ts ? ts.slice(11, 16) : '';
}

function fmtDT(ts) {            // "2026-12-05T20:31:04+07:00" -> "20:31 05-12"
  if (!ts) return '';
  return `${ts.slice(11, 16)} ${ts.slice(8, 10)}-${ts.slice(5, 7)}`;
}

function addDays(iso, n) {
  const d = new Date(iso + 'T00:00:00Z');
  d.setUTCDate(d.getUTCDate() + n);
  return d.toISOString().slice(0, 10);
}

let _toastTimer;
function toast(msg, bad = false) {
  const t = $('#toast');
  t.textContent = msg;
  t.className = 'toast' + (bad ? ' bad' : '');
  t.hidden = false;
  clearTimeout(_toastTimer);
  _toastTimer = setTimeout(() => { t.hidden = true; }, bad ? 4000 : 2200);
}

const store = {
  get(k) { try { return localStorage.getItem(k); } catch (e) { return null; } },
  set(k, v) { try { localStorage.setItem(k, v); } catch (e) { /* chế độ ẩn danh */ } },
};

/* ---------- autocomplete bắt buộc chọn từ danh sách ----------
   source(): [{value, sub?}]   onPick(option|null) */
function combo(input, { source, onPick, max = 50 }) {
  const wrap = input.parentNode;
  wrap.classList.add('combo');
  const box = document.createElement('div');
  box.className = 'combo-list';
  box.hidden = true;
  wrap.appendChild(box);
  input.setAttribute('autocomplete', 'off');

  let shown = [];
  let active = -1;

  function render() {
    const q = fold(input.value);
    let list = source();
    if (q) {
      const starts = [], has = [];
      for (const o of list) {
        const v = fold(o.value), s = fold(o.sub);
        if (v.startsWith(q)) starts.push(o);
        else if (v.includes(q) || (s && s.includes(q))) has.push(o);
      }
      list = starts.concat(has);
    }
    shown = list.slice(0, max);
    if (!shown.length) {
      box.innerHTML = `<div class="combo-empty">${source().length ? 'Không có trong danh sách' : 'Danh sách đang trống, nhờ admin thêm'}</div>`;
    } else {
      box.innerHTML = shown.map((o, i) =>
        `<button type="button" class="combo-opt${i === active ? ' active' : ''}" data-i="${i}">
           <span>${esc(o.value)}</span>${o.sub ? `<small>${esc(o.sub)}</small>` : ''}
         </button>`).join('');
    }
    box.hidden = false;
  }

  function pick(o) {
    input.value = o.value;
    box.hidden = true;
    active = -1;
    input.classList.remove('invalid');
    if (onPick) onPick(o);
  }

  function match() {
    const q = fold(input.value);
    if (!q) return null;
    return source().find(o => fold(o.value) === q) || null;
  }

  input.addEventListener('focus', render);
  input.addEventListener('input', () => { active = -1; render(); if (onPick) onPick(match()); });
  box.addEventListener('mousedown', e => e.preventDefault());       // giữ focus ở ô nhập
  box.addEventListener('click', e => {
    const b = e.target.closest('.combo-opt');
    if (b) pick(shown[+b.dataset.i]);
  });
  input.addEventListener('keydown', e => {
    if (box.hidden && e.key !== 'ArrowDown') return;
    if (e.key === 'ArrowDown') { e.preventDefault(); active = Math.min(active + 1, shown.length - 1); render(); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); active = Math.max(active - 1, 0); render(); }
    else if (e.key === 'Enter' && !box.hidden && shown.length) {
      const o = active >= 0 ? shown[active] : (shown.length === 1 ? shown[0] : null);
      if (o) { e.preventDefault(); pick(o); }
    } else if (e.key === 'Escape') { box.hidden = true; }
  });
  input.addEventListener('blur', () => setTimeout(() => {
    box.hidden = true;
    const m = match();
    if (m && input.value !== m.value) { input.value = m.value; }   // chuẩn hoá về đúng tên gốc
    if (onPick) onPick(m);
  }, 120));

  return { match, close() { box.hidden = true; } };
}

/* Gắn form bid (nick + zalo tự điền + vật phẩm) vào một khối có .js-nick/.js-zalo/.js-item.
   lists là object dùng chung ({members, items}) được cập nhật tại chỗ. */
/* takenBy(item, nick) -> [{nick, zalo}]: những người KHÁC đã bid món này (để cảnh báo sớm) */
function bidForm(root, lists, { nick = '', item = '', takenBy = null } = {}) {
  const nickIn = $('.js-nick', root), itemIn = $('.js-item', root), zaloEl = $('.js-zalo', root);
  nickIn.value = nick;
  itemIn.value = item;
  const warnEl = document.createElement('div');
  warnEl.className = 'warn-line';
  warnEl.hidden = true;
  itemIn.closest('.f').after(warnEl);

  let nc, ic;
  const showWarn = () => {
    const i = ic && ic.match(), m = nc && nc.match();
    const holders = (takenBy && i) ? takenBy(i.value, m ? m.value : '') : [];
    warnEl.hidden = !holders.length;
    if (holders.length) {
      warnEl.innerHTML = `⚠ <b>${esc(i.value)}</b> đã có người bid: ` +
        holders.map(h => `<b>${esc(h.nick)}</b> (Zalo: @${esc(h.zalo || 'chưa có')})`).join(', ') +
        '. Hãy liên hệ để thương lượng trước khi bid.';
    }
  };
  const showZalo = m => {
    zaloEl.innerHTML = m ? `Zalo: <b>${esc(m.sub || '(chưa có)')}</b>` : 'Zalo sẽ tự điền khi chọn nick';
    showWarn();
  };
  nc = combo(nickIn, { source: () => lists.members.map(m => ({ value: m.nick, sub: m.zalo })), onPick: showZalo });
  ic = combo(itemIn, { source: () => lists.items.map(i => ({ value: i })), onPick: showWarn });
  showZalo(nc.match());

  return {
    values() {
      const m = nc.match(), i = ic.match();
      nickIn.classList.toggle('invalid', !m);
      itemIn.classList.toggle('invalid', !i);
      if (!m) throw new Error('Hãy chọn nick có trong danh sách guild.');
      if (!i) throw new Error('Hãy chọn vật phẩm có trong danh sách.');
      return { nick: m.value, item: i.value };
    },
    reset({ keepNick = false } = {}) {
      if (!keepNick) { nickIn.value = ''; showZalo(null); }
      itemIn.value = '';
      nickIn.classList.remove('invalid');
      itemIn.classList.remove('invalid');
      showWarn();
    },
    focusItem() { itemIn.focus(); },
    refresh() { showZalo(nc.match()); },   // gọi lại sau khi danh sách / bid tải xong
  };
}

/* ---------- modal dạng bottom-sheet ---------- */
function openModal(html) {
  const bg = document.createElement('div');
  bg.className = 'modal-bg';
  bg.innerHTML = `<div class="modal" role="dialog" aria-modal="true">${html}</div>`;
  document.body.appendChild(bg);
  document.body.style.overflow = 'hidden';
  const close = () => {
    bg.remove();
    if (!document.querySelector('.modal-bg')) document.body.style.overflow = '';
  };
  bg.addEventListener('click', e => { if (e.target === bg) close(); });
  $$('[data-close]', bg).forEach(b => b.addEventListener('click', close));
  return { el: bg.firstElementChild, close };
}

function modalOpen() { return !!document.querySelector('.modal-bg'); }

/* Bid trùng vật phẩm với người khác: hiện danh sách người đang giữ món + Zalo để liên hệ.
   Mặc định KHÔNG bid được; chỉ khi tick "món này có N cái" mới cho tiếp tục. */
function confirmItemTaken(data) {
  return new Promise(resolve => {
    const holders = data.holders || [];
    const contacts = holders.filter(h => h.zalo).map(h => `@${esc(h.zalo)}`).join(', ');
    const m = openModal(`
      <h3>Vật phẩm đã có người bid</h3>
      <p><b>${esc(data.item)}</b> đã được bid bởi:</p>
      <ul class="holders">
        ${holders.map(h => `<li><b>${esc(h.nick)}</b><span>Zalo: <b>@${esc(h.zalo || 'chưa có')}</b></span></li>`).join('')}
      </ul>
      <div class="notice">
        ${contacts ? `Hãy liên hệ Zalo ${contacts} để thương lượng nếu được.` : 'Hãy liên hệ người đã bid để thương lượng nếu được.'}
        Mặc định bạn sẽ <u>không</u> bid được món này.
      </div>
      <label class="chk confirm-multi"><input type="checkbox" class="js-ok">
        Tôi xác nhận vật phẩm này có ${data.copies || 2} món, vẫn muốn bid</label>
      <div class="row">
        <button class="btn" type="button" data-close>Huỷ, không bid</button>
        <button class="btn primary js-go" type="button" disabled>Tiếp tục bid</button>
      </div>`);
    let done = false;
    const finish = v => { if (!done) { done = true; resolve(v); } };
    const ok = $('.js-ok', m.el), go = $('.js-go', m.el);
    ok.addEventListener('change', () => { go.disabled = !ok.checked; });
    go.addEventListener('click', () => { m.close(); finish(true); });
    // đóng bằng Huỷ / bấm ra ngoài
    new MutationObserver((_, obs) => {
      if (!m.el.isConnected) { obs.disconnect(); finish(false); }
    }).observe(document.body, { childList: true });
  });
}

/* Tạo hàm takenBy từ danh sách bid đang hiển thị (cảnh báo trùng món ngay trên form) */
function takenByFrom(getBids) {
  return (item, nick, excludeId = null) => getBids()
    .filter(b => fold(b.item) === fold(item) && fold(b.nick) !== fold(nick) && b.id !== excludeId)
    .map(b => ({ nick: b.nick, zalo: b.zalo }));
}

/* Gọi API thêm / sửa bid; nếu trùng món với người khác thì hỏi xác nhận rồi gửi lại.
   Trả về null nếu người dùng huỷ. */
async function saveBid(path, method, body) {
  try {
    return await api(path, { method, body });
  } catch (e) {
    if (e.data && e.data.code === 'item_taken') {
      if (!(await confirmItemTaken(e.data))) return null;
      return await api(path, { method, body: { ...body, confirm_multi: true } });
    }
    throw e;
  }
}

function openEditBid(bid, lists, onSaved, takenBy = null) {
  const m = openModal(`
    <h3>Sửa bid</h3>
    <form class="js-form" autocomplete="off">
      <div class="f"><span class="lbl">Nick Ingame</span>
        <div class="combo"><input class="input js-nick" placeholder="Gõ để tìm nick..." autocapitalize="off"></div></div>
      <div class="zalo-line js-zalo"></div>
      <div class="f"><span class="lbl">Tên vật phẩm</span>
        <div class="combo"><input class="input js-item" placeholder="Gõ để tìm vật phẩm..." autocapitalize="off"></div></div>
      <div class="row">
        <button type="button" class="btn" data-close>Huỷ</button>
        <button type="submit" class="btn primary">Lưu</button>
      </div>
    </form>`);
  const f = bidForm(m.el, lists, {
    nick: bid.nick, item: bid.item,
    takenBy: takenBy ? (item, nick) => takenBy(item, nick, bid.id) : null,
  });
  $('.js-form', m.el).addEventListener('submit', async e => {
    e.preventDefault();
    try {
      const r = await saveBid(`/api/bids/${bid.id}`, 'PUT', f.values());
      if (!r) return;           // huỷ ở bước xác nhận trùng món
      m.close();
      toast('Đã lưu');
      if (onSaved) onSaved();
    } catch (err) { toast(err.message, true); }
  });
}

async function deleteBid(bid, onDone) {
  if (!confirm(`Xoá bid "${bid.item}" của ${bid.nick}?`)) return;
  try {
    await api(`/api/bids/${bid.id}`, { method: 'DELETE' });
    toast('Đã xoá');
    if (onDone) onDone();
  } catch (err) { toast(err.message, true); }
}

/* Một dòng bid trong danh sách */
function bidRow(b, { showItem = true } = {}) {
  const title = showItem ? esc(b.item) : esc(b.nick);
  const meta = showItem
    ? `${esc(b.nick)} · ${esc(b.zalo || '—')} · ${fmtTime(b.created_at)}`
    : `${esc(b.zalo || '—')} · ${fmtTime(b.created_at)}`;
  const actions = (b.can_edit ? '<button class="btn sm" data-act="edit" type="button">Sửa</button>' : '') +
                  (b.can_delete ? '<button class="btn sm danger" data-act="del" type="button">Xoá</button>' : '');
  return `<div class="bid${b.mine ? ' mine' : ''}" data-id="${b.id}">
      <div class="bid-main">
        <div class="bid-item">${title}${b.multi ? ' <span class="tag" title="Người bid đã xác nhận món này có nhiều cái">nhiều món</span>' : ''}</div>
        <div class="bid-meta">${b.mine ? '<span class="you">Của bạn</span> · ' : ''}${meta}</div>
      </div>
      ${actions ? `<div class="bid-actions">${actions}</div>` : ''}
    </div>`;
}

function filterBids(bids, q, onlyMine) {
  const f = fold(q);
  return bids.filter(b => (!onlyMine || b.mine) &&
    (!f || fold(b.nick).includes(f) || fold(b.item).includes(f) || fold(b.zalo).includes(f)));
}

function renderBidList(el, bids, { view = 'time', emptyText = 'Chưa có bid nào.' } = {}) {
  if (!bids.length) { el.innerHTML = `<div class="empty">${emptyText}</div>`; return; }
  if (view === 'item') {
    const groups = new Map();
    for (const b of bids) {
      const k = fold(b.item);
      if (!groups.has(k)) groups.set(k, { name: b.item, list: [] });
      groups.get(k).list.push(b);
    }
    const arr = [...groups.values()].sort((a, b) => b.list.length - a.list.length || a.name.localeCompare(b.name, 'vi'));
    el.innerHTML = arr.map(g => `<div class="group">
        <div class="group-title"><span>${esc(g.name)}</span><span class="pill">${g.list.length}</span></div>
        ${g.list.map(b => bidRow(b, { showItem: false })).join('')}
      </div>`).join('');
  } else {
    el.innerHTML = [...bids].reverse().map(b => bidRow(b)).join('');
  }
}
