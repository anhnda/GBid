'use strict';
/* Trang quản trị: bid theo ngày, thống kê, danh sách guild / vật phẩm, cài đặt, Google Sheet. */

const A = {
  lists: { members: [], items: [] },   // dùng cho autocomplete
  today: null,
  days: [],
  day: null,
  dayData: null,
  stats: null,
  fromSheet: false,
};
let addForm;

/* ---------- đăng nhập ---------- */
async function boot() {
  const me = await api('/api/admin/me');
  if (!me.is_admin) {
    $('#login').hidden = false;
    $('#app').hidden = true;
    $('#adminTabs').hidden = true;
    if (!me.configured) $('#loginMsg').textContent = 'Chưa đặt admin_password trong config/config.json.';
    $('#pw').focus();
    return;
  }
  $('#login').hidden = true;
  $('#app').hidden = false;
  $('#adminTabs').hidden = false;
  await Promise.all([loadLists(), loadDays()]);
}

$('#loginForm').addEventListener('submit', async e => {
  e.preventDefault();
  try {
    await api('/api/admin/login', { method: 'POST', body: { password: $('#pw').value } });
    $('#pw').value = '';
    await boot();
  } catch (err) {
    $('#loginMsg').textContent = err.message;
  }
});

/* ---------- tabs ---------- */
const loaded = {};
function showTab(name) {
  $$('#adminTabs .tab').forEach(t => t.classList.toggle('active', t.dataset.tab === name));
  $$('.tab-pane').forEach(p => { p.hidden = p.id !== `tab-${name}`; });
  if (name === 'stats' && !loaded.stats) { loaded.stats = true; setRange(30); loadStats(); }
  if (name === 'deleted') loadDeleted();
  if (name === 'lists') loadAdminLists();
  if (name === 'settings') { loadSettings(); loadSync(); }
  window.scrollTo({ top: 0 });
}
$('#adminTabs').addEventListener('click', e => {
  const t = e.target.closest('.tab');
  if (t) showTab(t.dataset.tab);
});

/* ---------- danh sách cho autocomplete ---------- */
async function loadLists() {
  const d = await api('/api/lists');
  A.lists.members = d.members;
  A.lists.items = d.items;
  if (addForm) addForm.refresh();
}

/* ================= THEO NGÀY ================= */
async function loadDays() {
  const d = await api('/api/admin/days');
  A.today = d.today;
  A.days = d.days;
  if (!A.day) A.day = d.today;
  $('#openDate').value = addDays(d.today, 2);
  renderDaySelect();
  await loadDayBids();
}

function renderDaySelect() {
  const sel = $('#daySel');
  const opts = A.days.map(x => {
    const tag = x.day === A.today ? ' (hôm nay)' : x.day === addDays(A.today, 1) ? ' (ngày mai)' : '';
    return `<option value="${x.day}">${fmtDate(x.day)}${tag} · ${x.bids} bid${x.locked ? ' · đã khoá' : ''}</option>`;
  });
  if (!A.days.some(x => x.day === A.day)) {
    opts.unshift(`<option value="${A.day}">${fmtDate(A.day)} · chưa mở</option>`);
  }
  sel.innerHTML = opts.join('');
  sel.value = A.day;
}

async function loadDayBids() {
  const d = await api(`/api/day?date=${A.day}`);
  A.dayData = d;
  const day = d.day;
  $('#dayClosed').hidden = day.exists;
  $('#dayPanel').hidden = !day.exists;
  if (!day.exists) return;
  $('#dayTitle').textContent = `Ngày ${day.label}`;
  if (document.activeElement !== $('#dayNotice')) $('#dayNotice').value = day.notice;
  $('#dayLocked').checked = day.locked;
  $('#dayCutoff').textContent = day.cutoff
    ? (day.closed_by_time ? `Đã quá hạn chót ${day.cutoff}: người chơi không thêm / sửa được nữa (admin vẫn sửa được).`
                          : `Hạn chót cho người chơi: ${day.cutoff} ngày ${day.label}.`)
    : 'Không đặt hạn chót giờ.';
  renderDayBids();
  addForm.refresh();
}

function renderDayBids() {
  const all = A.dayData.bids;
  const people = new Set(all.map(b => b.nick.toLowerCase())).size;
  $('#dayCount').textContent = all.length ? `${all.length} bid · ${people} người` : '';
  const list = filterBids(all, $('#daySearch').value, false);
  renderBidList($('#dayBids'), list, { view: 'time', emptyText: all.length ? 'Không có bid khớp.' : 'Chưa có bid nào.' });
}

