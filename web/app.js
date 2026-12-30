'use strict';
const token = location.hash.slice(1) || sessionStorage.getItem('t') || '';
sessionStorage.setItem('t', token);
if (location.hash) history.replaceState(null, '', '/');

const $ = s => document.querySelector(s);
function h(tag, props, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v == null || v === false) continue;
    if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
    else if (k === 'class') el.className = v;
    else el.setAttribute(k, v === true ? '' : v);
  }
  el.append(...kids.flat(9).filter(x => x != null && x !== false).map(x => x instanceof Node ? x : String(x)));
  return el;
}
let toastTimer;
function toast(msg) {
  const t = $('#toast');
  t.textContent = msg;
  t.classList.add('on');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => t.classList.remove('on'), Math.max(2400, msg.length * 110));
}
async function call(path, body) {
  const r = await fetch(path, {
    method: body ? 'POST' : 'GET', headers: { 'X-Auth-Token': token, 'Content-Type': 'application/json' },
    body: body && JSON.stringify(body)
  });
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || '请求失败');
  return r;
}
const api = async (path, body) => (await call(path, body)).json();
const guard = fn => async (...a) => { try { return await fn(...a); } catch (e) { toast(e.message || String(e)); } };
const pct = v => v == null ? '—' : (v * 100).toFixed(1) + '%';
const sign = n => (n > 0 ? '+' : n < 0 ? '−' : '') + Math.abs(n);
const qs = o => new URLSearchParams(Object.entries(o).filter(([, v]) => v != null && v !== '')).toString();
const b64 = blob => new Promise((ok, no) => {
  const r = new FileReader();
  r.onload = () => ok(r.result.slice(r.result.indexOf(',') + 1));
  r.onerror = () => no(new Error('文件读取失败'));
  r.readAsDataURL(blob);
});

const exportFile = guard(async body => {
  const r = await call('/api/export', body);
  const name = decodeURIComponent(r.headers.get('Content-Disposition').split("''")[1]);
  const blob = await r.blob();
  const native = window.webkit && window.webkit.messageHandlers && window.webkit.messageHandlers.save;
  if (native) return native.postMessage({ name, data: await b64(blob) });
  const a = h('a', { href: URL.createObjectURL(blob), download: name });
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 5000);
  toast('已导出 ' + name);
});
async function copy(text) {
  try { await navigator.clipboard.writeText(text); } catch {
    const t = h('textarea');
    t.value = text;
    document.body.append(t);
    t.select();
    document.execCommand('copy');
    t.remove();
  }
  toast('已复制');
}

// ---------- 对话框与导入 ----------
const dialog = $('#dialog');
function open(...kids) { dialog.replaceChildren(...kids); if (!dialog.open) dialog.showModal(); }
const cancel = () => h('button', { onclick: () => dialog.close() }, '取消');
function ask(title, text, label, fn) {
  open(h('h2', {}, title), h('p', { class: 'sub' }, text),
    h('div', { class: 'acts' }, cancel(), h('button', { class: 'primary', onclick: guard(async () => { await fn(); dialog.close(); }) }, label)));
}
function dropzone(title, hint, kind) {
  const input = h('input', { type: 'file', multiple: true, hidden: true, accept: '.xlsx,.zip,.csv,.txt', onchange: () => { take([...input.files]); input.value = ''; } });
  const take = guard(async files => {
    if (!files.length) return;
    toast('正在解析…');
    preview(kind, await Promise.all(files.map(async f => ({ name: f.name, data: await b64(f) }))));
  });
  const box = h('button', {
    class: 'drop', onclick: () => input.click(),
    ondragover: e => { e.preventDefault(); box.classList.add('over'); },
    ondragleave: () => box.classList.remove('over'),
    ondrop: e => { e.preventDefault(); box.classList.remove('over'); take([...e.dataTransfer.files]); }
  }, h('b', {}, title), hint);
  return h('div', {}, box, input);
}
addEventListener('dragover', e => e.preventDefault());
addEventListener('drop', e => e.preventDefault());

