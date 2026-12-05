'use strict';
/* Trang người chơi: xem bid trong ngày, thêm / sửa / xoá bid của mình. */

const S = {
  lists: { members: [], items: [], max_bids_per_nick: 0 },
  day: null,           // ngày đang xem (YYYY-MM-DD)
  data: null,          // kết quả /api/day
  view: store.get('bid_view') || 'time',
  q: '',
  onlyMine: false,
};
let form;

async function loadLists() {
  Object.assign(S.lists, await api('/api/lists'));
  renderLimit();
  if (form) form.refresh();
}

async function loadDay() {
  const d = await api('/api/day' + (S.day ? `?date=${S.day}` : ''));
  S.data = d;
  S.day = d.day.date;
  render();
  if (form) form.refresh();   // cập nhật cảnh báo trùng món theo danh sách mới
}

const takenBy = takenByFrom(() => (S.data ? S.data.bids : []));

function render() {
  renderTabs();
  renderNotice();
  renderForm();
  renderList();
  renderDeleted();
}

function renderTabs() {
  const el = $('#dayTabs');
  const days = S.data.days;
  el.hidden = days.length < 2;
  el.innerHTML = days.map(x =>
    `<button type="button" class="tab${x.date === S.day ? ' active' : ''}" data-d="${x.date}">${esc(x.label)}</button>`).join('');
}

function renderNotice() {
  const d = S.data.day;
  const el = $('#notice');
  el.hidden = !(d.exists && d.notice);
  el.textContent = d.notice || '';
}

function renderForm() {
  const d = S.data.day;
  const open = d.exists && !d.locked && !d.closed_by_time;
  $('#addForm').hidden = !open;
  const msg = $('#closedMsg');
  msg.hidden = open;
  if (!d.exists) msg.textContent = `Admin chưa mở bid cho ngày ${d.label}.`;
  else if (d.locked) msg.textContent = 'Ngày này đã khoá, không thể thêm / sửa / xoá bid nữa.';
  else if (d.closed_by_time) msg.textContent = `Đã quá ${d.cutoff}, hết giờ bid cho ngày ${d.label}. Bạn vẫn có thể xoá (rút) bid của mình.`;
  const dl = $('#deadlineHint');
  dl.hidden = !(open && d.cutoff);
  dl.textContent = d.cutoff ? `Hạn chót: ${d.cutoff} ngày ${d.label}` : '';
}

function renderLimit() {
  const n = S.lists.max_bids_per_nick;
  const el = $('#limitHint');
  el.hidden = !n;
  el.textContent = n ? `Mỗi nick được bid tối đa ${n} vật phẩm mỗi ngày.` : '';
}

function renderList() {
  const all = S.data.bids;
  const people = new Set(all.map(b => b.nick.toLowerCase())).size;
  $('#count').textContent = all.length ? `${all.length} bid · ${people} người` : '';
  $$('#viewSeg button').forEach(b => b.classList.toggle('active', b.dataset.view === S.view));
  const list = filterBids(all, S.q, S.onlyMine);
  let empty = 'Chưa có bid nào. Hãy là người đầu tiên!';
  if (!S.data.day.exists) empty = 'Chưa mở bid cho ngày này.';
  else if (all.length && !list.length) empty = 'Không có bid khớp bộ lọc.';
  renderBidList($('#bidList'), list, { view: S.view, emptyText: empty });
}

function renderDeleted() {
  const list = S.data.deleted || [];
  $('#delCard').hidden = !list.length;
  $('#delCount').textContent = list.length || '';
  $('#delList').innerHTML = list.map(x => `
    <div class="bid deleted">
      <div class="bid-main">
        <div class="bid-item">${esc(x.item)}
          ${x.after_cutoff ? '<span class="tag bad-tag">xoá sau hạn chót</span>' : ''}</div>
        <div class="bid-meta">${esc(x.nick)} · ${esc(x.zalo || '—')}</div>
        <div class="bid-meta">Bid lúc ${fmtDT(x.created_at)} · xoá lúc ${fmtDT(x.deleted_at)}
          bởi <b>${x.deleted_by === 'admin' ? 'Admin' : 'người tạo'}</b></div>
      </div>
    </div>`).join('');
}

function refresh() { loadDay().catch(e => toast(e.message, true)); }