async function openDay(body) {
  try {
    const r = await api('/api/admin/days', { method: 'POST', body });
    toast(r.created ? `Đã mở ngày ${fmtDate(r.date)}` : `Ngày ${fmtDate(r.date)} đã mở từ trước`);
    A.day = r.date;
    await loadDays();
  } catch (e) { toast(e.message, true); }
}

$('#daySel').addEventListener('change', e => { A.day = e.target.value; loadDayBids().catch(err => toast(err.message, true)); });
$('#btnOpenToday').addEventListener('click', () => openDay({ offset: 0 }));
$('#btnOpenTomorrow').addEventListener('click', () => openDay({ offset: 1 }));
$('#btnOpenDate').addEventListener('click', () => {
  const v = $('#openDate').value;
  if (!v) return toast('Chọn ngày trước.', true);
  openDay({ date: v });
});
$('#btnOpenSel').addEventListener('click', () => openDay({ date: A.day }));

$('#btnSaveNotice').addEventListener('click', async () => {
  try {
    await api(`/api/admin/days/${A.day}`, {
      method: 'PATCH',
      body: { notice: $('#dayNotice').value, as_default: $('#noticeDefault').checked },
    });
    $('#noticeDefault').checked = false;
    toast('Đã lưu thông báo');
  } catch (e) { toast(e.message, true); }
});

$('#dayLocked').addEventListener('change', async e => {
  try {
    await api(`/api/admin/days/${A.day}`, { method: 'PATCH', body: { locked: e.target.checked } });
    toast(e.target.checked ? 'Đã khoá ngày' : 'Đã mở khoá ngày');
    await loadDays();
  } catch (err) { toast(err.message, true); e.target.checked = !e.target.checked; }
});

$('#daySearch').addEventListener('input', renderDayBids);

$('#dayBids').addEventListener('click', e => {
  const btn = e.target.closest('[data-act]');
  if (!btn) return;
  const id = +btn.closest('.bid').dataset.id;
  const bid = A.dayData.bids.find(b => b.id === id);
  if (!bid) return;
  const done = () => loadDays().catch(() => {});
  if (btn.dataset.act === 'edit') openEditBid(bid, A.lists, done, adminTakenBy);
  else deleteBid(bid, done);
});

const adminTakenBy = takenByFrom(() => (A.dayData ? A.dayData.bids : []));
addForm = bidForm($('#adminAdd'), A.lists, { takenBy: adminTakenBy });
$('#adminAdd').addEventListener('submit', async e => {
  e.preventDefault();
  try {
    const v = addForm.values();
    const r = await saveBid('/api/bids', 'POST', { day: A.day, ...v });
    if (!r) return;
    addForm.reset({ keepNick: true });
    toast(`Đã thêm "${v.item}" cho ${v.nick}`);
    await loadDays();
  } catch (err) { toast(err.message, true); }
});

/* ================= THỐNG KÊ ================= */
function setRange(n) {
  if (n === 'all') { $('#stFrom').value = ''; $('#stTo').value = ''; return; }
  $('#stTo').value = A.today;
  $('#stFrom').value = addDays(A.today, -(n - 1));
}

async function loadStats() {
  const f = $('#stFrom').value, t = $('#stTo').value;
  const qs = `from=${encodeURIComponent(f)}&to=${encodeURIComponent(t)}`;
  $('#csvLink').href = `/api/admin/export.csv?${qs}`;
  try {
    A.stats = await api(`/api/admin/stats?${qs}`);
  } catch (e) { toast(e.message, true); return; }
  renderStats();
}

function bar(name, numHtml, value, max) {
  const pct = max ? Math.max(3, Math.round(value * 100 / max)) : 0;
  return `<div class="bar-row"><span class="name">${name}</span><span class="num">${numHtml}</span>
          <div class="bar"><i style="width:${pct}%"></i></div></div>`;
}

function renderStats() {
  const s = A.stats;
  const t = s.totals;
  $('#stTotals').innerHTML = [
    [t.bids, 'Lượt bid'], [t.people, 'Người bid'], [t.items, 'Vật phẩm khác nhau'], [t.days, 'Ngày có bid'],
  ].map(([v, l]) => `<div class="stat"><b>${v}</b><span>${l}</span></div>`).join('');

  const maxI = s.by_item.length ? s.by_item[0].bids : 0;
  $('#stItems').innerHTML = s.by_item.length
    ? s.by_item.map(i => bar(esc(i.item), `<b>${i.bids}</b> lượt · ${i.people} người`, i.bids, maxI)).join('')
    : '<div class="empty">Chưa có dữ liệu.</div>';

  renderNickStats();

  const maxD = Math.max(0, ...s.by_day.map(d => d.bids));
  $('#stDays').innerHTML = s.by_day.length
    ? s.by_day.map(d => bar(fmtDate(d.day), `<b>${d.bids}</b> bid · ${d.people} người`, d.bids, maxD)).join('')
    : '<div class="empty">Chưa có dữ liệu.</div>';
}