const nums = o => h('div', { class: 'nums' }, Object.entries(o).map(([k, v]) => h('div', {}, h('b', {}, v ?? '—'), h('span', { class: 'sub' }, k))));
const preview = guard(async (kind, files, day, cloudDay) => {
  const p = await api('/api/preview', { kind, files, day, cloud_day: cloudDay });
  const body = [];
  const dateBox = (label, value, fn) => h('label', { class: 'row sub' }, label, h('input', { type: 'date', value, onchange: e => e.target.value && fn(e.target.value) }));
  if (p.weekly) {
    const s = p.weekly.summary, q = p.weekly.previous;
    body.push(h('div', { class: 'head' }, h('h2', {}, '云下主机'), dateBox('检查日期', p.day, d => preview(kind, files, d, p.cloud_day))),
      nums({ 总纳管: s.total, 在线: s.online, 离线: s.offline, 在线率: pct(s.rate), 新纳管: s.added, 下线: s.gone, 新增离线: s.new_offline, 恢复在线: s.recovered }));
    if (q) body.push(h('p', { class: 'sub' }, `较 ${q.check_date}：总纳管 ${sign(s.total - q.total)}，在线 ${sign(s.online - q.online)}，在线率 ${sign(+((s.rate - q.rate) * 100).toFixed(1))} 个百分点`));
    if (p.weekly.overwrite) body.push(h('p', { class: 'note' }, '这一天已有快照，确认后会覆盖重算。手填内容保留。'));
    p.weekly.warnings.forEach(w => body.push(h('p', { class: 'note' }, w)));
    const m = p.migration;
    if (m && m.skipped) body.push(h('p', { class: 'note' }, m.skipped));
    else if (m) body.push(h('h2', {}, '亚信信舱迁移'), nums({ 已安装: `${m.installed} / ${m.total}`, 完成率: pct(m.rate), 本次新装: m.new_installed, 核对异常: m.mismatch }));
  }
  if (p.cloud) {
    const c = p.cloud;
    body.push(h('div', { class: 'head' }, h('h2', {}, '云上安骑士'), dateBox('数据日期', p.cloud_day, d => preview(kind, files, p.day, d))),
      nums({ 总实例: c.total, 在线: c.online, 离线: c.offline, 关机: c.stopped, 新增异常: c.added, 持续异常: c.updated, 恢复待确认: c.recovered }));
    if (c.overwrite) body.push(h('p', { class: 'note' }, '这一天的云上数据已导入过，确认后会覆盖。'));
  }
  if (p.items) body.push(h('dl', {}, p.items.map(i => [h('dt', {}, i.label), h('dd', {}, i.detail)])));
  if (p.cmdb) {
    const c = p.cmdb;
    body.push(nums({ 新增: c.added, 变更: c.changed, 待确认下线: c.missing, 涉及资产类: c.types.length }));
    if (c.unsure) body.push(h('p', { class: 'note' }, `有 ${c.unsure} 台与消失的资产同名或同 IP，但无法唯一对应，会按“新增 + 待确认下线”记录，请核对。`));
    if (c.ignored.length) body.push(h('p', { class: 'note' }, '未识别的工作表：' + c.ignored.join('、')));
    c.types.filter(t => t.added + t.changed + t.missing).forEach(t => body.push(h('details', { open: c.types.length === 1 },
      h('summary', {}, `${t.type}：新增 ${t.added}，变更 ${t.changed}，待确认下线 ${t.missing}`),
      h('div', { class: 'scroll' }, h('table', {}, h('tbody', {},
        t.change_list.map(r => h('tr', {}, h('td', {}, '变更'), h('td', {}, r.name || r.ip || '—'), h('td', {}, r.diff.map(d => `${d.field}：${d.old || '空'} → ${d.new || '空'}`).join('\n')))),
        t.add_list.map(r => h('tr', {}, h('td', {}, '新增'), h('td', {}, r.name || '—'), h('td', {}, r.ip || ''))),
        t.missing_list.map(r => h('tr', {}, h('td', {}, '消失'), h('td', {}, r.name || '—'), h('td', {}, r.ip || '')))))))));
    if (!(c.added + c.changed + c.missing)) body.push(h('p', { class: 'sub' }, '与库内数据一致，没有变化。'));
  }
  if (p.duplicate) body.push(h('p', { class: 'note' }, `同样的文件已在 ${p.duplicate.created_at} 导入过。`));
  const ok = h('button', {
    class: 'primary', onclick: guard(async () => {
      ok.disabled = true;
      try { await api('/api/commit', { token: p.token }); } finally { ok.disabled = false; }
      dialog.close();
      toast('已入库，导入前的备份已保存');
      render();
    })
  }, '确认入库');
  open(h('h2', {}, '导入预览'), h('p', { class: 'sub' }, '尚未写入，确认后入库。'), ...body, h('div', { class: 'acts' }, cancel(), ok));
});

// 每次进入页面都从当前环境取建议，切换环境后不复用旧数据。
async function suggestions() {
  const d = await api('/api/reasons');
  for (const key of ['categories', 'reasons']) {
    const list = h('datalist', { id: key }, d[key].map(value => h('option', { value })));
    document.getElementById(key)?.remove();
    document.body.append(list);
  }
}
const listFor = key => key === 'offline_category' ? 'categories' :
  ['offline_reason', 'reason', 'migration_issue'].includes(key) ? 'reasons' : null;

function confirmAction(title, elements, label, fn) {
  const error = h('p', { class: 'note' });
  const submit = h('button', { class: 'primary', onclick: async () => {
    submit.disabled = true;
    try {
      await fn();
      dialog.close();
    } catch (e) { error.textContent = e.message; }
    finally { submit.disabled = false; }
  } }, label);
  open(h('h2', {}, title), ...elements, error, h('div', { class: 'acts' }, cancel(), submit));
}

function archiveHosts(ips, reload) {
  const reason = h('input', { placeholder: '留空沿用各自的说明或分类', list: 'reasons' });
  const exclude = h('input', { type: 'checkbox', checked: true });
  confirmAction('归档下线 · ' + ips.length + ' 台', [
    h('p', {}, '下线原因 ', reason),
    h('label', {}, exclude, ' 同时加入排除名单（防止下次导入重新出现）')
  ], '确认归档', async () => {
    await api('/api/ledger/archive', { ips, reason: reason.value, add_exclude: exclude.checked });
    closeDrawer();
    reload();
  });
}

