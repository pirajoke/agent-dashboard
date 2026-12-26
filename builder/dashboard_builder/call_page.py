"""Страница /call: «Спросить по звонку» в формате Granola (Макс 2026-12-16, issue #374).

Открывается из значка Orange Audio («Спросить по звонку») отдельным окном и из «Встреч» в Командном центре.
Три вида: ?live=1 — идущий звонок (живой текст с MacBook, «стоп-кадр»), ?id=<встреча> — готовая встреча
(резюме и расшифровка), без параметров — главная: звонок сейчас, последние встречи и вопрос по всем.
Внизу капсула «Спроси что угодно» с выбором модели. Своих данных страница не содержит: всё приходит из
/api/call-chat* только владельцу.
"""

CSP = ("default-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; "
       "img-src 'self' data:; frame-ancestors 'self'; base-uri 'none'; form-action 'none'")

_HTML = r"""<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<link rel="apple-touch-icon" href="/dashboard-assets/apple-touch-icon.png">
<title>Orange Audio · спросить</title>
<script>try { const t = localStorage.getItem('command-center.theme.v3'); if (t === 'dark' || t === 'light') document.documentElement.dataset.theme = t; } catch (e) {}</script>
<style>
  :root { color-scheme: light dark;
    --bg:#fcfcf8; --panel:#f7f7f2; --raised:#ffffff; --line:rgba(71,67,42,.10); --line2:rgba(71,67,42,.18);
    --fg:#212121; --fg2:#4e4d4b; --mute:#818179; --acc:#e8732c; --acc-soft:rgba(232,115,44,.12); --acc-fg:#b5531a;
    --me:#fde9da; --rec:#d6453d; --ok:#4c8a2f;
    --serif:"Iowan Old Style","IBM Plex Serif","Charter",Georgia,serif;
    --sans:-apple-system,BlinkMacSystemFont,"SF Pro Text","Inter","Segoe UI",Roboto,sans-serif; }
  @media (prefers-color-scheme: dark) { :root:not([data-theme="light"]) {
    --bg:#1e1e1e; --panel:#212121; --raised:#292929; --line:rgba(255,250,235,.08); --line2:rgba(255,250,235,.16);
    --fg:#f7f7f2; --fg2:#d5d5d2; --mute:#9e9e99; --acc:#ff9a4d; --acc-soft:rgba(255,154,77,.14); --acc-fg:#ffb27a; --me:#3a2a1e; } }
  :root[data-theme="dark"] { --bg:#1e1e1e; --panel:#212121; --raised:#292929; --line:rgba(255,250,235,.08); --line2:rgba(255,250,235,.16);
    --fg:#f7f7f2; --fg2:#d5d5d2; --mute:#9e9e99; --acc:#ff9a4d; --acc-soft:rgba(255,154,77,.14); --acc-fg:#ffb27a; --me:#3a2a1e; }
  * { box-sizing:border-box; }
  html, body { margin:0; background:var(--bg); color:var(--fg); font:14px/1.55 var(--sans); -webkit-font-smoothing:antialiased; }
  button, textarea, input { font:inherit; color:inherit; }
  button { cursor:pointer; }
  a { color:inherit; }
  .wrap { max-width:760px; margin:0 auto; padding:18px 22px 220px; }
  /* Полоса с «← Назад» прилипает к верху (Макс 26.12): в окне веб-приложения Командного центра нет кнопок
     браузера, и при прокрутке длинного итога встречи выйти было нельзя. */
  .top { position:sticky; top:0; z-index:5; display:flex; align-items:center; gap:8px; margin:-18px -22px 14px; padding:12px 22px 10px;
    background:var(--bg); border-bottom:1px solid transparent; color:var(--mute); font-size:13px; }
  .top.stuck { border-bottom-color:var(--line); }
  .top a { text-decoration:none; padding:4px 8px; margin-left:-8px; border-radius:8px; white-space:nowrap; min-width:0; overflow:hidden; text-overflow:ellipsis; }
  .top a:hover { background:var(--panel); color:var(--fg); }
  .top .sp { flex:1; }
  /* «← Назад» на главную Командного центра (Макс 17.12, HQ#809): заметная кнопка, в этой же вкладке. */
  .top a.home { flex:none; display:inline-flex; align-items:center; gap:6px; margin:0 4px 0 0; padding:6px 14px 6px 10px; border-radius:999px;
    border:1px solid var(--line2); background:var(--raised); color:var(--fg); font-weight:600; font-size:14px; }
  .top a.home:hover { border-color:var(--acc); background:var(--raised); }
  h1 { font-family:var(--serif); font-weight:500; font-size:30px; line-height:1.2; letter-spacing:-.01em; margin:4px 0 12px; }
  .chips { display:flex; flex-wrap:wrap; gap:6px; margin-bottom:14px; }
  .chip { display:inline-flex; align-items:center; gap:6px; padding:3px 10px; border:1px solid var(--line2); border-radius:999px;
    color:var(--fg2); font-size:12.5px; background:transparent; }
  .chip.rec { color:var(--rec); border-color:color-mix(in srgb, var(--rec) 40%, transparent); }
  .chip.rec::before { content:""; width:7px; height:7px; border-radius:50%; background:var(--rec); animation:pulse 1.4s infinite; }
  @keyframes pulse { 50% { opacity:.25; } }
  .actions { display:flex; flex-wrap:wrap; gap:8px; margin:0 0 18px; }
  .pill { display:inline-flex; align-items:center; gap:6px; padding:6px 14px; border-radius:999px; border:1px solid var(--line2);
    background:var(--raised); font-size:13px; font-weight:500; }
  .pill:hover { border-color:var(--acc); }
  .pill.on { background:var(--acc-soft); border-color:var(--acc); color:var(--acc-fg); }
  .tabs { display:flex; gap:2px; border-bottom:1px solid var(--line); margin-bottom:14px; }
  .tabs button { border:0; background:none; padding:8px 12px; color:var(--mute); border-bottom:2px solid transparent; margin-bottom:-1px; }
  .tabs button[aria-selected="true"] { color:var(--fg); border-color:var(--acc); }
  .note h2, .note h3 { font-family:var(--serif); font-weight:600; margin:18px 0 6px; font-size:18px; }
  .note h3 { font-size:16px; }
  .note p { margin:6px 0; }
  .note ul { margin:4px 0 8px; padding-left:20px; }
  .note li { margin:3px 0; }
  .note li.task { list-style:none; margin-left:-20px; }
  .note li.task::before { content:"☐ "; color:var(--mute); }
  .note li.task.done::before { content:"☑ "; color:var(--ok); }
  .note li.task.done { color:var(--mute); text-decoration:line-through; }
  .empty { color:var(--mute); padding:18px 0; }
  .frozen { display:flex; align-items:center; gap:10px; padding:10px 14px; border-radius:12px; background:var(--acc-soft);
    color:var(--acc-fg); margin-bottom:12px; font-size:13px; }
  .frozen .sp { flex:1; }
  .lines { display:flex; flex-direction:column; gap:8px; }
  .ln { max-width:82%; padding:7px 12px; border-radius:14px; background:var(--panel); border:1px solid var(--line); }
  .ln.me { align-self:flex-end; background:var(--me); border-color:transparent; }
  .ln .t { color:var(--mute); font-size:11px; margin-right:6px; font-variant-numeric:tabular-nums; }
  .day { margin:18px 0 6px; color:var(--mute); font-size:12px; font-weight:600; letter-spacing:.04em; text-transform:uppercase; }
  .row { display:flex; gap:12px; align-items:baseline; padding:10px 12px; margin:0 -12px; border-radius:10px; text-decoration:none; }
  .row:hover { background:var(--panel); }
  .row .tm { color:var(--mute); font-size:12.5px; width:44px; flex:none; font-variant-numeric:tabular-nums; }
  .row .ti { font-weight:500; }
  .row .sub { color:var(--mute); font-size:12.5px; }
  .livecard { display:flex; align-items:center; gap:12px; padding:14px 16px; border-radius:14px; border:1px solid var(--line2);
    background:var(--raised); text-decoration:none; margin:6px 0 10px; }
  .livecard b { color:var(--rec); }
  .dock { position:fixed; left:0; right:0; bottom:0; padding:28px 16px 16px; pointer-events:none;
    background:linear-gradient(to bottom, transparent, var(--bg) 30px); }
  .dock > * { pointer-events:auto; }
  .sheet { max-width:728px; margin:0 auto 10px; background:var(--raised); border:1px solid var(--line2); border-radius:20px;
    box-shadow:0 12px 40px rgba(0,0,0,.18); display:flex; flex-direction:column; max-height:min(58vh, 560px); }
  .sheet[hidden] { display:none; }
  .sheet-head { display:flex; align-items:center; gap:8px; padding:10px 14px 6px; color:var(--mute); font-size:12.5px; }
  .sheet-head .sp { flex:1; }
  .icon { border:0; background:none; padding:4px 8px; border-radius:8px; color:var(--mute); }
  .icon:hover { background:var(--panel); color:var(--fg); }
  .log { overflow:auto; padding:4px 16px 14px; display:flex; flex-direction:column; gap:10px; }
  .q { align-self:flex-end; max-width:85%; background:var(--panel); border-radius:14px; padding:7px 12px; }
  .a { max-width:100%; }
  .a .body p { margin:4px 0; } .a .body ul { margin:4px 0; padding-left:18px; }
  .a .meta { display:flex; flex-wrap:wrap; align-items:center; gap:8px; margin-top:4px; color:var(--mute); font-size:12px; }
  .a .meta button { border:1px solid var(--line2); background:none; border-radius:999px; padding:2px 10px; font-size:12px; color:var(--fg2); }
  .a .meta button:hover { border-color:var(--acc); color:var(--acc-fg); }
  .taskform { display:flex; gap:6px; margin-top:6px; }
  .taskform input { flex:1; border:1px solid var(--line2); border-radius:10px; background:var(--bg); padding:6px 10px; }
  .thinking { color:var(--mute); }
  .thinking::after { content:"…"; animation:pulse 1s infinite; }
  @media (prefers-reduced-motion: reduce) { .chip.rec::before, .thinking::after { animation:none; } }
  .err { color:var(--rec); }
  .composer { max-width:728px; margin:0 auto; background:var(--raised); border:1px solid var(--line2); border-radius:28px;
    box-shadow:0 8px 30px rgba(0,0,0,.14), inset 1px 1px rgba(255,255,255,.06); padding:10px 10px 8px 18px; }
  .composer.multi { border-radius:20px; }
  .composer textarea { display:block; width:100%; border:0; outline:0; background:none; resize:none; min-height:24px; max-height:160px;
    padding:2px 0; line-height:1.5; }
  .composer textarea::placeholder { color:var(--mute); }
  .crow { display:flex; align-items:center; gap:6px; margin-top:6px; }
  .crow .sp { flex:1; }
  .model { position:relative; }
  .model > button { border:1px solid var(--line2); background:var(--panel); border-radius:999px; padding:3px 10px; font-size:12.5px; color:var(--fg2); }
  .menu { position:absolute; bottom:calc(100% + 8px); left:0; min-width:240px; background:var(--raised); border:1px solid var(--line2);
    border-radius:14px; box-shadow:0 12px 30px rgba(0,0,0,.2); padding:6px; }
  .menu[hidden] { display:none; }
  .menu button { display:block; width:100%; text-align:left; border:0; background:none; border-radius:9px; padding:7px 10px; }
  .menu button:hover, .menu button[aria-checked="true"] { background:var(--panel); }
  .menu small { display:block; color:var(--mute); font-size:12px; }
  .send { width:32px; height:32px; border-radius:50%; border:0; background:var(--fg); color:var(--bg); display:grid; place-items:center; }
  .send:disabled { opacity:.35; cursor:default; }
  .sugg { max-width:728px; margin:0 auto 8px; display:flex; flex-wrap:wrap; gap:6px; }
  .sugg button { border:1px solid var(--line2); background:var(--raised); border-radius:999px; padding:4px 12px; font-size:12.5px; color:var(--fg2); }
  .sugg button:hover { border-color:var(--acc); }
  .sugg[hidden] { display:none; }
  .vh { position:absolute; width:1px; height:1px; overflow:hidden; clip:rect(0 0 0 0); }
</style>
</head>
<body>
<main class="wrap" id="main" aria-live="polite"><p class="empty">Загружаю…</p></main>
<div class="dock">
  <section class="sheet" id="sheet" hidden aria-label="Чат по звонку">
    <div class="sheet-head"><span id="sheet-title">Чат</span><span class="sp"></span>
      <button class="icon" id="sheet-hide" type="button" aria-label="Свернуть чат">▾</button></div>
    <div class="log" id="log"></div>
  </section>
  <div class="sugg" id="sugg"></div>
  <form class="composer" id="composer" autocomplete="off">
    <label class="vh" for="q">Вопрос</label>
    <textarea id="q" rows="1" maxlength="1500" placeholder="Спроси что угодно"></textarea>
    <div class="crow">
      <div class="model"><button type="button" id="model-btn" aria-haspopup="menu" aria-expanded="false">Авто</button>
        <div class="menu" id="model-menu" role="menu" hidden></div></div>
      <span class="sp"></span>
      <button class="send" id="send" type="submit" aria-label="Спросить" disabled>
        <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="M12 19V5M5 12l7-7 7 7"/></svg></button>
    </div>
  </form>
</div>
<script>
(() => {
  const $ = id => document.getElementById(id);
  const P = new URLSearchParams(location.search);
  const VIEW = P.get('live') ? 'live' : (/^[a-f0-9]{32}$/.test(P.get('id') || '') ? 'meeting' : 'home');
  const S = { meeting: null, live: null, turns: [], models: [], model: 'auto', frozen: null, tab: 'notes', open: true, busy: false, req: 0, ready: false, liveMeeting: null };
  try { S.model = localStorage.getItem('orange-ask.model') || 'auto'; } catch (e) {}
  const FAIL = { limit: 'Лимит Claude закончился. Попробуй позже или другую модель.', auth: 'Claude на Mac mini не вошёл в аккаунт.',
    timeout: 'Модель думала слишком долго. Спроси короче.', no_cli: 'Claude Code на Mac mini не найден.', busy: 'Слишком много вопросов сразу. Подожди минуту.',
    error: 'Не получилось ответить. Попробуй ещё раз.' };
  const SUGG = { live: ['Что он сейчас предложил?', 'Что мне ответить?', 'Итог последних 5 минут'],
    meeting: ['Какие договорённости?', 'Что я обещал сделать?', 'Напиши follow-up'],
    home: ['Мои задачи из звонков за неделю', 'С кем я говорил сегодня?'] };

  function esc(s) { return String(s == null ? '' : s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])); }
  function inline(s) { return esc(s).replace(/\*\*([^*]+)\*\*/g, '<b>$1</b>').replace(/(^|[^*])\*([^*\s][^*]*)\*/g, '$1<i>$2</i>'); }
  function md(text) {
    const out = []; let list = false;
    for (const raw of String(text || '').split('\n')) {
      const line = raw.trimEnd();
      const h = line.match(/^(#{1,4})\s+(.*)$/), task = line.match(/^\s*[-*]\s+\[([ xX])\]\s+(.*)$/), li = line.match(/^\s*(?:[-*•]|\d+[.)])\s+(.*)$/);
      if (task || li) { if (!list) { out.push('<ul>'); list = true; }
        out.push(task ? `<li class="task${task[1] !== ' ' ? ' done' : ''}">${inline(task[2])}</li>` : `<li>${inline(li[1])}</li>`); continue; }
      if (list) { out.push('</ul>'); list = false; }
      if (h) out.push(h[1].length <= 2 ? `<h2>${inline(h[2])}</h2>` : `<h3>${inline(h[2])}</h3>`);
      else if (line.trim()) out.push(`<p>${inline(line)}</p>`);
    }
    if (list) out.push('</ul>');
    return out.join('');
  }
  function token() { try { return localStorage.getItem('command-center.jarvis-run-token') || ''; } catch (e) { return ''; } }
  async function api(method, path, body) {
    const headers = body ? { 'Content-Type': 'application/json' } : {};
    const t = token(); if (t) headers['X-Dashboard-Run-Token'] = t;
    const r = await fetch(path, { method, credentials: 'same-origin', cache: 'no-store', headers, body: body ? JSON.stringify(body) : undefined });
    let data = {}; try { data = await r.json(); } catch (e) {}
    if (!r.ok) { const e = new Error(data.error || ('HTTP ' + r.status)); e.status = r.status; throw e; }
    return data;
  }
  function when(iso, opts) { const d = new Date(iso); return isNaN(d) ? '' : d.toLocaleString('ru-RU', opts); }
  function hm(iso) { return when(iso, { hour: '2-digit', minute: '2-digit' }); }
  function dayLabel(iso) {
    const d = new Date(iso), t = new Date(); if (isNaN(d)) return '';
    const day = x => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
    const diff = Math.round((day(t) - day(d)) / 864e5);
    return diff === 0 ? 'Сегодня' : diff === 1 ? 'Вчера' : d.toLocaleDateString('ru-RU', { weekday: 'long', day: 'numeric', month: 'long' });
  }
  function minutes(m) { return Number.isInteger(m) ? (m >= 60 ? `${Math.floor(m / 60)} ч ${m % 60 || ''}`.trim() + (m % 60 ? ' мин' : '') : `${m} мин`) : ''; }
  function shownLines() {
    const lines = (S.live && S.live.lines) || [];
    if (S.frozen == null) return lines;
    const out = lines.slice(0, S.frozen.n).map(l => Object.assign({}, l));
    if (out.length) out[out.length - 1].text = Array.from(out[out.length - 1].text).slice(0, S.frozen.len).join('');
    return out;
  }
  // Code points, like Python's len(): «👍» is 1 here and on the server, not 2 UTF-16 units (review #376 r2).
  function freezeNow() { const l = (S.live && S.live.lines) || []; return { n: l.length, len: l.length ? Array.from(l[l.length - 1].text).length : 0 }; }

  // ---------- views ----------
  function top(extra) {
    const sub = location.search ? '<a href="/call">Orange Audio</a>' : '';
    return `<div class="top"><a class="home" id="home" href="/" title="Вернуться в Командный центр">← Назад</a>${sub}<span class="sp"></span>${extra || ''}<a href="/?tab=context">Встречи в Командном центре</a></div>`;
  }
  function renderHome(data) {
    const live = data.live;
    let html = top() + '<h1>Встречи</h1>';
    if (live && live.recording) html += `<a class="livecard" href="/call?live=1"><b>● Идёт звонок</b><span>${esc(live.app || 'звонок')} · с ${esc(hm(live.session))}</span><span class="sp"></span><span>Открыть →</span></a>`;
    const rows = data.meetings || [];
    if (!rows.length) html += '<p class="empty">Встреч пока нет.</p>';
    let last = '';
    for (const m of rows) {
      const label = dayLabel(m.start);
      if (label !== last) { html += `<div class="day">${esc(label)}</div>`; last = label; }
      const sub = [(m.people || []).join(', '), m.app, minutes(m.duration_min)].filter(Boolean).join(' · ');
      html += `<a class="row" href="/call?id=${esc(m.id)}"><span class="tm">${esc(hm(m.start))}</span><span><span class="ti">${esc(m.title)}</span>${sub ? `<br><span class="sub">${esc(sub)}</span>` : ''}</span></a>`;
    }
    $('main').innerHTML = html;
  }
  function renderMeeting() {
    const m = S.meeting;
    const chips = [`<span class="chip">📅 ${esc(when(m.start, { day: 'numeric', month: 'long', hour: '2-digit', minute: '2-digit' }))}</span>`];
    if (m.duration_min) chips.push(`<span class="chip">⏱ ${esc(minutes(m.duration_min))}</span>`);
    for (const p of m.people || []) chips.push(`<span class="chip">👤 ${esc(p)}</span>`);
    if (m.app) chips.push(`<span class="chip">${esc(m.app)}</span>`);
    const tabs = `<div class="tabs" role="tablist"><button type="button" role="tab" data-tab="notes" aria-selected="${S.tab === 'notes'}">Заметки</button><button type="button" role="tab" data-tab="transcript" aria-selected="${S.tab === 'transcript'}">Расшифровка</button></div>`;
    let body;
    if (S.tab === 'notes') body = m.summary ? `<div class="note">${md(m.summary)}</div>` : '<p class="empty">Резюме ещё нет.</p>';
    else body = linesHtml(m.transcript || []);
    $('main').innerHTML = top() + `<h1>${esc(m.title)}</h1><div class="chips">${chips.join('')}</div>${tabs}${body}`;
  }
  function linesHtml(lines) {
    if (!lines.length) return '<p class="empty">Пока ничего не сказано.</p>';
    return '<div class="lines">' + lines.map(l => {
      const me = l.who === 'me' || l.who === 'Макс';
      return `<div class="ln${me ? ' me' : ''}">${l.t ? `<span class="t">${esc(l.t)}</span>` : ''}${esc(l.text)}</div>`;
    }).join('') + '</div>';
  }
  function renderLive() {
    const L = S.live;
    if (!L) { $('main').innerHTML = top() + '<h1>Сейчас звонка нет</h1><p class="empty">Когда Orange Audio начнёт запись, текст появится здесь. Готовые встречи — на <a href="/call">главной</a>.</p>'; return; }
    const chips = [L.recording ? `<span class="chip rec">Идёт запись · с ${esc(hm(L.session))}</span>` : `<span class="chip">Запись закончилась · ${esc(hm(L.updated_at))}</span>`];
    if (L.app) chips.push(`<span class="chip">${esc(L.app)}</span>`);
    if (L.host) chips.push(`<span class="chip">💻 ${esc(L.host)}</span>`);
    const all = L.lines.length;
    const actions = [L.recording || S.frozen != null ? `<button class="pill${S.frozen != null ? ' on' : ''}" type="button" id="freeze">${S.frozen != null ? '▶ К живому' : '⏸ Стоп-кадр'}</button>` : ''];
    if (S.liveMeeting) actions.push(`<a class="pill" href="/call?id=${esc(S.liveMeeting)}">Готовая встреча →</a>`);
    const banner = S.frozen != null ? `<div class="frozen"><span>⏸ Стоп-кадр: вопросы идут по тексту до этого места. Запись продолжается${all > S.frozen.n ? ` · новых фраз: ${all - S.frozen.n}` : ''}.</span></div>` : '';
    const atBottom = innerHeight + scrollY >= document.body.scrollHeight - 80;
    $('main').innerHTML = top() + `<h1>${esc(L.app ? 'Звонок · ' + L.app : 'Звонок')}</h1><div class="chips">${chips.join('')}</div><div class="actions">${actions.join('')}</div>${banner}${linesHtml(shownLines())}`;
    if (atBottom && S.frozen == null) scrollTo(0, document.body.scrollHeight);
  }
  function render() { if (VIEW === 'live') renderLive(); else if (VIEW === 'meeting' && S.meeting) renderMeeting(); renderChat(); }

  // ---------- chat ----------
  function modelLabel(key) { const m = S.models.find(x => x.key === key); return m ? m.label : key; }
  function renderModels() {
    $('model-btn').textContent = modelLabel(S.model) + ' ▾';
    $('model-menu').innerHTML = S.models.map(m => `<button type="button" role="menuitemradio" data-model="${esc(m.key)}" aria-checked="${m.key === S.model}">${esc(m.label)}<small>${esc(m.hint)}</small></button>`).join('');
  }
  function renderChat() {
    const sheet = $('sheet');
    sheet.hidden = !S.turns.length || !S.open;
    $('sheet-title').textContent = VIEW === 'home' ? 'Вопрос по всем встречам' : 'Чат по звонку';
    $('log').innerHTML = S.turns.map((t, i) => t.role === 'user'
      ? `<div class="q">${esc(t.text)}${t.upto != null ? ' <small style="color:var(--mute)">⏸</small>' : ''}</div>`
      : `<div class="a" data-i="${i}">${t.pending ? '<span class="thinking">Думаю</span>' : t.error ? `<span class="err">${esc(t.error)}</span>` : `<div class="body">${md(t.text)}</div>`}
          ${t.pending || t.error ? '' : `<div class="meta"><span>${esc(t.auto ? 'Авто → ' + modelLabel(t.model) : modelLabel(t.model || ''))}${t.live ? ' · во время звонка' : ''}</span>${VIEW !== 'home' && t.id && !t.queued ? `<button type="button" data-task="${esc(t.id)}">→ задача</button>` : ''}${t.queued ? '<span>✓ в очереди · появится в карточке встречи</span>' : ''}${t.taskFailed ? '<span class="err">задачу поставить не получилось</span>' : ''}</div>`}
          ${t.taskOpen && t.id ? `<div class="taskform"><input data-taskinput="${esc(t.id)}" maxlength="300" value="${esc(firstLine(t.text))}" aria-label="Текст задачи"><button class="pill" type="button" data-taskgo="${esc(t.id)}">Поставить</button></div>` : ''}</div>`).join('');
    const log = $('log'); log.scrollTop = log.scrollHeight;
    const sugg = $('sugg');
    sugg.hidden = S.turns.length > 0;
    sugg.innerHTML = (SUGG[VIEW] || []).map(s => `<button type="button" data-sugg="${esc(s)}">${esc(s)}</button>`).join('');
  }
  function firstLine(text) { return String(text || '').split('\n').map(s => s.replace(/^[\s\-*•#]+/, '').replace(/\*\*/g, '').trim()).find(Boolean)?.slice(0, 300) || ''; }
  function target() {
    if (VIEW === 'meeting') return { meeting: S.meeting.id };
    if (VIEW === 'live') return S.live ? { live: S.live.session, upto: S.frozen == null ? null : S.frozen.n, upto_len: S.frozen == null ? null : S.frozen.len } : null;
    return { scope: 'all' };
  }
  async function ask(question) {
    const t = target();
    // Not before the saved chat is loaded: it would replace the turns of this question (review #376 r5).
    if (!t || S.busy || !S.ready) return;
    // Only the newest request may end «busy»: an answer of call A that lands after the switch to B must not
    // unlock the composer while B's question still runs (review #376 r2).
    const req = ++S.req;
    S.busy = true; S.open = true;
    const sid = t.live || null;
    const answer = { role: 'assistant', pending: true, auto: S.model === 'auto', sid };
    S.turns.push({ role: 'user', text: question, upto: t.upto, sid }, answer);
    renderChat(); updateSend();
    try {
      const body = Object.assign({ question, model: S.model }, t);
      if (body.upto == null) { delete body.upto; delete body.upto_len; } else body.unit = 'cp';
      const job = await api('POST', '/api/call-chat', body);
      answer.model = job.model; answer.live = VIEW === 'live'; answer.id = job.id;
      const until = Date.now() + (job.wait_s || 360) * 1000;
      while (Date.now() < until && S.req === req) {
        await new Promise(r => setTimeout(r, 1500));
        const st = await api('GET', '/api/call-chat/job?id=' + encodeURIComponent(job.id));
        if (st.state === 'done') { answer.text = st.answer; break; }
        if (st.state === 'failed') { answer.error = FAIL[st.reason] || FAIL.error; break; }
      }
      if (!answer.text && !answer.error) answer.error = FAIL.timeout;
    } catch (e) { answer.error = e.status === 429 ? FAIL.busy : e.status === 401 ? 'Нужен вход владельца Командного центра.' : FAIL.error; }
    answer.pending = false;
    if (S.req !== req) return;          // a stale request of a previous call: its chat is gone, touch nothing
    S.busy = false; renderChat(); updateSend();
  }
  function turnById(id) { return S.turns.find(t => t.role === 'assistant' && t.id === id); }
  async function queueTask(id) {
    const turn = turnById(id), input = document.querySelector(`[data-taskinput="${CSS.escape(id)}"]`);
    if (!turn) return;
    const text = (input ? input.value : '').trim(); if (text.length < 3) return;
    // The task goes to the call this answer belongs to, never to whatever call is open now (review #376).
    const t = VIEW === 'meeting' ? { meeting: S.meeting.id } : turn.sid ? { live: turn.sid } : null;
    if (!t) return;
    try { await api('POST', '/api/call-chat/task', Object.assign({ text }, t)); turn.queued = true; turn.taskOpen = false; turn.taskFailed = false; }
    catch (e) { turn.taskFailed = true; }
    renderChat();
  }
  function updateSend() { $('send').disabled = !S.ready || S.busy || !$('q').value.trim(); }

  // ---------- data ----------
  function absorbTurns(turns, sid) { S.turns = (turns || []).map(t => Object.assign({}, t, sid ? { sid } : {})); }
  async function load() {
    try {
      if (VIEW === 'home') { const d = await api('GET', '/api/call-chat?home=1'); S.models = d.models || []; absorbTurns(d.turns); renderHome(d); }
      else if (VIEW === 'meeting') {
        const d = await api('GET', '/api/call-chat?id=' + encodeURIComponent(P.get('id')));
        S.models = d.models || []; if (!d.meeting) { $('main').innerHTML = top() + '<h1>Встреча не найдена</h1>'; return; }
        S.meeting = d.meeting; absorbTurns(d.turns); document.title = d.meeting.title + ' · Orange Audio'; render();
      } else { await pollLive(true); }
      S.ready = true;
    } catch (e) {
      $('main').innerHTML = top() + `<h1>Нет доступа</h1><p class="empty">${e.status === 401 ? 'Страница видна только владельцу: открой её из Командного центра, где ты вошёл.' : 'Командный центр не ответил. Обнови страницу.'}</p>`;
    }
    renderModels(); renderChat(); updateSend();
  }
  let liveTimer = null;
  async function pollLive(first) {
    try {
      const d = await api('GET', '/api/call-chat?live=1');
      const before = S.live ? S.live.session : null, now = d.live ? d.live.session : null;
      if (first) S.models = d.models || [];
      S.live = d.live || null; S.liveMeeting = d.meeting_id || null;
      if (first || before !== now) {
        // Another call (or none): its own chat, no freeze, no open task forms of the previous call (review #376).
        S.frozen = null; S.busy = false; S.req++; absorbTurns(now ? d.turns : [], now); updateSend(); renderChat();
      }
      renderLive();
    } catch (e) { if (first) throw e; }
    clearTimeout(liveTimer);
    liveTimer = setTimeout(() => { if (!document.hidden) pollLive(false); else liveTimer = setTimeout(() => pollLive(false), 4000); },
      S.live && S.live.recording ? 2000 : 10000);
  }

  // ---------- events ----------
  document.addEventListener('click', e => {
    const el = e.target.closest('button'); if (!el) { if (!e.target.closest('.model')) { $('model-menu').hidden = true; $('model-btn').setAttribute('aria-expanded', 'false'); } return; }
    if (el.id === 'freeze') { S.frozen = S.frozen == null ? freezeNow() : null; renderLive(); return; }
    if (el.dataset.tab) { S.tab = el.dataset.tab; renderMeeting(); return; }
    if (el.id === 'model-btn') { const m = $('model-menu'); m.hidden = !m.hidden; el.setAttribute('aria-expanded', String(!m.hidden)); return; }
    if (el.dataset.model) { S.model = el.dataset.model; try { localStorage.setItem('orange-ask.model', S.model); } catch (x) {} $('model-menu').hidden = true; renderModels(); return; }
    if (el.dataset.sugg) { ask(el.dataset.sugg); return; }
    if (el.dataset.task) { const t = turnById(el.dataset.task); if (t) { t.taskOpen = !t.taskOpen; renderChat(); } return; }
    if (el.dataset.taskgo) { queueTask(el.dataset.taskgo); return; }
    if (el.id === 'sheet-hide') { S.open = false; renderChat(); return; }
  });
  $('q').addEventListener('input', () => { const q = $('q'); q.style.height = 'auto'; q.style.height = Math.min(q.scrollHeight, 160) + 'px';
    $('composer').classList.toggle('multi', q.scrollHeight > 40); updateSend(); });
  $('q').addEventListener('focus', () => { if (S.turns.length && !S.open) { S.open = true; renderChat(); } });
  $('q').addEventListener('keydown', e => { if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); $('composer').requestSubmit(); } });
  $('composer').addEventListener('submit', e => { e.preventDefault(); const q = $('q').value.trim(); if (!q || S.busy || !S.ready) return;
    $('q').value = ''; $('q').dispatchEvent(new Event('input')); ask(q); });
  document.addEventListener('keydown', e => { if (e.key === 'Escape') { $('model-menu').hidden = true; } });
  document.addEventListener('scroll', () => { const t = document.querySelector('.top'); if (t) t.classList.toggle('stuck', window.scrollY > 4); }, { passive: true });
  window.__orangeAsk = { md, firstLine, S, pollLive };  // for the Node tests of this page
  load();
})();
</script>
</body>
</html>
"""

PAGE = _HTML.encode("utf-8")
