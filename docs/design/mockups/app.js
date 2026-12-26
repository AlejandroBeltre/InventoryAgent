/* Mockup engine: language, theme, role, state switching; shell; form, table and dialog helpers.
   Vanilla JS, no network. Strings come only from window.COPY (copy.js). Static: nothing is saved. */
(function () {
  'use strict';
  var COPY = window.COPY, LOC = { en: 'en-US', es: 'es-419' }, CURRENCY = 'DOP', TENANT = 'Distribuidora Costa Norte', USER = 'maria.perez@costanorte.example';
  /* Review-bar choices persist across pages via window.P (copy.js): window.name plus localStorage. */
  function ls(k, d) { return window.P.get(k, d); }
  function lsSet(k, v) { window.P.set(k, v); }
  var S = {
    lang: ls('lang', (navigator.language || 'en').slice(0, 2) === 'es' ? 'es' : 'en'),
    theme: ls('theme', window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light'),
    role: ls('role', 'admin'), state: ls('state', 'default'), density: ls('density', 'comfortable'), logo: ls('logo', 'a')
  };
  var L = { form: {}, errors: {}, filters: {}, sort: null, page: 0, pageSize: 5, dirty: false, formError: null };
  var O = null, D = null, A = { S: S, L: L, data: window.DATA };

  function loc() { return LOC[S.lang]; }
  A.loc = loc;
  function esc(s) { return String(s == null ? '' : s).replace(/[&<>"]/g, function (c) { return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]; }); }
  A.esc = esc;
  function fmtNum(n, o) { return new Intl.NumberFormat(loc(), o).format(n); }
  A.num = fmtNum;
  A.dateTime = function (iso) { return new Intl.DateTimeFormat(loc(), { dateStyle: 'medium', timeStyle: 'short', timeZone: 'America/Santo_Domingo' }).format(new Date(iso)); };
  A.money = function (n) { return fmtNum(n, { style: 'currency', currency: CURRENCY }); };
  A.date = function (iso) { if (!iso) return '\u2014'; return new Intl.DateTimeFormat(loc(), { dateStyle: 'medium', timeZone: 'UTC' }).format(new Date(iso + 'T00:00:00Z')); };
  function fmt(str, p) {
    p = p || {};
    str = str.replace(/\{(\w+),\s*plural,\s*one\s*\{([^{}]*)\}\s*other\s*\{([^{}]*)\}\s*\}/g, function (m, v, one, other) {
      var n = Number(p[v]); var s = new Intl.PluralRules(loc()).select(n) === 'one' ? one : other;
      return s.replace(/#/g, fmtNum(n));
    });
    return str.replace(/\{(\w+)\}/g, function (m, k) { return k in p ? p[k] : m; });
  }
  function t(k, p) { var s = COPY[S.lang][k]; return s === undefined ? '\u27E6' + k + '\u27E7' : fmt(s, p); }
  A.t = t;
  function canEdit() { return S.role === 'admin' || S.role === 'buyer'; }
  function ctx() { return { role: S.role, canEdit: canEdit(), offline: S.state === 'offline', empty: S.state === 'empty', state: S.state }; }
  A.ctx = ctx;

  /* ---------- small html helpers ---------- */
  /* Material Symbols (Outlined). Owner-approved external font for the mockups; the real app self-hosts it. Icons are decorative (aria-hidden);
     the text alternative is always an aria-label, visible text or a visually hidden label. If the font fails to load, html.no-icons hides them. */
  var ICON = { danger: 'error', warning: 'warning', success: 'check_circle', info: 'info', neutral: 'circle' };
  function icon(name) { return '<span class="mi" aria-hidden="true">' + name + '</span>'; }
  A.icon = icon;
  A.iconBtn = function (name, label, o) {
    o = o || {}; var dis = o.disabled || (o.write && S.state === 'offline');
    return '<button type="' + (o.type || 'button') + '" class="btn btn-icon ' + (o.kind ? 'btn-' + o.kind : 'btn-quiet') + '" title="' + esc(label) + '" aria-label="' + esc(label) + '"' + (o.pressed != null ? ' aria-pressed="' + o.pressed + '"' : '') +
      (o.act ? ' data-act="' + o.act + '"' : '') + (o.id ? ' id="' + o.id + '"' : '') + (dis ? ' aria-disabled="true"' : '') + (o.data || '') + '>' + icon(name) + '<span class="ibt" aria-hidden="true">' + esc(o.short || label) + '</span></button>';
  };
  /* Units: controlled list (S2-21). The UI always shows a unit next to a quantity and "N stock units per pack unit", never a bare pack number. */
  function cap(s) { return s.charAt(0).toUpperCase() + s.slice(1); }
  A.unit = function (code, count) { return t('unit.' + code, { count: count == null ? 1 : count }); };
  A.unitName = function (code) { return cap(A.unit(code, 1)); };
  A.unitGroups = function (kinds) {
    return kinds.map(function (k) { return [t('unit.kind.' + k), A.data.units.filter(function (u) { return u.kind === k; }).map(function (u) { return [u.code, A.unitName(u.code) + (k === 'weight' || k === 'volume' ? ' (' + t('unit.' + u.code + '.abbr') + ')' : '')]; })]; });
  };
  /* Quantities are exact decimals (Q19): QTY.decimals places at most, more is refused and never rounded. One constant, so the default is cheap to change. */
  var QTY = { decimals: 3, max: '99999999999.999' }, QTY_RE = /^-?\d+(\.\d+)?$/;
  A.QTY = QTY;
  A.isQty = function (s) { s = String(s == null ? '' : s).trim(); return QTY_RE.test(s) && (s.split('.')[1] || '').length <= QTY.decimals && Math.abs(+s) <= +QTY.max; };
  /* Live line under a quantity field: reads the value back with its unit, so 1.500 typed for fifteen hundred is noticed. */
  function readsAs(f, v) { var it = f.unitOf ? A.data.itemById(+f.unitOf(L.form)) : null; return it && A.isQty(v) && +v !== 0 && !(f.positive && +v < 0) ? t('hint.quantity_reads_as', { quantity: A.qty(it.id, +v) }) : ''; }
  var READS = {};
  A.netLabel = function (it) { return it.netQty ? t('net.label', { qty: A.num(it.netQty), unit: t('unit.' + it.netUnit + '.abbr') }) : '\u2014'; };
  A.qty = function (itemId, n) { var it = A.data.itemById(itemId); return A.num(n) + ' ' + A.unit(it.stockUnit, n); };
  A.packLabel = function (p) { var it = A.data.itemById(p.itemId); return t('pack.label', { qty: A.num(p.pack), stockUnit: A.unit(it.stockUnit, p.pack), packUnit: A.unit(p.packUnit, 1) }); };
  A.pill = function (kind, text) { return '<span class="badge badge-' + kind + '">' + text + '</span>'; };
  A.banner = function (kind, title, body, o) {
    o = o || {};
    return '<div class="banner banner-' + kind + '"' + (o.id ? ' id="' + o.id + '" tabindex="-1"' : '') + ' role="' + (o.role || (kind === 'danger' ? 'alert' : 'status')) + '">' + icon(ICON[kind]).replace('class="mi"', 'class="mi ico"') + '<div>' +
      (title ? '<h3>' + title + '</h3>' : '') + (body ? '<p>' + body + '</p>' : '') + (o.extra || '') + '</div></div>';
  };
  A.badge = function (kind, text, help) { return '<span class="badge badge-' + kind + '"' + (help ? ' title="' + esc(help) + '"' : '') + '>' + icon(ICON[kind]) + text + '</span>'; };
  A.tierBadge = function (it) {
    var out = '', tr = it.tier;
    if (tr === 0) out = A.badge('danger', t('badge.insufficient'), t('badge.insufficient_help')) + '<span class="sr-only"> INSUFFICIENT_DATA</span>';
    else out = A.badge(tr === 1 ? 'warning' : 'info', t('badge.tier_label', { n: tr, name: t('badge.tier.' + tr) }), t('badge.tier_help.' + tr));
    if (tr === 1) out += ' ' + A.badge('warning', t('badge.low_confidence'));
    if (it.stale) out += ' ' + A.badge('warning', t('badge.stale'), t('badge.stale_help', { date: A.date(it.lastData) }));
    if (it.demotedFrom != null) out += ' ' + A.badge('warning', t('badge.demoted', { from: it.demotedFrom }));
    return out;
  };
  A.btn = function (label, o) {
    o = o || {}; var dis = o.disabled || (o.write && S.state === 'offline');
    return '<button type="' + (o.type || 'button') + '" class="btn ' + (o.kind ? 'btn-' + o.kind : '') + '"' + (o.act ? ' data-act="' + o.act + '"' : '') + (o.id ? ' id="' + o.id + '"' : '') +
      (dis ? ' aria-disabled="true"' : '') + (o.data || '') + '>' + (o.icon ? icon(o.icon) : '') + label + '</button>';
  };
  A.skeleton = function () { return '<div aria-busy="true"><p class="sr-only" role="status">' + t('state.loading') + '</p><div aria-hidden="true">' + '<div class="skel" style="width:30%"></div><div class="skel"></div><div class="skel"></div><div class="skel"></div><div class="skel" style="width:70%"></div></div></div>'; };
  A.empty = function (title, body, actions) { return '<div class="empty"><h2>' + title + '</h2><p>' + body + '</p>' + (actions || '') + '</div>'; };
  A.loadFailed = function () {
    return A.banner('danger', t('state.load_failed_title'), t('state.load_failed_body'), { extra: '<p class="muted"><span class="code">' + t('common.error_code', { code: 'server_error' }) + '</span> <span class="code">' + t('common.request_id', { id: 'req_8f3a21c9' }) + '</span></p><p>' + A.btn(t('common.retry'), { act: 'retry' }) + '</p>' });
  };
  A.forbidden = function () {
    return '<h1>' + t('state.forbidden_title') + '</h1>' + A.banner('warning', '', t('state.forbidden_body', { role: t('role.' + S.role) }), { role: 'alert', extra: '<p class="muted"><span class="code">' + t('common.error_code', { code: 'forbidden' }) + '</span></p>' });
  };
  A.toast = function (key) {
    var box = document.getElementById('toasts'), d = document.createElement('div'); d.className = 'toast'; d.textContent = t(key); box.appendChild(d);
    setTimeout(function () { if (d.parentNode) d.parentNode.removeChild(d); }, 4000);
  };
  A.download = function (name, text) {
    var a = document.createElement('a'); a.href = URL.createObjectURL(new Blob(['\uFEFF' + text], { type: 'text/csv;charset=utf-8' })); a.download = name; document.body.appendChild(a); a.click(); document.body.removeChild(a);
  };
  A.readonlyNotice = function () { return canEdit() ? '' : A.banner('info', '', t('common.read_only_notice', { role: t('role.' + S.role) })); };
  A.locationNote = function () { return '<p class="hint">' + t('common.default_location_note', { location: 'PRINCIPAL' }) + '</p>'; };

  /* ---------- forms ---------- */
  A.field = function (f, vals) {
    var v = vals[f.name]; if (v == null) v = f.type === 'checkbox' ? false : '';
    var id = 'f-' + f.name, er = L.errors[f.name], d = [];
    if (f.hint) d.push('h-' + f.name); if (er) d.push('e-' + f.name);
    var lbl = t(f.label) + (f.req ? ' <span class="req" aria-hidden="true">*</span><span class="sr-only"> (' + t('a11y.required') + ')</span>' : '');
    var attrs = ' id="' + id + '" data-f="' + f.name + '"' + (d.length ? ' aria-describedby="' + d.join(' ') + '"' : '') + (er ? ' aria-invalid="true"' : '') + (f.req ? ' aria-required="true"' : '') + (f.disabled ? ' disabled' : '');
    var ctl;
    if (f.type === 'checkbox') {
      return '<div class="field"><div class="check"><input type="checkbox"' + attrs + (v ? ' checked' : '') + '><div><label for="' + id + '">' + t(f.label) + '</label>' + (f.hint ? '<p class="hint" id="h-' + f.name + '">' + t(f.hint) + '</p>' : '') + '</div></div></div>';
    }
    if (f.type === 'select' && f.groups) {
      ctl = '<select class="input"' + attrs + '><option value="">\u2014</option>' + f.groups().map(function (g) { return '<optgroup label="' + esc(g[0]) + '">' + g[1].map(function (o) { return '<option value="' + esc(o[0]) + '"' + (String(v) === String(o[0]) ? ' selected' : '') + '>' + esc(o[1]) + '</option>'; }).join('') + '</optgroup>'; }).join('') + '</select>';
    } else if (f.type === 'select') {
      ctl = '<select class="input"' + attrs + '><option value="">\u2014</option>' + f.opts().map(function (o) { return '<option value="' + esc(o[0]) + '"' + (String(v) === String(o[0]) ? ' selected' : '') + '>' + esc(o[1]) + '</option>'; }).join('') + '</select>';
    } else if (f.type === 'textarea') {
      ctl = '<textarea class="input" rows="3"' + attrs + '>' + esc(v) + '</textarea>';
    } else if (f.type === 'date') {
      ctl = '<input class="input" type="date"' + attrs + ' value="' + esc(v) + '">';
    } else {
      ctl = '<input class="input" type="text"' + (f.type === 'int' ? ' inputmode="numeric"' : (f.type === 'decimal' || f.type === 'qty') ? ' inputmode="decimal"' : '') + attrs + ' value="' + esc(v) + '"' + (f.type === 'text' && f.max ? ' maxlength="' + (f.max + 20) + '"' : '') + ' autocomplete="off">';
    }
    if (f.type === 'qty') READS[f.name] = f;
    return '<div class="field"><label for="' + id + '">' + lbl + '</label>' + ctl + (f.unitOf ? '<p class="reads" id="r-' + f.name + '" aria-live="polite">' + esc(readsAs(f, v)) + '</p>' : '') + (f.hint ? '<p class="hint" id="h-' + f.name + '">' + t(f.hint, { decimals: QTY.decimals }) + '</p>' : '') + (er ? '<p class="err" id="e-' + f.name + '">' + t(er[0], er[1]) + '</p>' : '') + '</div>';
  };
  A.validate = function (fields, vals) {
    var errs = {};
    fields.forEach(function (f) {
      var v = vals[f.name], s = v == null ? '' : String(v).trim(), e = null;
      if (f.type === 'checkbox') return;
      if (s === '') { if (f.req) e = [f.reqKey || 'val.required']; }
      else if (f.type === 'int') { if (!/^[+-]?\d+$/.test(s)) e = ['val.integer']; else if (f.min != null && +s < f.min) e = [f.minKey || 'val.min_integer', { min: f.min }]; }
      else if (f.type === 'qty') {
        if (!QTY_RE.test(s)) e = ['val.decimal_format'];
        else if ((s.split('.')[1] || '').length > QTY.decimals) e = ['val.max_decimals', { max: QTY.decimals }];
        else if (Math.abs(+s) > +QTY.max) e = ['val.max_quantity', { max: fmtNum(+QTY.max) }];
        else if (f.positive && +s <= 0) e = ['val.positive_number'];
        else if (f.min != null && +s < f.min) e = [f.minKey || 'val.min_number', { min: f.min }];
      }
      else if (f.type === 'decimal') { if (!/^\d*\.?\d+$|^-\d*\.?\d+$/.test(s)) e = ['val.number']; else if (f.min != null && +s < f.min) e = ['val.min_number', { min: f.min }]; }
      else if (f.type === 'date') { if (isNaN(Date.parse(s))) e = ['val.date_invalid']; }
      else if (f.type === 'text' || f.type === 'textarea') { if (f.max && s.length > f.max) e = ['val.max_length', { max: f.max }]; }
      if (!e && f.check && (s !== '' || f.always)) e = f.check(vals, s);
      if (e) errs[f.name] = e;
    });
    return errs;
  };
  A.formBlock = function (fields, vals) {
    var n = fields.filter(function (f) { return L.errors[f.name]; }).length, sum = '';
    if (L.formError) sum = A.banner('danger', t('err.' + L.formError), '', { id: 'errsum', extra: '<p class="muted"><span class="code">' + t('common.error_code', { code: L.formError }) + '</span></p>' });
    else if (n) sum = '<div class="banner banner-danger" id="errsum" tabindex="-1" role="alert" aria-label="' + t('a11y.error_summary') + '"><span class="ico" aria-hidden="true">\u2715</span><div><h3>' + t('common.error_summary_title', { count: n }) + '</h3><ul>' +
      fields.filter(function (f) { return L.errors[f.name]; }).map(function (f) { return '<li><a href="#f-' + f.name + '" data-act="focusfield" data-id="f-' + f.name + '">' + t(f.label) + '</a>: ' + t(L.errors[f.name][0], L.errors[f.name][1]) + '</li>'; }).join('') + '</ul></div></div>';
    return sum + '<p class="hint">' + t('common.required_hint') + '</p>' + fields.map(function (f) { return A.field(f, vals); }).join('');
  };
  A.submit = function (fields, vals, done) {
    L.formError = null; var errs = A.validate(fields, vals); L.errors = errs;
    if (Object.keys(errs).length) { refresh('errsum'); return false; }
    if (S.state === 'offline') { L.formError = 'network_error'; refresh('errsum'); return false; }
    if (S.state === 'error') { L.formError = 'server_error'; refresh('errsum'); A.toast('toast.save_failed'); return false; }
    done(); return true;
  };
  A.resetForm = function (vals) { L.form = vals || {}; L.errors = {}; L.formError = null; L.dirty = false; };

  /* ---------- tables ---------- */
  A.table = function (o) {
    var rows = o.rows.slice(), coll = new Intl.Collator(loc(), { numeric: true });
    if (L.sort && L.sort.id === o.id) {
      var c = o.cols.filter(function (x) { return x.k === L.sort.k; })[0];
      if (c) rows.sort(function (a, b) { var va = c.val ? c.val(a) : a[c.k], vb = c.val ? c.val(b) : b[c.k]; var r = typeof va === 'number' && typeof vb === 'number' ? va - vb : coll.compare(String(va == null ? '' : va), String(vb == null ? '' : vb)); return L.sort.dir === 'asc' ? r : -r; });
    }
    var total = rows.length, pages = Math.max(1, Math.ceil(total / L.pageSize)); if (L.page >= pages) L.page = pages - 1;
    var view = rows.slice(L.page * L.pageSize, L.page * L.pageSize + L.pageSize);
    var head = o.cols.map(function (c) {
      var th = '<th scope="col"' + (c.num ? ' class="num"' : '');
      if (c.sort) {
        var on = L.sort && L.sort.id === o.id && L.sort.k === c.k;
        return th + ' aria-sort="' + (on ? (L.sort.dir === 'asc' ? 'ascending' : 'descending') : 'none') + '"><button type="button" data-act="sort" data-id="' + o.id + '" data-k="' + c.k + '">' + t(c.label) + icon(on ? (L.sort.dir === 'asc' ? 'arrow_upward' : 'arrow_downward') : 'swap_vert') + '</button></th>';
      }
      return th + '>' + (c.label ? t(c.label) : '<span class="sr-only">' + t('common.actions') + '</span>') + '</th>';
    }).join('');
    var body = view.map(function (r) { return '<tr>' + o.cols.map(function (c) { return '<td' + (c.num ? ' class="num"' : '') + '>' + (c.html ? c.html(r) : esc(r[c.k])) + '</td>'; }).join('') + '</tr>'; }).join('');
    return '<p role="status" class="muted" id="count">' + t('common.results', { count: total }) + '</p><div class="tablewrap" tabindex="0" role="region" aria-label="' + esc(o.label) + '"><table><caption class="sr-only">' + esc(o.label) + '</caption><thead><tr>' + head + '</tr></thead><tbody>' + body + '</tbody></table></div>' +
      '<div class="pager"><label>' + t('common.rows_per_page') + ' <select class="input autow" data-pagesize id="pagesize">' + [5, 10, 25].map(function (n) { return '<option' + (n === L.pageSize ? ' selected' : '') + '>' + n + '</option>'; }).join('') + '</select></label>' +
      '<span>' + t('common.page_of', { page: L.page + 1, pages: pages }) + '</span><span>' + A.btn(t('common.previous'), { act: 'page', icon: 'chevron_left', data: ' data-n="' + (L.page - 1) + '"', disabled: L.page === 0 }) + ' ' + A.btn(t('common.next') + icon('chevron_right'), { act: 'page', data: ' data-n="' + (L.page + 1) + '"', disabled: L.page >= pages - 1 }) + '</span></div>';
  };
  A.search = function (name, ph) { return '<div class="field grow"><label for="flt-' + name + '">' + t('common.search') + '</label><div class="searchbox">' + icon('search') + '<input class="input" type="search" id="flt-' + name + '" data-filter="' + name + '" value="' + esc(L.filters[name] || '') + '" placeholder="' + esc(t(ph)) + '"></div></div>'; };
  A.clearBtn = function () { return '<div class="field">' + A.btn(t('common.clear_filters'), { act: 'clear', icon: 'filter_alt_off' }) + '</div>'; };
  A.supportNote = function () { return '<p class="hint">' + t('common.deletion_policy') + ' <a href="mailto:support@example.com">' + t('common.contact_support') + '</a></p>'; };
  A.filterSelect = function (name, label, opts) { return '<div class="field"><label for="flt-' + name + '">' + t(label) + '</label><select class="input" id="flt-' + name + '" data-filter="' + name + '"><option value="">' + t('common.all') + '</option>' + opts.map(function (o) { return '<option value="' + o[0] + '"' + (L.filters[name] === o[0] ? ' selected' : '') + '>' + esc(o[1]) + '</option>'; }).join('') + '</select></div>'; };
  A.tabs = function (tabs, cur, label) {
    return '<div class="tabs" role="tablist" aria-label="' + esc(label) + '">' + tabs.map(function (x) { return '<button type="button" role="tab" id="tab-' + x[0] + '" aria-selected="' + (x[0] === cur) + '" tabindex="' + (x[0] === cur ? 0 : -1) + '" data-act="tab" data-tab="' + x[0] + '">' + t(x[1]) + '</button>'; }).join('') + '</div>';
  };

  /* ---------- dialogs ---------- */
  A.dialog = function (fn, o) {
    A.closeDialog(true); o = o || {};
    var el = document.createElement('dialog'); el.setAttribute('aria-labelledby', 'dlg-title'); if (o.alert) el.setAttribute('role', 'alertdialog');
    D = { fn: fn, el: el, sticky: !!o.sticky, opener: document.activeElement };
    el.innerHTML = fn(); document.body.appendChild(el);
    el.addEventListener('cancel', function (e) { if (D && D.sticky) e.preventDefault(); else { D = null; } });
    el.addEventListener('close', function () { if (el.parentNode) el.parentNode.removeChild(el); });
    el.showModal();
    var f = el.querySelector(o.focus || '[autofocus]') || el.querySelector('input,select,textarea,button'); if (f) f.focus();
  };
  A.closeDialog = function (silent) {
    if (!D) return; var el = D.el, op = D.opener; D = null; if (el.open) el.close(); if (el.parentNode) el.parentNode.removeChild(el);
    if (!silent && op && document.body.contains(op)) op.focus();
  };
  A.hasDialog = function () { return !!D; };
  A.confirm = function (titleHtml, bodyHtml, confirmLabel, onYes, danger, cancelLabel) {
    A.dialog(function () { return '<h2 id="dlg-title">' + titleHtml + '</h2><p>' + bodyHtml + '</p><div class="actions">' + A.btn(cancelLabel || t('common.cancel'), { act: 'dlg-close', id: 'dlg-cancel', data: ' autofocus' }) + A.btn(confirmLabel, { kind: danger ? 'danger' : 'primary', act: 'dlg-yes' }) + '</div>'; }, { alert: true, focus: '#dlg-cancel' });
    D.yes = onYes;
  };

  /* ---------- step-up (fresh MFA proof), shared by security.html and team.html ---------- */
  var SU = { err: null, attempts: 0, enabled: true, onOk: null };
  function codeLine(c) { return '<p class="muted"><span class="code">' + t('common.error_code', { code: c }) + '</span></p>'; }
  A.codeLine = codeLine;
  A.stepUp = function (onOk, enabled) { SU = { err: null, attempts: 0, enabled: enabled !== false, onOk: onOk }; A.resetForm({}); A.dialog(stepHtml, { alert: true, focus: '#su-code' }); };
  function stepHtml() {
    var e = SU.err, locked = e && e.key === 'account_locked';
    var banner = e ? A.banner(e.warn ? 'warning' : 'danger', t('err.' + e.key, e.params), '', { id: 'errsum', role: 'alert', extra: codeLine(e.key) + (e.clock ? '<p>' + t('mfa.clock_hint') + '</p>' : '') + (e.note ? '<p>' + t(e.note) + '</p>' : '') }) : '';
    if (!SU.enabled) return '<h2 id="dlg-title">' + t('stepup.title') + '</h2>' + A.banner('warning', t('err.mfa_not_enabled'), t('stepup.not_enabled'), { role: 'alert', extra: codeLine('mfa_not_enabled') }) + '<div class="actions"><a class="btn btn-primary" href="login-mfa.html#enrol_intro_pw">' + t('security.enrol') + '</a>' + A.btn(t('common.cancel'), { act: 'dlg-close' }) + '</div>';
    return '<h2 id="dlg-title">' + t('stepup.title') + '</h2><p>' + t('stepup.body', { minutes: 5 }) + '</p>' + banner + '<form data-form="stepup" novalidate><div class="field"><label for="su-code">' + t('mfa.code') + ' <span class="req" aria-hidden="true">*</span></label><input class="input mono" id="su-code" data-f="code" autocomplete="one-time-code" inputmode="text" spellcheck="false" aria-describedby="su-h"' + (e && e.key === 'invalid_mfa_code' ? ' aria-invalid="true"' : '') + (locked ? ' disabled' : '') + ' value="' + esc(L.form.code || '') + '"><p class="hint" id="su-h">' + t('mfa.code_hint') + '</p></div>' +
      '<div class="actions">' + A.btn(t('stepup.submit'), { kind: 'primary', type: 'submit', disabled: locked }) + A.btn(t('common.cancel'), { act: 'dlg-close' }) + '</div></form><p class="hint">' + t('mock.demo_code') + '</p>';
  }
  function stepSubmit() {
    var c = String(L.form.code || '').trim();
    if (S.state === 'offline') { SU.err = { key: 'network_error', warn: true }; refresh('errsum'); return; }
    if (S.state === 'error') { SU.err = { key: 'server_error' }; refresh('errsum'); return; }
    if (c === '123456' || /^[A-Za-z2-7]{4}(-?[A-Za-z2-7]{4}){3}$/.test(c)) { var ok = SU.onOk; A.closeDialog(true); if (ok) ok(); return; }
    SU.attempts++;
    SU.err = SU.attempts >= 3 ? { key: 'account_locked', params: { minutes: 15 }, note: 'mfa.lockout_note' } : { key: 'invalid_mfa_code', clock: true };
    L.form.code = ''; refresh(SU.attempts >= 3 ? 'errsum' : 'su-code');
  }

  /* ---------- rendering ---------- */
  var NAV = [['items', 'nav.items', 'items.html', false, 'inventory_2'], ['suppliers', 'nav.suppliers', 'other.html#suppliers', false, 'local_shipping'], ['sales', 'nav.sales', 'other.html#sales', false, 'point_of_sale'], ['parts', 'nav.supplier_parts', 'parts.html', false, 'category'], ['purchases', 'nav.purchases', 'purchases.html', false, 'shopping_cart'], ['stock', 'nav.stock', 'stock.html', false, 'warehouse'], ['import', 'nav.import', 'import.html', true, 'upload_file']];

  /* ---------- logo concepts (inline SVG, system fonts only). a is recommended. ---------- */
  var BRAND = {
    shapes: {
      a: function (c) { return '<rect x="4" y="4.5" width="24" height="8" rx="2.2" style="fill:' + c.accent + '"/><rect x="4" y="15" width="24" height="5.5" rx="2.2" style="fill:' + c.ink + '"/><rect x="4" y="23" width="24" height="5.5" rx="2.2" style="fill:' + c.ink + '"/>'; },
      b: function (c) { return '<rect x="2" y="2" width="28" height="28" rx="7" style="fill:' + c.primary + '"/><polyline points="7,22 13,15 18,19 24,10" fill="none" stroke-width="3" stroke-linecap="round" stroke-linejoin="round" style="stroke:' + c.onPrimary + '"/><circle cx="24.5" cy="9.5" r="3.4" stroke-width="1.6" style="fill:' + c.accent + ';stroke:' + c.onPrimary + '"/>'; },
      c: function (c) { return '<path d="M16 2.5 29.5 16 16 29.5 2.5 16Z" fill="none" stroke-width="3" stroke-linejoin="round" style="stroke:' + c.ink + '"/><rect x="11.5" y="11.5" width="9" height="9" rx="2" transform="rotate(45 16 16)" style="fill:' + c.accent + '"/>'; }
    },
    names: { a: 'Stack', b: 'Trend', c: 'Node' },
    colors: function (o) {
      o = o || {}; var mono = o.mono, ink = o.ink || 'var(--text)';
      return { ink: ink, accent: mono ? ink : (o.accent || 'var(--brass)'), primary: mono ? ink : (o.primary || 'var(--primary)'), onPrimary: mono ? (o.bg || 'var(--surface)') : (o.onPrimary || 'var(--on-primary)') };
    },
    symbol: function (k, o) {
      o = o || {}; var s = o.size || 28;
      return '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32" width="' + s + '" height="' + s + '" aria-hidden="true" focusable="false">' + BRAND.shapes[k](BRAND.colors(o)) + '</svg>';
    },
    lockup: function (k, name, o) {
      o = o || {}; var c = BRAND.colors(o), w = Math.round(52 + name.length * 9.6);
      return '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ' + w + ' 40" width="' + w + '" height="40" role="img" aria-label="' + esc(name) + '"><g transform="translate(4 4) scale(0.9)">' + BRAND.shapes[k](c) + '</g><text x="44" y="26" style="font:600 16px system-ui,\'Segoe UI\',Roboto,Arial,sans-serif;fill:' + c.ink + '">' + esc(name) + '</text></svg>';
    },
    favicon: function (k) { var c = { ink: '#121722', accent: '#A8781F', primary: '#2547C0', onPrimary: '#FFFFFF' }; return 'data:image/svg+xml,' + encodeURIComponent('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">' + BRAND.shapes[k](c) + '</svg>'); }
  };
  A.brand = BRAND;
  function brandMark() { return '<span class="brandmark">' + BRAND.symbol(S.logo, { size: 30 }) + '<span class="wm">' + t('app.name') + '</span></span>'; }
  A.brandMark = brandMark;
  var STATES = ['default', 'loading', 'empty', 'error', 'forbidden', 'offline', 'session_expired'];
  function sel(id, key, opts, cur, extra) {
    return '<label>' + t(key) + ' <select id="' + id + '" data-mb="' + id.slice(3) + '"' + (extra || '') + '>' + opts.map(function (o) { return '<option value="' + o[0] + '"' + (o[0] === cur ? ' selected' : '') + (o[2] ? ' lang="' + o[2] + '"' : '') + '>' + esc(o[1]) + '</option>'; }).join('') + '</select></label>';
  }
  function mockbar() {
    return '<div class="mockbar" role="region" aria-label="' + t('mock.bar_label') + '"><strong>' + t('mock.bar_label') + '</strong><a class="mockindex" href="index.html">' + t('mock.index') + '</a><a class="mockindex" href="brand.html">' + t('mock.brand') + '</a>' +
      sel('mb-lang', 'mock.language', [['en', 'English', 'en'], ['es', 'Español', 'es']], S.lang) + sel('mb-theme', 'mock.theme', [['light', t('mock.light')], ['dark', t('mock.dark')]], S.theme) +
      sel('mb-role', 'mock.role', ['admin', 'buyer', 'approver', 'viewer'].map(function (r) { return [r, t('role.' + r)]; }), S.role) +
      sel('mb-state', 'mock.state', (O.states || STATES).map(function (s) { return [s, t('mock.state.' + s)]; }), S.state) +
      sel('mb-density', 'mock.density', [['comfortable', t('mock.comfortable')], ['compact', t('mock.compact')]], S.density) + '</div>';
  }
  function langSwitch() {
    return '<div class="seg" role="group" aria-label="' + t('user.language') + '">' + icon('language') + '<button type="button" lang="en" data-act="lang" data-v="en" aria-pressed="' + (S.lang === 'en') + '" aria-label="English" title="English">EN</button><button type="button" lang="es" data-act="lang" data-v="es" aria-pressed="' + (S.lang === 'es') + '" aria-label="Espa\u00F1ol" title="Espa\u00F1ol">ES</button></div>';
  }
  A.langSwitch = langSwitch;
  function shellHtml() {
    var nav = NAV.filter(function (n) { return !n[3] || canEdit(); }).map(function (n) { return '<a href="' + n[2] + '"' + (n[0] === O.nav ? ' aria-current="page"' : '') + '>' + icon(n[4]) + t(n[1]) + '</a>'; }).join('');
    return '<div class="shell"><header class="topbar"><button type="button" class="btn menubtn" data-act="navtoggle" id="navbtn" aria-expanded="false" aria-controls="sidebar" aria-label="' + t('a11y.menu_open') + '" title="' + t('a11y.menu_open') + '">' + icon('menu') + '<span class="ibt" aria-hidden="true">' + t('a11y.menu_open') + '</span></button>' +
      '<a class="brand" href="items.html">' + brandMark() + '</a>' +
      '<span class="tenant"><span class="sr-only">' + t('shell.organisation') + ': </span>' + TENANT + '</span><span class="spacer"></span>' +
      langSwitch() +
      '<div class="menuwrap"><button type="button" class="btn" id="usermenu" aria-haspopup="menu" aria-expanded="false" aria-controls="umenu" data-act="usermenu" title="' + t('user.menu') + '">' + icon('account_circle') + '<span class="menulbl">' + t('user.menu') + '</span>' + icon('expand_more') + '</button>' +
      '<div class="menu" id="umenu" role="menu" hidden><div class="who" role="presentation">' + t('user.signed_in_as', { email: USER }) + '<br>' + t('role.' + S.role) + '</div>' +
      '<button type="button" role="menuitem" data-act="go" data-href="security.html">' + icon('shield_lock') + t('user.security') + '</button><button type="button" role="menuitem" data-act="go" data-href="login.html#changepw">' + icon('password') + t('user.change_password') + '</button><button type="button" role="menuitem" data-act="go" data-href="login.html#logged_out">' + icon('logout') + t('user.logout') + '</button></div></div></header>' +
      '<nav class="sidebar" id="sidebar" aria-label="' + t('a11y.main_nav') + '"><h2>' + t('nav.group_data') + '</h2>' + nav + (S.role === 'admin' ? '<h2 class="navgroup">' + t('nav.group_admin') + '</h2><a href="team.html"' + (O.nav === 'team' ? ' aria-current="page"' : '') + '>' + icon('admin_panel_settings') + t('nav.team') + '</a>' : '') + '</nav><main id="main" tabindex="-1"></main></div>';
  }
  function mainHtml() {
    var c = ctx(), pre = '';
    if (O.needs === 'edit' && !c.canEdit || O.needs === 'admin' && S.role !== 'admin' || S.state === 'forbidden') return A.forbidden();
    if (S.state === 'offline') pre = A.banner('warning', '', t('state.offline'), { role: 'status' });
    if (S.state === 'loading') return pre + '<h1>' + t(O.titleKey) + '</h1>' + A.skeleton();
    if (S.state === 'error') return pre + '<h1>' + t(O.titleKey) + '</h1>' + A.loadFailed();
    return pre + O.render(c);
  }
  function sessionDialog() {
    A.dialog(function () {
      return '<h2 id="dlg-title">' + t('state.session_expired_title') + '</h2><p>' + t('state.session_expired_body') + '</p><p class="muted"><span class="code">' + t('common.error_code', { code: 'token_expired' }) + '</span></p>' +
        '<form data-form="relogin" novalidate><div class="field"><label for="rl-email">' + t('auth.email') + '</label><input class="input" id="rl-email" type="email" value="' + USER + '" readonly></div>' +
        '<div class="field"><label for="rl-pw">' + t('auth.password') + '</label><input class="input" id="rl-pw" type="password" autocomplete="current-password" autofocus></div>' +
        '<div class="actions">' + A.btn(t('state.session_expired_cta'), { kind: 'primary', type: 'submit' }) + '</div></form>';
    }, { sticky: true, alert: true, focus: '#rl-pw' });
  }
  function refresh(focusId) {
    if (D && !D.sticky) {
      var a = document.activeElement && document.activeElement.id; D.el.innerHTML = D.fn();
      var f = (focusId && document.getElementById(focusId)) || (a && document.getElementById(a)); if (f) f.focus(); return;
    }
    render(focusId);
  }
  function render(focusId) {
    var ae = document.activeElement, aid = ae && ae.id, ss = ae && ae.selectionStart, hadDialog = D && D.sticky;
    if (D && !D.sticky) A.closeDialog(true);
    var h = document.documentElement; h.lang = S.lang; h.setAttribute('data-theme', S.theme); h.setAttribute('data-density', S.density);
    document.title = t(O.titleKey) + ' \u00B7 ' + t('app.name');
    document.getElementById('mock').innerHTML = mockbar();
    var app = document.getElementById('app'), prevUm = false;
    app.innerHTML = '<a class="skip" href="#main">' + t('a11y.skip_to_content') + '</a>' + (O.views ? O.views() : '') + (O.shell === false ? '<main id="main" tabindex="-1" class="centerpage"></main>' : shellHtml());
    var main = document.getElementById('main'); main.innerHTML = (O.shell === false && O.raw) ? O.render(ctx()) : mainHtml();
    if (O.bind) O.bind(main, ctx());
    if (S.state === 'session_expired' && !hadDialog) sessionDialog(); else if (S.state !== 'session_expired' && D && D.sticky) A.closeDialog(true);
    var f = (focusId && document.getElementById(focusId)) || (aid && document.getElementById(aid));
    if (f && f.focus) { f.focus(); if (ss != null && f.setSelectionRange && f.type === 'search') { try { f.setSelectionRange(ss, ss); } catch (e) { /* ignore */ } } }
  }
  A.rerender = render; A.refresh = refresh;

  /* ---------- events ---------- */
  document.addEventListener('click', function (e) {
    var el = e.target.closest('[data-act]'); if (!el) { if (!e.target.closest('.menuwrap')) closeMenu(); return; }
    if (el.getAttribute('aria-disabled') === 'true') { e.preventDefault(); return; }
    var act = el.dataset.act;
    switch (act) {
      case 'sort': var cur = L.sort && L.sort.id === el.dataset.id && L.sort.k === el.dataset.k; L.sort = { id: el.dataset.id, k: el.dataset.k, dir: cur && L.sort.dir === 'asc' ? 'desc' : 'asc' }; L.page = 0; render(); focusSort(el); return;
      case 'page': L.page = Math.max(0, +el.dataset.n); render(); return;
      case 'lang': S.lang = el.dataset.v; lsSet('lang', S.lang); render(); var nb = document.querySelector('[data-act="lang"][data-v="' + S.lang + '"]'); if (nb) nb.focus(); return;
      case 'usermenu': toggleMenu(); return;
      case 'go': location.href = el.dataset.href; return;
      case 'navtoggle': var sb = document.getElementById('sidebar'), o = sb.classList.toggle('open'); el.setAttribute('aria-expanded', o); return;
      case 'retry': S.state = 'default'; render(); return;
      case 'focusfield': e.preventDefault(); var ff = document.getElementById(el.dataset.id); if (ff) ff.focus(); return;
      case 'dlg-close': A.closeDialog(); return;
      case 'dlg-yes': var y = D && D.yes; A.closeDialog(); if (y) y(); return;
      case 'tab': L.tab = el.dataset.tab; L.page = 0; L.sort = null; render('tab-' + L.tab); return;
    }
    if (O.onAct) O.onAct(act, el, ctx(), e);
  });
  function focusSort(el) { var b = document.querySelector('[data-act="sort"][data-k="' + el.dataset.k + '"]'); if (b) b.focus(); }
  function toggleMenu() { var m = document.getElementById('umenu'), b = document.getElementById('usermenu'), open = m.hidden; m.hidden = !open; b.setAttribute('aria-expanded', open); if (open) { var f = m.querySelector('button'); if (f) f.focus(); } }
  function closeMenu(refocus) { var m = document.getElementById('umenu'); if (!m || m.hidden) return; m.hidden = true; var b = document.getElementById('usermenu'); b.setAttribute('aria-expanded', 'false'); if (refocus) b.focus(); }
  document.addEventListener('keydown', function (e) {
    var m = document.getElementById('umenu'); if (!m || m.hidden) return;
    if (e.key === 'Escape') { closeMenu(true); return; }
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') { var bs = Array.prototype.slice.call(m.querySelectorAll('button')), i = bs.indexOf(document.activeElement); i = e.key === 'ArrowDown' ? (i + 1) % bs.length : (i - 1 + bs.length) % bs.length; bs[i].focus(); e.preventDefault(); }
    if (e.key === 'Tab') closeMenu();
  });
  document.addEventListener('keydown', function (e) {
    var tb = e.target.closest && e.target.closest('[role="tab"]'); if (!tb || (e.key !== 'ArrowRight' && e.key !== 'ArrowLeft' && e.key !== 'Home' && e.key !== 'End')) return;
    var tabs = Array.prototype.slice.call(tb.parentNode.querySelectorAll('[role="tab"]')), i = tabs.indexOf(tb);
    i = e.key === 'Home' ? 0 : e.key === 'End' ? tabs.length - 1 : (i + (e.key === 'ArrowRight' ? 1 : -1) + tabs.length) % tabs.length; e.preventDefault(); tabs[i].click();
  });
  document.addEventListener('input', function (e) {
    var el = e.target;
    if (el.dataset.f) { L.form[el.dataset.f] = el.type === 'checkbox' ? el.checked : el.value; L.dirty = true; Object.keys(READS).forEach(function (n) { var r = document.getElementById('r-' + n); if (r) { var tx = readsAs(READS[n], L.form[n]); if (r.textContent !== tx) r.textContent = tx; } }); if (O.onField) O.onField(el.dataset.f, ctx()); }
    if (el.dataset.filter) { L.filters[el.dataset.filter] = el.value; L.page = 0; render(); }
  });
  document.addEventListener('change', function (e) {
    var el = e.target;
    if (el.dataset.mb) { var k = el.dataset.mb; S[k] = el.value; lsSet(k, el.value); render('mb-' + k); }
    if (el.hasAttribute('data-pagesize')) { L.pageSize = +el.value; L.page = 0; render('pagesize'); }
  });
  document.addEventListener('submit', function (e) {
    var f = e.target.closest('form[data-form]'); if (!f) return; e.preventDefault();
    if (f.dataset.form === 'relogin') { S.state = 'default'; A.closeDialog(true); render(); A.toast('common.saved'); return; }
    if (f.dataset.form === 'stepup') { stepSubmit(); return; }
    if (O.onSubmit) O.onSubmit(f.dataset.form, ctx());
  });
  window.addEventListener('online', function () { A.toast('state.back_online'); });

  /* The ONE external resource (owner-approved for the mockups): Material Symbols from Google Fonts. Falls back to text labels. */
  function loadIcons() {
    var h = document.documentElement, l = document.createElement('link');
    l.rel = 'stylesheet'; l.href = 'https://fonts.googleapis.com/css2?family=Material+Symbols+Outlined:opsz,wght,FILL,GRAD@20..48,100..700,0..1,-50..200';
    var failed = false;
    l.onerror = function () { failed = true; h.classList.add('no-icons'); };
    document.head.appendChild(l);
    var check = function () { try { if (failed || !document.fonts.check('20px "Material Symbols Outlined"')) h.classList.add('no-icons'); else h.classList.remove('no-icons'); } catch (e) { h.classList.add('no-icons'); } };
    h.classList.add('no-icons');
    l.onload = function () { try { document.fonts.load('20px "Material Symbols Outlined"').then(check, check); } catch (e) { /* ignore */ } };
    try { document.fonts.load('20px "Material Symbols Outlined"').then(check, check); } catch (e) { /* stays in text mode */ }
    setTimeout(check, 3000);
  }
  A.init = function (o) {
    O = o; L.tab = o.tab;
    if ((o.states || STATES).indexOf(S.state) < 0) S.state = 'default';
    if (!/^[abc]$/.test(S.logo)) S.logo = 'a';
    loadIcons();
    var ic = document.querySelector('link[rel="icon"]') || document.createElement('link'); ic.rel = 'icon'; ic.href = BRAND.favicon(S.logo); document.head.appendChild(ic);
    document.body.innerHTML = '<div id="mock"></div><div id="app"></div><div id="toasts" role="status" aria-live="polite"></div>';
    if (o.init) o.init(L, S);
    render();
  };
  window.A = A;
}());