const normalize = guard(async reload => {
  const path = '/api/ledger/normalize_reasons';
  const d = await api(path, { dry_run: true });
  if (!d.count) return toast('没有待整理的原因');
  const preview = h('div', { class: 'scroll' }, h('table', {},
    h('thead', {}, h('tr', {}, ['IP', '原文', '分类', '简短说明'].map(t => h('th', {}, t)))),
    h('tbody', {}, d.preview.map(r => h('tr', {}, [r.ip, r.before, r.offline_category, r.offline_reason].map(v => h('td', {}, v)))))));
  confirmAction('整理冗长原因 · ' + d.count + ' 台', [nums(d.summary), preview,
    h('p', { class: 'sub' }, '确认后先备份，发生变化的原文将追加到备注。')], '确认整理', async () => {
    const result = await api(path, { dry_run: false, revision: d.revision });
    toast('已整理 ' + result.count + ' 台');
    reload();
  });
});

function selection(view, d, reload) {
  const bar = h('div', { class: 'row batch', hidden: true });
  if (!['ledger', 'migration', 'cloud', 'archived'].includes(view)) return { bar, head: null, cells: [] };
  let last = null;
  const all = h('input', { type: 'checkbox', 'aria-label': '全选当前页', onchange: () => {
    boxes.forEach(b => { b.checked = all.checked; });
    last = null;
    update();
  } });
  const boxes = d.rows.map((r, i) => h('input', { type: 'checkbox', 'aria-label': '选择 ' + r.ip, onclick: e => {
    if (e.shiftKey && last !== null) {
      for (let j = Math.min(i, last); j <= Math.max(i, last); j++) boxes[j].checked = e.target.checked;
    }
    last = i;
    update();
  } }));
  const restore = async ips => {
    await api('/api/ledger/restore', { ips });
    reload();
  };
  function update() {
    const ids = d.rows.filter((_, i) => boxes[i].checked).map(r => r.id);
    all.checked = ids.length === boxes.length;
    all.indeterminate = !!ids.length && !all.checked;
    bar.hidden = !ids.length;
    bar.replaceChildren(h('strong', {}, '已选 ' + ids.length + ' 台'));
    if (view === 'archived') {
      bar.append(h('button', { onclick: guard(() => restore(ids)) }, '恢复并移出排除名单'));
      return;
    }
    const cols = d.cols.filter(c => c.edit);
    const field = h('select', { 'aria-label': '批量编辑字段', onchange: choose },
      cols.map(c => h('option', { value: c.k }, c.label)));
    const editor = h('div', { class: 'row' });
    let input;
    function choose() {
      const col = cols.find(c => c.k === field.value);
      input = col.options ? h('select', {}, col.options.map(v => h('option', {}, v))) :
        h('input', { list: listFor(col.k), placeholder: '输入新值，留空清除' });
      editor.replaceChildren(input);
      if (listFor(col.k) === 'reasons') {
        editor.append(h('select', { onchange: e => { input.value = e.target.value; } },
          h('option', { value: '' }, '套用常用原因'), Array.from($('#reasons').options, o => h('option', {}, o.value))));
      }
    }
    choose();
    bar.append(field, editor, h('button', { onclick: () => {
      const changes = { [field.value]: input.value.trim() };
      confirmAction('批量设置 ' + ids.length + ' 台', [h('p', {}, field.selectedOptions[0].textContent + ' → ' + (changes[field.value] || '清空'))],
        '确认修改', async () => { await api('/api/batch_edit', { view, ids, changes }); reload(); });
    } }, '批量设置'));
    if (view === 'ledger') bar.append(h('button', { onclick: () => archiveHosts(ids, reload) }, '归档下线'));
    if (view === 'cloud') bar.append(h('button', { onclick: () =>
      confirmAction('永久删除 ' + ids.length + ' 条异常记录？', [], '确认删除', async () => {
        await api('/api/cloud/delete', { ips: ids });
        reload();
      }) }, '删除记录'));
  }
  return { bar, head: h('th', {}, all), cells: boxes.map((box, i) => h('td', { class: 'nw' }, box,
    view === 'archived' && h('button', { title: '同时移出排除名单', onclick: guard(() => restore([d.rows[i].ip])) }, '恢复'))) };
}

let refreshReport = null, nextFilters = null;
function reportCard(data) {
  const output = h('div'), period = h('input', { value: data.period, 'aria-label': '周报周期' });
  let mode = 'table', seq = 0;
  function paint() {
    const table = mode === 'table';
    const preview = h('div', { class: 'wrap report' }, h('table', {},
      h('thead', {}, h('tr', {}, ['周期', '平台', '总数', '在线', '异常', '在线率', '原因'].map(t => h('th', {}, t)))),
      h('tbody', {}, data.table_rows.map(row => h('tr', {}, row.map(v => h('td', {}, v)))))));
    output.replaceChildren(segment([['table', '周报表格行'], ['text', '完整文字版']], mode, k => { mode = k; paint(); }),
      table ? preview : h('pre', {}, data.text),
      h('button', { class: 'primary', onclick: () => copy(table ? data.table_text : data.text) },
        table ? '复制表格行（Tab 分隔）' : '复制完整文字版'));
    for (const message of data.report_warnings) output.append(h('p', { class: 'note' }, message));
    if (data.unclassified_offline) output.append(h('p', { class: 'note' }, data.unclassified_offline + ' 台离线主机未分类 ',
      h('button', { class: 'link', onclick: () => {
        nextFilters = { status: '离线', offline_category: '未分类' };
        sub = 'ledger';
        go('hosts');
      } }, '去台账分类')));
  }
  refreshReport = async () => {
    const current = ++seq;
    output.replaceChildren('刷新中…');
    try {
      const result = await api('/api/home?' + qs({ day: data.day, period: period.value }));
      if (current !== seq) return;
      data = result;
      paint();
    } catch (e) { if (current === seq) output.replaceChildren(e.message); }
  };
  period.oninput = refreshReport;
  paint();
  return h('div', { class: 'card' }, h('div', { class: 'head' }, h('h2', {}, '周报'), period), output);
}