/* ---------- thiết bị của tôi ---------- */
async function openDevice() {
  let me;
  try { me = await api('/api/me'); } catch (e) { toast(e.message, true); return; }
  const m = openModal(`
    <h3>Thiết bị của tôi</h3>
    <p>Web không cần đăng nhập. Bid bạn tạo được gắn với <b>trình duyệt này</b>: chỉ trình duyệt này (và admin) sửa / xoá được bid đó, người khác chỉ xem được.</p>
    <p>Lưu ý: mở link trong Zalo và mở trong Chrome / Safari là <b>2 trình duyệt khác nhau</b>. Muốn dùng chung thì sao chép mã bên dưới rồi dán vào trình duyệt kia.</p>
    <div class="f"><span class="lbl">Mã thiết bị (đừng gửi cho người khác)</span>
      <input class="input mono js-key" readonly value="${esc(me.key)}"></div>
    <button class="btn block js-copy" type="button">Sao chép mã</button>
    <hr>
    <div class="f"><span class="lbl">Dán mã từ trình duyệt khác</span>
      <input class="input mono js-import" placeholder="Dán mã vào đây" autocapitalize="off" spellcheck="false"></div>
    <div class="row">
      <button class="btn" type="button" data-close>Đóng</button>
      <button class="btn primary js-do-import" type="button">Dùng mã này</button>
    </div>`);
  const keyIn = $('.js-key', m.el);
  $('.js-copy', m.el).addEventListener('click', async () => {
    try { await navigator.clipboard.writeText(me.key); }
    catch (e) { keyIn.select(); document.execCommand('copy'); }
    toast('Đã sao chép mã');
  });
  $('.js-do-import', m.el).addEventListener('click', async () => {
    const key = $('.js-import', m.el).value.trim();
    if (!key) return toast('Hãy dán mã trước.', true);
    if (key === me.key) return toast('Đây đã là mã của trình duyệt này.');
    if (!confirm('Sau khi đổi, các bid tạo bằng mã cũ sẽ không sửa được trên trình duyệt này nữa (trừ khi dán lại mã cũ). Tiếp tục?')) return;
    try {
      await api('/api/me/import', { method: 'POST', body: { key } });
      m.close();
      toast('Đã đổi mã thiết bị');
      refresh();
    } catch (e) { toast(e.message, true); }
  });
}

/* ---------- events ---------- */
function bindEvents() {
  form = bidForm($('#addForm'), S.lists, { nick: store.get('bid_nick') || '', takenBy });

  $('#addForm').addEventListener('submit', async e => {
    e.preventDefault();
    const btn = $('#addForm button[type=submit]');
    try {
      const v = form.values();
      btn.disabled = true;
      const r = await saveBid('/api/bids', 'POST', { day: S.day, ...v });
      if (!r) return;            // huỷ vì trùng món
      store.set('bid_nick', v.nick);
      form.reset({ keepNick: true });
      toast(`Đã thêm bid "${v.item}"`);
      await loadDay();
    } catch (err) {
      toast(err.message, true);
    } finally {
      btn.disabled = false;
    }
  });

  $('#dayTabs').addEventListener('click', e => {
    const b = e.target.closest('.tab');
    if (!b || b.dataset.d === S.day) return;
    S.day = b.dataset.d;
    refresh();
  });

  $('#viewSeg').addEventListener('click', e => {
    const b = e.target.closest('button');
    if (!b) return;
    S.view = b.dataset.view;
    store.set('bid_view', S.view);
    renderList();
  });

  $('#search').addEventListener('input', e => { S.q = e.target.value; renderList(); });
  $('#onlyMine').addEventListener('change', e => { S.onlyMine = e.target.checked; renderList(); });

  $('#bidList').addEventListener('click', e => {
    const btn = e.target.closest('[data-act]');
    if (!btn) return;
    const id = +btn.closest('.bid').dataset.id;
    const bid = S.data.bids.find(b => b.id === id);
    if (!bid) return;
    if (btn.dataset.act === 'edit') openEditBid(bid, S.lists, refresh, takenBy);
    else deleteBid(bid, refresh);
  });

  $('#btnDevice').addEventListener('click', openDevice);

  // tự làm mới danh sách khi đang mở trang
  setInterval(() => {
    const typing = document.activeElement && document.activeElement.closest('.combo');
    if (!document.hidden && !modalOpen() && !typing) {
      loadDay().catch(() => {});
    }
  }, 15000);
  setInterval(() => loadLists().catch(() => {}), 5 * 60 * 1000);
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden) loadDay().catch(() => {});
  });
}

(async function init() {
  bindEvents();
  try {
    await Promise.all([loadLists(), loadDay()]);
  } catch (e) {
    toast(e.message, true);
  }
})();