function renderNickStats() {
  const q = fold($('#stNickSearch').value);
  const list = A.stats.by_nick.filter(n => !q || fold(n.nick).includes(q) || fold(n.zalo).includes(q));
  $('#stNicks').innerHTML = list.length ? list.map(n => `
    <details class="nick">
      <summary>
        <span class="name">${esc(n.nick)}</span>
        <span class="num"><b>${n.bids}</b> bid · ${n.days} ngày</span>
        <span class="sub">Zalo: ${esc(n.zalo || '—')}</span>
      </summary>
      <div class="chips">${n.items.map(i => `<span class="chip">${esc(i.item)} <b>×${i.count}</b></span>`).join('')}</div>
    </details>`).join('') : '<div class="empty">Chưa có dữ liệu.</div>';
}

$$('[data-range]').forEach(b => b.addEventListener('click', () => {
  setRange(b.dataset.range === 'all' ? 'all' : +b.dataset.range);
  loadStats();
}));
$('#btnStats').addEventListener('click', loadStats);
$('#stNickSearch').addEventListener('input', () => { if (A.stats) renderNickStats(); });

/* ================= ĐÃ XOÁ ================= */
let delItems = [];

async function loadDeleted() {
  const d = $('#delDay').value;
  try {
    delItems = (await api('/api/admin/deleted' + (d ? `?day=${d}` : ''))).items;
  } catch (e) { toast(e.message, true); return; }
  renderDeleted();
}

function renderDeleted() {
  const q = fold($('#delSearch').value);
  const list = delItems.filter(x => !q || fold(x.nick).includes(q) || fold(x.item).includes(q) || fold(x.zalo).includes(q));
  $('#delCount').textContent = delItems.length || '';
  $('#delList').innerHTML = list.length ? list.map(x => `
    <div class="bid" data-id="${x.id}">
      <div class="bid-main">
        <div class="bid-item">${esc(x.item)}
          ${x.multi ? '<span class="tag">nhiều món</span>' : ''}
          ${x.after_cutoff ? '<span class="tag bad-tag">xoá sau hạn chót</span>' : ''}
          ${x.restored_at ? '<span class="tag ok-tag">đã khôi phục</span>' : ''}
        </div>
        <div class="bid-meta">${esc(x.nick)} · ${esc(x.zalo || '—')} · bid ngày ${fmtDate(x.day)}</div>
        <div class="bid-meta">Tạo ${fmtDT(x.created_at)} → xoá ${fmtDT(x.deleted_at)} bởi
          <b>${x.deleted_by === 'admin' ? 'Admin' : 'Người tạo'}</b></div>
      </div>
      ${x.restored_at ? '' : '<div class="bid-actions"><button class="btn sm" data-act="restore" type="button">Khôi phục</button></div>'}
    </div>`).join('') : '<div class="empty">Chưa có bid nào bị xoá.</div>';
}

$('#delDay').addEventListener('change', loadDeleted);
$('#btnDelAll').addEventListener('click', () => { $('#delDay').value = ''; loadDeleted(); });
$('#delSearch').addEventListener('input', renderDeleted);
$('#delList').addEventListener('click', async e => {
  const btn = e.target.closest('[data-act="restore"]');
  if (!btn) return;
  const x = delItems.find(i => i.id === +btn.closest('.bid').dataset.id);
  if (!x || !confirm(`Khôi phục bid "${x.item}" của ${x.nick} (ngày ${fmtDate(x.day)})?`)) return;
  try {
    await api(`/api/admin/deleted/${x.id}/restore`, { method: 'POST' });
    toast('Đã khôi phục');
    await loadDeleted();
    loadDays().catch(() => {});
  } catch (err) { toast(err.message, true); }
});