// ---------- 通用表格 ----------
const GOOD = ['在线', '已安装', '已恢复'], BAD = ['离线', '未安装', '持续异常', '新增离线', '未纳管', '安骑士未见', '安骑士离线', '实例已关机'], WARN = ['已恢复待确认', '待确认下线'];
const badge = v => h('span', { class: 'badge ' + (GOOD.includes(v) ? 'good' : BAD.includes(v) ? 'bad' : WARN.includes(v) ? 'warn' : '') }, v);
const ipLink = ip => h('button', { class: 'ip', onclick: () => showHost(ip) }, ip);
function editable(td, row, col, view) {
  const start = () => {
    if (td.firstElementChild) return;
    const old = row[col.k] ?? '';
    const input = col.options ? h('select', {}, col.options.map(o => h('option', { selected: o === old }, o))) :
      listFor(col.k) && !old.includes('\n') ? h('input', { list: listFor(col.k) }) : h('textarea', { rows: 2 });
    if (!col.options) input.value = old;
    let done = false;
    const finish = async save => {
      if (done) return;
      done = true;
      const v = input.value.trim();
      if (save && v !== old) {
        try {
          await api('/api/edit', { view, id: row.id, field: col.k, value: v });
          row[col.k] = v;
          td.title = v;
          if (tab === 'weekly') refreshReport?.();
          if (listFor(col.k)) guard(suggestions)();
          toast('已保存');
        } catch (e) { toast('未保存：' + e.message); }
      }
      td.replaceChildren(row[col.k] ?? '');
    };
    input.addEventListener('blur', () => finish(true));
    input.addEventListener('keydown', e => {
      e.stopPropagation();
      if (e.key === 'Escape') finish(false);
      if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); input.blur(); }
    });
    if (col.options) input.addEventListener('change', () => input.blur());
    td.replaceChildren(input);
    input.focus();
  };
  td.addEventListener('click', start);
  td.addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); start(); } });
}
function cell(row, c, view) {
  const v = row[c.k];
  if (c.edit) {
    const td = h('td', { title: v, class: 'edit' + (c.k.startsWith('offline_') ? ' concise' + (row.status === '在线' ? ' muted' : '') : ''), tabindex: 0, 'aria-label': '编辑' + c.label }, v ?? '');
    editable(td, row, c, view);
    return td;
  }
  if (c.k === 'excluded') return h('td', {}, v ? '是' : '否');
  if (c.k === 'ip') return h('td', { class: 'nw' }, v ? ipLink(v) : '—');
  if (['status', 'state', 'asset_status', 'finding', 'kind', 'action'].includes(c.k) && v) return h('td', {}, badge(v));
  return h('td', { class: /_seen|_date|last_online|created_at|platform|hostname/.test(c.k) ? 'nw' : null }, v ?? '');
}
function listing(view, opt = {}) {
  const st = { q: '', filters: opt.filters || {}, page: 0 };
  const selects = h('div', { class: 'row' }), body = h('div');
  let timer, seq = 0;
  const search = h('input', { type: 'search', placeholder: opt.hint || '搜索 IP、主机名、责任人', 'aria-label': '搜索', oninput: () => { clearTimeout(timer); timer = setTimeout(() => { st.q = search.value; st.page = 0; load(); }, 250); } });
  const load = guard(async () => {
    const my = ++seq;
    const d = await api('/api/view?' + qs({ view, type: opt.type, q: st.q, page: st.page, filters: JSON.stringify(st.filters) }));
    if (my !== seq) return;
    for (const f of d.filters) {
      const selected = st.filters[f.k];
      if (selected && !f.options.some(([v]) => v === selected)) f.options.push([selected, 0]);
    }
    selects.replaceChildren(...d.filters.map(f => h('select', { 'aria-label': f.label, onchange: e => { st.filters[f.k] = e.target.value; st.page = 0; load(); } },
      h('option', { value: '' }, '全部' + f.label), f.options.map(([v, n]) => h('option', { value: v, selected: st.filters[f.k] === v }, `${v}（${n}）`)))));
    const pages = Math.ceil(d.total / d.size);
    const go = n => () => { st.page += n; load(); };
    if (!d.rows.length && st.page) { st.page--; return load(); }
    const pick = selection(view, d, () => { guard(suggestions)(); load(); });
    body.replaceChildren(pick.bar, d.rows.length ? h('div', { class: 'wrap' }, h('table', {}, h('thead', {}, h('tr', {}, pick.head, d.cols.map(c => h('th', {}, c.label)))),
      h('tbody', {}, d.rows.map((r, i) => h('tr', {}, pick.cells[i], d.cols.map(c => cell(r, c, view))))))) : h('div', { class: 'wrap empty' }, opt.empty || '没有符合条件的记录'),
      h('div', { class: 'pager' }, `共 ${d.total} 条`, pages > 1 && h('div', { class: 'row' }, h('button', { disabled: !st.page, onclick: go(-1) }, '上一页'), `${st.page + 1} / ${pages}`, h('button', { disabled: st.page + 1 >= pages, onclick: go(1) }, '下一页'))));
  });
  load();
  return h('div', {}, h('div', { class: 'tools' }, search, selects, h('div', { class: 'end' }, view === 'ledger' && h('button', { onclick: () => normalize(() => { guard(suggestions)(); load(); }) }, '整理冗长原因'), opt.actions,
    h('button', { onclick: () => exportFile({ kind: 'view', view, q: st.q, filters: st.filters, type: opt.type }) }, opt.exportLabel || '导出当前筛选'))), body);
}
const segment = (items, cur, fn) => h('div', { class: 'seg', role: 'tablist' }, items.map(([k, label, n]) =>
  h('button', { role: 'tab', 'aria-selected': String(k === cur), onclick: () => fn(k) }, label, n != null && h('small', {}, n))));

// ---------- 单机档案 ----------
function closeDrawer() { $('#drawer').hidden = $('#shade').hidden = true; }
$('#shade').addEventListener('click', closeDrawer);
addEventListener('keydown', e => { if (e.key === 'Escape') closeDrawer(); });
const defs = o => h('dl', {}, Object.entries(o).filter(([, v]) => v != null && v !== '').map(([k, v]) => [h('dt', {}, k), h('dd', {}, v)]));
const showHost = guard(async ip => {
  const d = await api('/api/host?' + qs({ ip })), s = [];
  const add = (title, ...k) => s.push(h('section', {}, h('h2', {}, title), ...k));
  if (d.excluded) add('排除名单', h('p', { class: 'sub' }, d.excluded.note || '此 IP 不参与统计'));
  d.archived.forEach(a => add('已归档', defs({ 日期: a.archived_date, 原因: a.reason })));
  d.assets.forEach(a => {
    const note = h('dd', { class: 'edit' });
    const box = h('textarea', { rows: 2, style: 'width:100%', placeholder: '备注（导入更新时保留）', onchange: guard(async () => { await api('/api/edit', { view: 'asset', id: a.id, field: 'remark', value: box.value }); toast('已保存'); }) });
    box.value = a.remark || '';
    note.append(box);
    add('CMDB · ' + a.asset_type, defs({ 名称: a.name, 状态: a.asset_status, 业务名称: a.business_name, 应用负责人: a.app_owner, 开发负责人: a.dev_owner, 部门: a.dept, 区域: a.zone, 位置: a.site_or_cloud, 优先级: a.priority, 系统: a.os_version, 带外IP: a.oob_ip, 重启窗口: a.reboot_window }),
      h('div', { style: 'margin-top:10px' }, box),
      a.asset_status === '待确认下线' && h('button', { style: 'margin-top:8px', onclick: guard(async () => { await api('/api/edit', { view: 'asset', id: a.id, field: 'asset_status', value: '下线' }); showHost(ip); }) }, '确认下线'),
      h('details', {}, h('summary', {}, '原表全部字段'), defs(a.raw)),
      a.changes.length > 0 && h('details', {}, h('summary', {}, `变更记录 ${a.changes.length} 条`), defs(Object.fromEntries(a.changes.map((c, i) => [c.created_at.slice(0, 10) + ' '.repeat(i), `${c.action} ${c.field || ''} ${c.field ? (c.old_value || '空') + ' → ' + (c.new_value || '空') : ''}`])))));
  });
  if (!d.assets.length) add('CMDB', h('p', { class: 'sub' }, '查无此 IP'));
  if (d.host) add('主机安全', defs({ 状态: badge(d.host.status), 平台: ({ '新': '亚信信舱', '旧': '安全狗', '新+旧': '亚信信舱 + 安全狗' })[d.host.platform], 主机名: d.host.hostname, 工作组: d.host.grp, 最后在线: d.host.last_online, 首次纳管: d.host.first_date, 离线周数: `连续 ${d.host.off_streak}，累计 ${d.host.off_total}`, 离线分类: d.host.offline_category, 离线说明: d.host.offline_reason, 负责人: d.host.owner, 备注: d.host.remark }),
    h('button', { onclick: () => archiveHosts([d.host.ip], render) }, '归档下线'));
  if (d.cloud) add('云上安骑士', defs({ 状态: badge(d.cloud.state), 实例: d.cloud.name, 客户端: d.cloud.client_status, 服务器: d.cloud.server_status, VPC: d.cloud.vpc, 数据日期: d.cloud.check_date }));
  if (!d.host && !d.cloud) add('主机安全', h('p', { class: 'sub' }, '未纳管'));
  if (d.migration) { const m = d.migration; add('亚信信舱迁移', defs({ 状态: badge(m.state), 批次: m.batch, 计划完成: m.plan_done, 安装时间: m.install_time, 迁移问题: m.migration_issue, 处理进展: m.progress, 计划安装: m.planned_date, 通知状态: m.notify_status })); }
  if (d.anomaly) { const a = d.anomaly; add('云上异常跟踪', defs({ 类型: a.kind, 状态: badge(a.status), 首次登记: a.first_seen, 最近确认: a.last_seen, 原因: a.reason, 处理进展: a.progress, 备注: a.remark })); }
  if (d.traces.length) add('离线轨迹', h('table', {}, h('tbody', {}, d.traces.map(t => h('tr', {}, h('td', { class: 'nw' }, t.check_date), h('td', {}, t.kind), h('td', { class: 'nw' }, t.days == null ? '' : t.days + ' 天'), h('td', {}, t.reason || ''))))));
  $('#drawer').replaceChildren(h('div', { class: 'head' }, h('h2', { style: 'font-size:18px' }, ip), h('button', { onclick: closeDrawer }, '关闭')), ...s);
  $('#drawer').hidden = $('#shade').hidden = false;
  $('#drawer').scrollTop = 0;
});