/* ================= DANH SÁCH ================= */
async function loadAdminLists() {
  try {
    const d = await api('/api/admin/lists');
    A.fromSheet = d.from_sheet;
    $('#memText').value = d.members.map(m => m.zalo ? `${m.nick} | ${m.zalo}` : m.nick).join('\n');
    $('#itemText').value = d.items.join('\n');
    $('#memCount').textContent = d.members.length;
    $('#itemCount').textContent = d.items.length;
    $('#listsSheetNote').hidden = !d.from_sheet;
    $('#memText').readOnly = d.from_sheet;
    $('#itemText').readOnly = d.from_sheet;
    $('#btnSaveLists').hidden = d.from_sheet;
  } catch (e) { toast(e.message, true); }
}

$('#btnSaveLists').addEventListener('click', async () => {
  const members = $('#memText').value.split('\n').map(l => l.trim()).filter(Boolean).map(l => {
    const i = l.indexOf('|');
    return i < 0 ? { nick: l, zalo: '' } : { nick: l.slice(0, i).trim(), zalo: l.slice(i + 1).trim() };
  });
  const items = $('#itemText').value.split('\n').map(l => l.trim()).filter(Boolean);
  try {
    const r = await api('/api/admin/lists', { method: 'PUT', body: { members, items } });
    toast(`Đã lưu ${r.members} thành viên, ${r.items} vật phẩm`);
    await Promise.all([loadAdminLists(), loadLists()]);
  } catch (e) { toast(e.message, true); }
});

/* ================= CÀI ĐẶT ================= */
async function loadSettings() {
  try {
    const s = await api('/api/admin/settings');
    $('#sAuto').checked = s.auto_enabled;
    $('#sHour').value = s.auto_hour;
    $('#sPre').checked = s.precreate_tomorrow;
    $('#sMax').value = s.max_bids_per_nick;
    $('#sCutoff').value = s.cutoff_hour;
    $('#sNotice').value = s.notice;
  } catch (e) { toast(e.message, true); }
}

$('#btnSaveSettings').addEventListener('click', async () => {
  try {
    await api('/api/admin/settings', {
      method: 'PUT',
      body: {
        auto_enabled: $('#sAuto').checked,
        auto_hour: +$('#sHour').value,
        precreate_tomorrow: $('#sPre').checked,
        max_bids_per_nick: +$('#sMax').value || 0,
        cutoff_hour: +$('#sCutoff').value || 0,
        notice: $('#sNotice').value,
      },
    });
    toast('Đã lưu cài đặt');
  } catch (e) { toast(e.message, true); }
});

async function loadSync() {
  let s;
  try { s = await api('/api/admin/sync'); } catch (e) { toast(e.message, true); return; }
  const rows = [
    ['Trạng thái', s.enabled ? '<span class="ok-text">Đang bật</span>' : '<span class="bad-text">Tắt</span>'],
  ];
  if (!s.enabled) rows.push(['Lý do', esc(s.reason)]);
  else {
    rows.push(['Chiều đồng bộ', 'Web → Google Sheet (một chiều)']);
    rows.push(['Ghi gần nhất', esc(s.last_push ? s.last_push.replace('T', ' ').slice(0, 19) : '—')]);
    rows.push(['Đang chờ ghi', s.pending_days.length ? esc(s.pending_days.map(fmtDate).join(', ')) : '—']);
    if (s.running) rows.push(['', 'Đang đồng bộ…']);
    if (s.warning) rows.push(['Cảnh báo', `<span class="err">${esc(s.warning)}</span>`]);
    if (s.last_error) rows.push(['Lỗi gần nhất', `<span class="err">${esc(s.last_error)}</span>`]);
  }
  $('#syncInfo').innerHTML = rows.map(([k, v]) => `<div><span>${k}</span><span>${v}</span></div>`).join('');
  $('#btnSync').disabled = !s.enabled;
}

$('#btnSync').addEventListener('click', async () => {
  try {
    await api('/api/admin/sync', { method: 'POST', body: {} });
    toast('Đang ghi dữ liệu xuống Google Sheet…');
    setTimeout(loadSync, 1500);
    setTimeout(loadSync, 8000);
  } catch (e) { toast(e.message, true); }
});

$('#btnLogout').addEventListener('click', async () => {
  await api('/api/admin/logout', { method: 'POST' }).catch(() => {});
  location.reload();
});

/* tự làm mới bid của ngày đang xem */
setInterval(() => {
  const typing = document.activeElement && document.activeElement.closest('.combo, textarea');
  if (!document.hidden && !modalOpen() && !typing && !$('#tab-days').hidden && A.day && !$('#app').hidden) {
    loadDayBids().catch(() => {});
  }
}, 20000);

boot().catch(e => toast(e.message, true));