// ---------- 趋势图 ----------
function trend(weeks) {
  const W = 1100, H = 190, L = 46, R = 60, T = 16, B = 26, NS = 'http://www.w3.org/2000/svg';
  const s = (t, a, txt) => { const e = document.createElementNS(NS, t); for (const k in a) e.setAttribute(k, a[k]); if (txt != null) e.textContent = txt; return e; };
  const v = weeks.map(w => w.rate * 100), lo = Math.max(0, Math.floor((Math.min(...v) - 2) / 5) * 5), hi = Math.min(100, Math.ceil((Math.max(...v) + 2) / 5) * 5);
  const t0 = +new Date(weeks[0].check_date), span = +new Date(weeks[weeks.length - 1].check_date) - t0 || 1;
  const x = i => L + (+new Date(weeks[i].check_date) - t0) / span * (W - L - R), y = n => T + (hi - n) / (hi - lo) * (H - T - B);
  const svg = s('svg', { viewBox: `0 0 ${W} ${H}`, role: 'img', 'aria-label': '历次在线率趋势' });
  for (let g = lo; g <= hi; g += 5) svg.append(s('line', { x1: L, x2: W - R, y1: y(g), y2: y(g), stroke: g === lo ? 'var(--axis)' : 'var(--line)' }), s('text', { x: L - 8, y: y(g) + 4, 'text-anchor': 'end' }, g + '%'));
  let lastX = -99;
  weeks.forEach((w, i) => { if (x(i) - lastX > 62) { svg.append(s('text', { x: x(i), y: H - 6, 'text-anchor': 'middle' }, w.check_date.slice(5))); lastX = x(i); } });
  svg.append(s('path', { d: v.map((n, i) => (i ? 'L' : 'M') + x(i) + ' ' + y(n)).join(''), fill: 'none', stroke: 'var(--blue)', 'stroke-width': 2, 'stroke-linejoin': 'round', 'stroke-linecap': 'round' }));
  const end = v.length - 1;
  const hair = s('line', { y1: T, y2: H - B, stroke: 'var(--axis)', visibility: 'hidden' });
  const dot = s('circle', { r: 5, fill: 'var(--blue)', stroke: 'var(--card)', 'stroke-width': 2, cx: x(end), cy: y(v[end]) });
  svg.append(hair, dot, s('text', { x: x(end) + 10, y: y(v[end]) + 4, style: 'fill:var(--ink);font-weight:600' }, v[end].toFixed(1) + '%'));
  const tip = h('div', { class: 'tip', hidden: true }), box = h('div', { class: 'chart' }, svg, tip);
  box.addEventListener('pointermove', e => {
    const r = svg.getBoundingClientRect(), k = Math.min(r.width / W, r.height / H), off = (r.width - W * k) / 2, px = (e.clientX - r.left - off) / k;
    let i = 0;
    weeks.forEach((_, j) => { if (Math.abs(x(j) - px) < Math.abs(x(i) - px)) i = j; });
    hair.setAttribute('x1', x(i)); hair.setAttribute('x2', x(i)); hair.setAttribute('visibility', 'visible');
    dot.setAttribute('cx', x(i)); dot.setAttribute('cy', y(v[i]));
    tip.textContent = `${weeks[i].check_date}　在线率 ${pct(weeks[i].rate)}　在线 ${weeks[i].online} / ${weeks[i].total}`;
    tip.hidden = false;
    tip.style.left = Math.min(Math.max(off + x(i) * k - tip.offsetWidth / 2, 0), r.width - tip.offsetWidth) + 'px';
    tip.style.top = '-14px';
  });
  box.addEventListener('pointerleave', () => { tip.hidden = true; hair.setAttribute('visibility', 'hidden'); dot.setAttribute('cx', x(end)); dot.setAttribute('cy', y(v[end])); });
  return box;
}

// ---------- 四个页面 ----------
const kpi = (label, value, sub) => h('div', { class: 'card kpi' }, h('span', {}, label), h('b', {}, value), h('span', {}, sub));
async function pageWeekly() {
  const d = await api('/api/home'), c = d.current, p = d.previous, m = d.migration, k = d.cloud;
  setEnv(d.profile);
  await suggestions();
  const drop = h('div', { class: 'card' }, dropzone('拖入本周导出文件', '主机列表 .zip / 两张 .xlsx，以及云上安骑士导出，可一起拖入', 'weekly'));
  if (!c && !k) return [h('div', { class: 'card' }, h('h2', {}, '还没有数据'), h('p', { class: 'sub' }, '第一次使用，请先导入历史台账。'), h('button', { class: 'primary', onclick: () => go('data') }, '去初始化')), drop];
  const groups = {};
  d.new_offline.forEach(r => (groups[r.grp || '未分组'] ||= []).push(r));
  const reason = { k: 'offline_reason', label: '离线原因', edit: true };
  return [
    h('div', { class: 'kpis' },
      kpi('总纳管', c ? c.total : '—', c ? `在线率 ${pct(c.rate)} · ${d.day}` : ''),
      kpi('在线率较上次', c && p ? sign(+((c.rate - p.rate) * 100).toFixed(1)) + ' 点' : '—', c && p ? `在线 ${sign(c.online - p.online)} 台，离线 ${sign(c.offline - p.offline)} 台` : ''),
      kpi('信舱迁移完成率', m ? pct(m.rate) : '—', m ? `已装 ${m.installed} / ${m.total}` : ''),
      kpi('云上异常', d.cloud_open, k ? `共 ${k.total} 台，在线 ${k.online} · ${k.check_date}` : '未导入安骑士数据')),
    drop,
    d.weeks.length > 1 && h('div', { class: 'card' }, h('h2', {}, '在线率趋势'), trend(d.weeks), h('details', {}, h('summary', {}, '历次数据'), h('div', { class: 'scroll' }, h('table', {},
      h('thead', {}, h('tr', {}, ['日期', '总纳管', '在线', '离线', '在线率', '新增离线', '恢复在线'].map(t => h('th', {}, t)))),
      h('tbody', {}, [...d.weeks].reverse().map(w => h('tr', {}, [w.check_date, w.total, w.online, w.offline, pct(w.rate), w.new_offline, w.recovered].map(t => h('td', {}, t ?? ''))))))))),
    h('div', { class: 'two' },
      reportCard(d),
      h('div', { class: 'card' }, h('h2', {}, `本周新增离线 ${d.new_offline.length} 台`),
        d.new_offline.length > 0 && h('p', { class: 'sub' }, '点击最后两列可编辑离线分类和说明。'), d.new_offline.length ? Object.entries(groups).map(([g, rows]) => h('div', {}, h('p', { class: 'sub' }, `${g} · ${rows.length} 台`),
        h('table', {}, h('tbody', {}, rows.map(r => { r.id = r.ip; return h('tr', {}, h('td', { class: 'nw' }, ipLink(r.ip)), h('td', {}, [r.business, r.cmdb_owner].filter(Boolean).join(' · ') || '—'), cell(r, { k: 'offline_category', label: '离线分类', edit: true }, 'ledger'), cell(r, reason, 'ledger')); }))))) : h('p', { class: 'sub' }, '没有新增离线。')))
  ];
}
let sub = 'ledger', cm = 'all';
async function pageHosts() {
  const filters = nextFilters;
  nextFilters = null;
  await suggestions();
  const act = {
    ledger: h('button', { onclick: () => exportFile({ kind: 'ledger' }) }, '导出整本台账'),
    migration: h('button', { onclick: () => exportFile({ kind: 'migration' }) }, '导出整本台账'),
    cloud: h('button', { onclick: manual }, '手工登记')
  };
  return [segment([['ledger', '离线与纳管台账'], ['migration', '信舱迁移进度'], ['cloud', '云上异常跟踪'], ['archived', '已归档下线'], ['traces', '历史离线留痕']], sub, k => { sub = k; render(); }),
    listing(sub, { filters, actions: act[sub], exportLabel: sub === 'migration' ? '导出催装清单' : null })];
}
function manual() {
  const t = h('textarea', { rows: 6, style: 'width:100%', placeholder: 'IP，主机名，系统，类型' }), d = h('input', { type: 'date', value: new Date(Date.now() - new Date().getTimezoneOffset() * 6e4).toISOString().slice(0, 10) });
  open(h('h2', {}, '手工登记云上异常'), h('p', { class: 'sub' }, '每行一台，可直接从表格粘贴。类型留空按“云上离线”。'), t, h('label', { class: 'row sub', style: 'margin-top:10px' }, '确认日期', d),
    h('div', { class: 'acts' }, cancel(), h('button', { class: 'primary', onclick: guard(async () => { const r = await api('/api/anomaly', { lines: t.value, day: d.value }); dialog.close(); toast(`新增 ${r.added} 条，更新 ${r.updated} 条`); render(); }) }, '登记')));
}
async function pageCmdb() {
  const d = await api('/api/cmdb'), total = d.types.reduce((n, t) => n + t.count, 0);
  const imp = () => open(h('h2', {}, '导入更新 CMDB'), dropzone('拖入全量资产汇总', '整本或单张子表都可以，先看差异再入库', 'cmdb'), h('div', { class: 'acts' }, cancel()));
  if (!total) return [h('div', { class: 'card' }, h('h2', {}, '还没有 CMDB 数据'), dropzone('拖入全量资产汇总', '整本或单张子表都可以', 'cmdb'))];
  const set = k => { cm = k; render(); };
  const link = ['blind', 'blind_cloud', 'shadow', 'mismatch', 'changes'].includes(cm);
  const note = {
    blind: 'CMDB 在线的云下、开发测试和香港服务器，在亚信信舱和安全狗里都没有找到。',
    blind_cloud: d.cloud_ready ? 'CMDB 在线的云上服务器，在安骑士里未见、离线或已关机。' : '还没有导入云上安骑士数据，暂时无法判断云上盲区。',
    shadow: '主机安全里有，但 CMDB 查无此 IP，需要补录。', mismatch: 'CMDB 登记的状态与主机安全实际情况不一致。', changes: '每次导入更新产生的资产变化。'
  }[cm];
  return [
    segment([['all', '全部', total], ...d.types.map(t => [t.type, t.type, t.count])], cm, set),
    segment([['blind', '云下盲区', d.counts.blind], ['blind_cloud', '云上盲区', d.cloud_ready ? d.counts.blind_cloud : '—'], ['shadow', '未入库主机', d.counts.shadow], ['mismatch', '状态矛盾', d.counts.mismatch], ['changes', '变更日志']], cm, set),
    note && h('p', { class: 'sub' }, note),
    listing(link ? cm : 'cmdb', { type: link || cm === 'all' ? null : cm, hint: '搜索 IP、主机名、业务名、责任人', actions: h('button', { class: 'primary', onclick: imp }, '导入更新') }),
    cm === 'all' && d.summary.length > 0 && h('details', {}, h('summary', {}, '原表「主目录」汇总'), h('div', { class: 'wrap' }, h('table', {}, h('tbody', {}, d.summary.map(r => h('tr', {}, Array.from({ length: Math.max(...d.summary.map(x => x.length)) }, (_, i) => h('td', {}, r[i] ?? ''))))))))
  ];
}
async function pageData() {
  const d = await api('/api/data');
  setEnv(d.profile);
  const ip = h('input', { placeholder: 'IP' }), why = h('input', { placeholder: '说明（可选）' });
  const other = d.profile === 'prod' ? 'test' : 'prod', label = { prod: '生产库', test: '测试库' };
  return [
    h('div', { class: 'card' }, h('h2', {}, d.empty ? '首次初始化' : '导入历史表或排期表'),
      dropzone('把历史文件一起拖进来', '主机纳管台账、迁移进度台账、迁移排期表、全量资产汇总、排除名单 .txt', 'init')),
    h('div', { class: 'two' },
      h('div', { class: 'card' }, h('div', { class: 'head' }, h('h2', {}, `排除名单 ${d.excluded.length} 个`)), h('div', { class: 'row' }, ip, why, h('button', { onclick: guard(async () => { await api('/api/exclude', { ip: ip.value, note: why.value }); render(); }) }, '添加')),
        h('div', { class: 'scroll', style: 'margin-top:12px' }, h('table', {}, h('tbody', {}, d.excluded.map(e => h('tr', {}, h('td', { class: 'nw' }, ipLink(e.ip)), h('td', {}, e.note || ''), h('td', {}, h('button', { class: 'link', onclick: () => ask('移出排除名单', `${e.ip} 从下次导入起会重新参与统计。`, '移出', async () => { await api('/api/exclude', { ip: e.ip, remove: true }); render(); }) }, '移出')))))))),
      h('div', { class: 'card' }, h('div', { class: 'head' }, h('h2', {}, '备份与恢复'), h('button', { onclick: guard(async () => { await api('/api/backup', {}); toast('备份完成'); render(); }) }, '立即备份')),
        d.backups.length ? h('div', { class: 'scroll' }, h('table', {}, h('tbody', {}, d.backups.map(b => h('tr', {}, h('td', {}, b.name.replace(/^(\d{4})(\d\d)(\d\d)-(\d\d)(\d\d)\d\d-\d+-(.*)\.db$/, '$1-$2-$3 $4:$5　$6')), h('td', { class: 'nw' }, (b.size / 1048576).toFixed(1) + ' MB'), h('td', { class: 'nw' }, h('button', { class: 'link', onclick: () => ask('恢复这份备份', '当前数据会先自动备份，再整体替换为所选备份。', '恢复', async () => { await api('/api/restore', { name: b.name }); toast('已恢复'); render(); }) }, '恢复'))))))) : h('p', { class: 'sub' }, '每次导入前会自动备份。'))),
    h('div', { class: 'card' }, h('h2', {}, '导出旧格式台账'), h('div', { class: 'row' }, h('button', { onclick: () => exportFile({ kind: 'ledger' }) }, '主机纳管台账.xlsx'), h('button', { onclick: () => exportFile({ kind: 'migration' }) }, '迁移进度台账.xlsx'))),
    h('div', { class: 'card' }, h('div', { class: 'head' }, h('h2', {}, '当前：' + label[d.profile]), h('button', { onclick: () => ask('切换到' + label[other], '两套数据完全独立，互不影响。', '切换', async () => { await api('/api/profile', { profile: other }); render(); }) }, '切换到' + label[other])), h('p', { class: 'sub' }, d.dir),
      d.batches.length > 0 && h('details', {}, h('summary', {}, '最近导入'), h('table', {}, h('tbody', {}, d.batches.map(b => h('tr', {}, h('td', { class: 'nw' }, b.created_at), h('td', {}, { weekly: '周检', cmdb: 'CMDB', init: '初始化' }[b.kind]), h('td', {}, b.files)))))))
  ];
}
const setEnv = p => { $('#env').textContent = p === 'test' ? '测试库' : ''; };
const PAGES = { weekly: ['每周五周检', pageWeekly], hosts: ['纳管与迁移', pageHosts], cmdb: ['CMDB 资产', pageCmdb], data: ['数据与初始化', pageData] };
let tab = 'weekly', turn = 0;
function go(k) { tab = k; closeDrawer(); render(); scrollTo(0, 0); }
async function render() {
  if (!['weekly', 'hosts'].includes(tab)) {
    $('#categories')?.remove();
    $('#reasons')?.remove();
    refreshReport = null;
  }
  const my = ++turn;
  $('#tabs').replaceChildren(...Object.entries(PAGES).map(([k, [t]]) => h('button', { role: 'tab', 'aria-selected': String(k === tab), onclick: () => go(k) }, t)));
  let kids;
  try { kids = await PAGES[tab][1](); } catch (e) { kids = [h('div', { class: 'card empty' }, e.message)]; }
  if (my === turn) $('#page').replaceChildren(...kids.flat().filter(Boolean));
}
render();
