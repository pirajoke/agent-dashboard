"""Страница 🎙 /voice: живой голосовой разговор с Jarvis с телефона, Mac mini и MacBook (Макс 2026-12-08).

Своих данных страница не содержит: всё приходит из /api/jarvis-voice/* только владельцу.
Протокол как в Hermes Desktop (apps/desktop/src/lib/voice-live.ts): WebRTC + канал `oai-events`; на
`session.delegation.created` спрашиваем Jarvis и возвращаем ответ `session.commentary.append` — голос его пересказывает.

13.12 (Макс: «улучши дизайн, пройдись по всем кнопкам, сделай как Dot»): спокойная панель в тёплом стиле Command
Center (светлая и тёмная тема берутся из сайта), одна «точка» Jarvis вместо большого шара, разговор снизу вверх
как в мессенджере, одна нижняя панель управления, меню: «История», «Hey Jarvis», «Расходы», «Открыть отдельно».
Каждый разговор сохраняется на Mac mini (история + запись в corp-crm), закончить можно фразой
«спасибо за работу, выключайся» и похожими.

17.12 (Макс, HQ#811): «Джарвис, выключись» / «заверши сессию» закрывает разговор и микрофон, но вопрос «как тебя
выключить?» командой не считается. После конца разговора (фразой, кнопкой) на экране резюме как в Granola: о чём
говорили, что сделано, что ждёт Макса; то же резюме с расшифровкой уходит в Telegram (jarvis_voice_summary).

17.12 (Макс, HQ#839): несколько чатов с историей, как в ChatGPT/Claude. Слева (на широком экране; на узком и в
панели — «История») список чатов с названием и датой, кнопка «Новый чат»; старый чат открывается и продолжается
голосом или текстом, Jarvis получает его историю (сервер подмешивает сохранённые реплики, своя сессия Jarvis на чат).
Чаты лежат на Mac mini, поэтому видны с любого Mac и не пропадают при закрытии вкладки. Перезагрузка вкладки
открывает тот же чат. «Hey Jarvis» продолжает последний чат, если в нём говорили меньше 30 минут назад, иначе
начинает новый.
"""

from dashboard_builder.jarvis_dock import WAKE_JS

CSP = ("default-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; "
       "media-src 'self' blob: mediastream:; img-src 'self' data:; frame-ancestors 'self'; base-uri 'none'")

_HTML = r"""<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="theme-color" content="#fbf7f0">
<link rel="apple-touch-icon" href="/dashboard-assets/apple-touch-icon.png">
<title>Jarvis · голос</title>
<script>try { if (localStorage.getItem('command-center.theme.v3') === 'dark') document.documentElement.dataset.theme = 'dark'; } catch (e) {}</script>
<style>
  :root { color-scheme: light; --bg:#fbf7f0; --card:#ffffff; --soft:#f3ece2; --line:rgba(60,40,20,.12); --fg:#2b2420; --mute:#8a7d70;
    --you:#2b2420; --you-fg:#fbf7f0; --acc:#e07a3a; --acc-soft:rgba(224,122,58,.14); --ok:#2f9d62; --warn:#c98a12; --err:#c8473d;
    --radius:16px; --font: -apple-system, BlinkMacSystemFont, "SF Pro Text", "Segoe UI", Roboto, sans-serif; }
  :root[data-theme="dark"] { color-scheme: dark; --bg:#15120f; --card:#1f1a16; --soft:#26201b; --line:rgba(255,240,220,.12); --fg:#f3ebe1;
    --mute:#a39684; --you:#f3ebe1; --you-fg:#15120f; --acc:#ff9a4d; --acc-soft:rgba(255,154,77,.16); }
  * { box-sizing: border-box; }
  html, body { margin:0; height:100%; background:var(--bg); color:var(--fg); font: 15px/1.5 var(--font); -webkit-font-smoothing: antialiased; }
  button { font: inherit; color: inherit; }
  .shell { height:100%; display:flex; }
  .app { height:100%; width:100%; display:flex; flex-direction:column; flex:1; min-width:0; max-width:640px; margin:0 auto; overflow-x:hidden; }
  /* чаты слева (HQ#839): на широком экране; на узком и во встроенной панели — вид «История» */
  .side { display:none; }
  @media (min-width: 900px) {
    body:not(.embed) .side { display:flex; flex-direction:column; width:280px; flex:0 0 280px; height:100%; border-right:1px solid var(--line); background:var(--soft); }
    body:not(.embed) .app { max-width:760px; }
    body:not(.embed) #hist { display:none; }
  }
  .side-top { padding:12px 12px 8px; padding-top:max(12px, env(safe-area-inset-top)); }
  .newchat { width:100%; display:flex; align-items:center; gap:8px; justify-content:center; height:40px; border-radius:12px; border:1px solid var(--line);
    background:var(--card); cursor:pointer; font-weight:600; font-size:14px; }
  .newchat:hover, .newchat:focus-visible { border-color:var(--acc); outline:none; }
  .newchat svg { width:16px; height:16px; }
  .side-list { flex:1; overflow:auto; padding:4px 8px 14px; display:flex; flex-direction:column; gap:2px; }
  .side-list .h { margin:10px 8px 4px; font-size:12px; }
  .chat-row { display:flex; align-items:center; border-radius:10px; }
  .chat-row:hover, .chat-row:focus-within, .chat-row[data-current="true"] { background:var(--card); }
  .chat-row[data-current="true"] { box-shadow: inset 3px 0 0 var(--acc); }
  .chat { flex:1; min-width:0; text-align:left; border:0; background:transparent; border-radius:10px; padding:8px 10px; cursor:pointer; display:flex; flex-direction:column; gap:1px; }
  .chat:focus-visible { outline:2px solid var(--acc); outline-offset:-2px; }
  .chat .t { font-size:14px; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
  .chat .d { font-size:12px; color:var(--mute); }
  .del { width:30px; height:30px; flex:0 0 auto; border:0; background:transparent; border-radius:8px; cursor:pointer; color:var(--mute); opacity:0; display:grid; place-items:center; }
  .chat-row:hover .del, .del:focus-visible, .chat-row[data-current="true"] .del { opacity:1; }
  .del:hover, .del:focus-visible { color:var(--err); outline:none; background:var(--soft); }
  .del svg { width:15px; height:15px; }
  @media (hover: none) { .del { opacity:1; } }
  body:not(.embed) .app { padding-top: env(safe-area-inset-top); }

  /* шапка */
  .top { display:flex; align-items:center; gap:10px; padding:12px 10px 10px 16px; border-bottom:1px solid var(--line); flex:0 0 auto; }
  .who { display:flex; align-items:center; gap:10px; min-width:0; flex:1; }
  .mini { width:14px; height:14px; border-radius:50%; flex:0 0 auto; background: radial-gradient(circle at 35% 30%, #ffd2a8, var(--acc) 70%); }
  .who b { font-weight:650; letter-spacing:-.01em; }
  .who small { color:var(--mute); font-size:13px; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
  .icon { width:34px; height:34px; display:inline-grid; place-items:center; border:0; background:transparent; border-radius:10px; cursor:pointer; color:var(--mute); }
  .icon:hover, .icon:focus-visible { background:var(--soft); color:var(--fg); outline:none; }
  .icon:focus-visible { box-shadow:0 0 0 2px var(--acc); }
  .icon svg { width:18px; height:18px; }
  .icon[hidden], .only-embed[hidden] { display:none; }
  body:not(.embed) .only-embed { display:none; }
  body.embed .only-page { display:none; }
  .back { display:none; }
  /* «← Назад» в Командный центр (Макс 17.12, HQ#809): видно сразу, не прячется в иконку. */
  .home { display:inline-flex; align-items:center; gap:6px; height:34px; padding:0 13px 0 9px; flex:0 0 auto; border-radius:999px;
    border:1px solid var(--line); background:var(--card); color:var(--fg); font-weight:600; font-size:14px; text-decoration:none; cursor:pointer; }
  .home:hover, .home:focus-visible { background:var(--soft); outline:none; }
  .home:focus-visible { box-shadow:0 0 0 2px var(--acc); }
  .home svg { width:16px; height:16px; }
  body:not([data-view="talk"]) .home { display:none; }
  body[data-view="history"] .back, body[data-view="costs"] .back, body[data-view="sum"] .back { display:inline-grid; }

  /* меню */
  .menu { position:absolute; right:10px; top:52px; z-index:5; min-width:250px; background:var(--card); border:1px solid var(--line); border-radius:14px;
    box-shadow:0 14px 40px rgba(40,25,10,.16); padding:6px; }
  .menu[hidden] { display:none; }
  .menu button, .menu a { width:100%; display:flex; align-items:center; gap:10px; padding:10px 12px; border:0; background:transparent; border-radius:10px;
    text-align:left; cursor:pointer; color:var(--fg); text-decoration:none; font-size:14px; }
  .menu button:hover, .menu button:focus-visible, .menu a:hover, .menu a:focus-visible { background:var(--soft); outline:none; }
  .menu .sub { display:block; color:var(--mute); font-size:12px; }
  .menu hr { border:0; border-top:1px solid var(--line); margin:4px 6px; }
  .switch { margin-left:auto; width:34px; height:20px; border-radius:999px; background:var(--line); position:relative; flex:0 0 auto; transition:background .2s; }
  .switch::after { content:""; position:absolute; top:2px; left:2px; width:16px; height:16px; border-radius:50%; background:#fff; box-shadow:0 1px 3px rgba(0,0,0,.2); transition:transform .2s; }
  [aria-checked="true"] .switch { background:var(--acc); }
  [aria-checked="true"] .switch::after { transform:translateX(14px); }

  /* виды */
  .view { flex:1; min-width:0; width:100%; min-height:0; overflow-y:auto; overflow-x:hidden; display:none; }
  body[data-view="talk"] #v-talk, body[data-view="history"] #v-history, body[data-view="costs"] #v-costs { display:flex; }
  #v-talk, #v-history, #v-costs { flex-direction:column; }

  /* разговор */
  .stage { flex:1; display:flex; flex-direction:column; align-items:center; justify-content:center; gap:14px; padding:24px 20px; text-align:center; }
  body.has-log .stage { flex:0 0 auto; flex-direction:row; justify-content:flex-start; padding:14px 16px 4px; gap:12px; text-align:left; }
  .dot { width:92px; height:92px; border-radius:50%; border:0; padding:0; cursor:pointer; flex:0 0 auto; position:relative;
    background: radial-gradient(circle at 35% 30%, #ffe0c2, #f0a062 45%, var(--acc) 75%); box-shadow:0 10px 30px rgba(224,122,58,.28);
    transition: transform .35s ease, box-shadow .35s ease, background .35s ease, width .3s ease, height .3s ease; }
  body.has-log .dot { width:40px; height:40px; box-shadow:0 4px 14px rgba(224,122,58,.25); }
  .dot:focus-visible { outline:3px solid var(--fg); outline-offset:4px; }
  .dot::after { content:""; position:absolute; inset:-10px; border-radius:50%; border:2px solid transparent; transition:border-color .3s ease; }
  .dot[data-state="connecting"] { animation: breathe 1.4s ease-in-out infinite; opacity:.8; }
  .dot[data-state="listening"] { background: radial-gradient(circle at 35% 30%, #d5e3ff, #7fa4f0 45%, #3f6fd8 75%); box-shadow:0 10px 30px rgba(63,111,216,.28); }
  .dot[data-state="listening"]::after { border-color:rgba(63,111,216,.22); }
  .dot[data-state="speaking"] { background: radial-gradient(circle at 35% 30%, #d6f6e2, #69c98f 45%, var(--ok) 75%); box-shadow:0 10px 30px rgba(47,157,98,.3); transform:scale(1.06); }
  .dot[data-state="thinking"] { background: radial-gradient(circle at 35% 30%, #fff0c8, #f0c060 45%, var(--warn) 75%); animation: breathe 1.2s ease-in-out infinite; }
  @keyframes breathe { 50% { transform:scale(.92); } }
  .stage h2 { margin:0; font-size:20px; font-weight:650; letter-spacing:-.02em; }
  body.has-log .stage h2 { font-size:15px; }
  .stage p { margin:0; color:var(--mute); font-size:14px; max-width:320px; }
  body.has-log .stage .tips { display:none; }
  .tips { display:flex; flex-direction:column; gap:6px; margin-top:6px; }
  .tip { background:var(--soft); border-radius:999px; padding:7px 14px; font-size:13px; color:var(--mute); }
  .tip b { color:var(--fg); font-weight:600; }

  #log { flex:1; display:flex; flex-direction:column; gap:10px; padding:8px 16px 16px; }
  body:not(.has-log) #log { display:none; }
  .msg { max-width:86%; padding:10px 14px; border-radius:18px; white-space:pre-wrap; word-wrap:break-word; }
  .msg.you { align-self:flex-end; background:var(--you); color:var(--you-fg); border-bottom-right-radius:6px; }
  .msg.voice { align-self:flex-start; background:var(--card); border:1px solid var(--line); border-bottom-left-radius:6px; }
  .msg.jarvis { align-self:flex-start; background:var(--acc-soft); border-bottom-left-radius:6px; }
  .msg.jarvis .lbl { display:block; font-size:11px; font-weight:650; letter-spacing:.02em; color:var(--acc); margin-bottom:2px; text-transform:uppercase; }
  .msg.jarvis.long:not(.open) .txt { display:-webkit-box; -webkit-line-clamp:5; -webkit-box-orient:vertical; overflow:hidden; }
  .msg.jarvis .more { border:0; background:transparent; color:var(--acc); padding:4px 0 0; cursor:pointer; font-size:13px; font-weight:600; }
  .msg.sys { align-self:center; background:transparent; color:var(--mute); font-size:12.5px; padding:2px 8px; text-align:center; }
  .msg.live { opacity:.65; }

  /* нижняя панель */
  .bar { flex:0 0 auto; display:flex; align-items:center; justify-content:center; gap:10px; padding:12px 12px max(14px, env(safe-area-inset-bottom));
    border-top:1px solid var(--line); background:var(--bg); }
  /* видео-превью камеры или экрана */
  .vprev { flex:0 0 auto; min-width:0; max-width:calc(100% - 32px); margin:4px 16px 6px; border:1px solid var(--line); border-radius:var(--radius); background:var(--card); overflow:hidden; }
  .vprev[hidden] { display:none; }
  .vprev video { display:block; width:100%; max-width:100%; height:auto; max-height:170px; object-fit:cover; background:#000; }
  .vprev video.screen { object-fit:contain; }
  .vmeta { display:flex; align-items:center; gap:8px; padding:7px 10px; font-size:12.5px; color:var(--mute); border-top:1px solid var(--line); }
  .vdot { width:8px; height:8px; border-radius:50%; background:var(--ok); flex:0 0 auto; animation: breathe 1.6s ease-in-out infinite; }
  .vstop { margin-left:auto; border:1px solid var(--line); background:var(--soft); color:var(--fg); border-radius:999px; padding:4px 10px; cursor:pointer; font-size:12px; font-weight:600; }
  .vstop:hover, .vstop:focus-visible { background:var(--err); color:#fff; border-color:transparent; outline:none; }
  body:not([data-view="talk"]) .bar, body:not([data-view="talk"]) .compose { display:none; }
  /* написать Jarvis текстом (HQ#839): тот же чат, без голоса */
  #pending { flex:0 0 auto; max-height:24vh; overflow:auto; }
  body:not([data-view="talk"]) #pending { display:none; }
  #pending > div { display:flex; align-items:center; gap:8px; padding:6px 16px; background:var(--soft); border-top:1px solid var(--line); }
  #pending button { background:none; border:none; font-size:14px; cursor:pointer; padding:9px 0; min-height:40px; }
  #pending button:first-child { flex:1; min-width:0; text-align:left; overflow:hidden; white-space:nowrap; text-overflow:ellipsis; }
  #pending button:last-child { color:var(--err); font-weight:600; }
  .compose { flex:0 0 auto; display:flex; gap:8px; padding:10px 16px 0; background:var(--bg); border-top:1px solid var(--line); }
  .compose input { flex:1; min-width:0; height:42px; border-radius:999px; border:1px solid var(--line); background:var(--card); color:var(--fg);
    padding:0 16px; font:inherit; }
  .compose input:focus-visible { outline:2px solid var(--acc); outline-offset:1px; }
  .compose .round { width:42px; height:42px; }
  .compose + .bar { border-top:0; }
  .round { width:46px; height:46px; flex:0 0 auto; border-radius:50%; border:1px solid var(--line); background:var(--card); display:grid; place-items:center; cursor:pointer; color:var(--fg); }
  .round svg { width:20px; height:20px; }
  .round:focus-visible, .main:focus-visible { outline:3px solid var(--acc); outline-offset:2px; }
  .round[disabled] { opacity:.35; cursor:default; }
  .round[aria-pressed="true"] { background:var(--err); color:#fff; border-color:transparent; }
  .round.share[aria-pressed="true"] { background:var(--ok); color:#fff; border-color:transparent; }
  .round[hidden] { display:none; }
  .main { min-width:128px; height:50px; padding:0 18px; border-radius:999px; border:0; cursor:pointer; font-weight:650; font-size:15px; white-space:nowrap;
    background:var(--fg); color:var(--bg); display:flex; align-items:center; justify-content:center; gap:8px; }
  .main.stop { background:var(--err); color:#fff; }
  @media (max-width: 420px) {
    .bar { gap:8px; padding:10px 10px max(12px, env(safe-area-inset-bottom)); }
    .round { width:42px; height:42px; }
    .main { min-width:0; height:46px; padding:0 15px; font-size:14px; }
  }

  /* история и расходы */
  .pad { padding:14px 16px 20px; display:flex; flex-direction:column; gap:10px; }
  .h { font-size:13px; color:var(--mute); margin:6px 2px 0; }
  .item { text-align:left; width:100%; background:var(--card); border:1px solid var(--line); border-radius:var(--radius); padding:12px 14px; cursor:pointer; display:flex; flex-direction:column; gap:3px; }
  .item:hover, .item:focus-visible { border-color:var(--acc); outline:none; }
  .item .t { font-weight:600; }
  .item .p { color:var(--mute); font-size:13px; display:-webkit-box; -webkit-line-clamp:2; -webkit-box-orient:vertical; overflow:hidden; }
  .item .m { color:var(--mute); font-size:12px; display:flex; gap:8px; flex-wrap:wrap; }
  .badge { background:var(--soft); border-radius:999px; padding:1px 8px; }
  .empty { color:var(--mute); text-align:center; padding:40px 20px; }
  .note { color:var(--mute); font-size:12.5px; }
  .card { background:var(--card); border:1px solid var(--line); border-radius:var(--radius); padding:12px 14px; }
  .card table { width:100%; border-collapse:collapse; font-size:14px; }
  .card td { padding:5px 0; } .card td:last-child { text-align:right; font-variant-numeric:tabular-nums; }
  .bars { display:flex; gap:5px; align-items:flex-end; height:56px; margin:8px 0 2px; }
  .bars div { flex:1; background:var(--acc); opacity:.75; border-radius:4px 4px 0 0; min-height:2px; }
  .days { display:flex; gap:5px; font-size:10.5px; color:var(--mute); } .days span { flex:1; text-align:center; }
  /* резюме разговора как в Granola (HQ#811) */
  body[data-view="sum"] #v-sum { display:flex; } #v-sum { flex-direction:column; }
  .sum { background:var(--card); border:1px solid var(--line); border-radius:var(--radius); padding:16px 16px 6px; }
  .sum .when { color:var(--mute); font-size:12.5px; }
  .sum h3 { margin:2px 0 8px; font-size:18px; letter-spacing:-.01em; }
  .sum h4 { margin:12px 0 4px; font-size:13px; font-weight:650; color:var(--mute); }
  .sum ul { margin:0 0 6px; padding-left:20px; } .sum li { margin:3px 0; }
  .sum .none { color:var(--mute); font-size:14px; margin:0 0 6px; }
  .sum-actions { display:flex; gap:8px; flex-wrap:wrap; }
  .pill { border:1px solid var(--line); background:var(--card); border-radius:999px; padding:8px 14px; cursor:pointer; font-size:14px; font-weight:600; }
  .pill:hover, .pill:focus-visible { background:var(--soft); outline:none; }
  .pill.primary { background:var(--fg); color:var(--bg); border-color:transparent; }
  @media (prefers-reduced-motion: reduce) { .dot, .vdot, .switch, .switch::after { transition:none; animation:none !important; } .dot[data-state="speaking"] { transform:none; } }
  .sr { position:absolute; width:1px; height:1px; overflow:hidden; clip:rect(0 0 0 0); }
</style>
</head>
<body data-view="talk">
<div class="shell">
<aside class="side" id="side" aria-label="Чаты с Jarvis">
  <div class="side-top"><button class="newchat" id="side-new" type="button">
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"><path d="M12 5v14M5 12h14"/></svg>Новый чат</button></div>
  <nav class="side-list" id="side-list" aria-label="Прошлые чаты"><p class="note" style="padding:8px">Загружаю…</p></nav>
</aside>
<div class="app">
  <header class="top">
    <a class="home" id="home" href="/" title="Вернуться в Командный центр" aria-label="Назад в Командный центр">
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M15 18l-6-6 6-6"/></svg>Назад</a>
    <button class="icon back" id="back" type="button" aria-label="Назад к разговору" title="Назад">
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M15 18l-6-6 6-6"/></svg></button>
    <div class="who"><span class="mini" aria-hidden="true"></span><b id="title">Jarvis</b><small id="sub" aria-live="polite">готов</small></div>
    <button class="icon" id="hist" type="button" aria-label="Чаты" title="Чаты">
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 12a9 9 0 1 0 3-6.7L3 8"/><path d="M3 3v5h5"/><path d="M12 7v5l3 2"/></svg></button>
    <button class="icon" id="more" type="button" aria-label="Меню" title="Меню" aria-haspopup="menu" aria-expanded="false" aria-controls="menu">
      <svg viewBox="0 0 24 24" fill="currentColor"><circle cx="5" cy="12" r="1.8"/><circle cx="12" cy="12" r="1.8"/><circle cx="19" cy="12" r="1.8"/></svg></button>
    <button class="icon only-embed" id="min" type="button" aria-label="Свернуть, разговор продолжится" title="Свернуть (Esc)">
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M5 18h14"/></svg></button>
    <button class="icon only-embed" id="off" type="button" aria-label="Выключить Jarvis" title="Выключить">
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M6 6l12 12M18 6L6 18"/></svg></button>
  </header>
  <div class="menu" id="menu" role="menu" hidden>
    <button type="button" role="menuitemcheckbox" id="m-wake" aria-checked="false"><span>«Hey Jarvis»<span class="sub" id="m-wake-sub">включать голосом</span></span><span class="switch" aria-hidden="true"></span></button>
    <button type="button" role="menuitem" id="m-hist">🗂 Чаты</button>
    <button type="button" role="menuitem" id="m-new"><span>✨ Новый чат<span class="sub">Jarvis начнёт с чистого листа</span></span></button>
    <button type="button" role="menuitem" id="m-costs">💸 Расходы</button>
    <hr>
    <a role="menuitem" class="only-embed" href="/voice" target="_blank" rel="noopener">↗ Открыть отдельно</a>
    <button type="button" role="menuitem" id="m-help">❔ Как говорить с Jarvis</button>
  </div>

  <main class="view" id="v-talk">
    <section class="stage">
      <button class="dot" id="dot" type="button" data-state="idle" aria-label="Начать разговор"></button>
      <div>
        <h2 id="headline">Привет, Макс</h2>
        <p id="status" role="status">Нажми на точку или скажи «Hey Jarvis».</p>
      </div>
      <div class="tips" id="tips">
        <span class="tip">Начать: <b>«Hey Jarvis»</b> или точка</span>
        <span class="tip">Закончить: <b>«Джарвис, выключись»</b> или <b>«заверши сессию»</b></span>
      </div>
    </section>
    <div class="vprev" id="vprev" hidden>
      <video id="vvid" autoplay muted playsinline></video>
      <div class="vmeta"><span class="vdot" aria-hidden="true"></span><span id="vlabel">Камера видна Jarvis</span><button type="button" class="vstop" id="vstop">Остановить</button></div>
    </div>
    <div id="log" aria-live="polite"></div>
  </main>

  <section class="view" id="v-history" aria-label="Чаты"><div class="pad" id="hist-body"><p class="empty">Загружаю…</p></div></section>
  <section class="view" id="v-sum" aria-label="Резюме разговора"><div class="pad" id="sum-body"></div></section>
  <section class="view" id="v-costs" aria-label="Расходы"><div class="pad" id="costs-body"><p class="empty">Загружаю…</p></div></section>

  <div id="pending" aria-label="Задачи Jarvis" aria-live="polite"></div>
  <form class="compose" id="compose" autocomplete="off">
    <input id="say" type="text" maxlength="2000" placeholder="Написать Jarvis…" aria-label="Написать Jarvis">
    <button class="round" id="say-send" type="submit" aria-label="Отправить" title="Отправить">
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M5 12h14M13 6l6 6-6 6"/></svg></button>
  </form>
  <footer class="bar" id="bar">
    <button class="round" id="mute" type="button" aria-pressed="false" aria-label="Выключить микрофон" title="Микрофон" disabled>
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5 11a7 7 0 0 0 14 0M12 18v3"/></svg></button>
    <button class="round share" id="cam" type="button" aria-pressed="false" aria-label="Показать камеру" title="Камера" disabled>
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M23 7l-7 5 7 5V7z"/><rect x="1" y="5" width="15" height="14" rx="2"/></svg></button>
    <button class="main" id="main" type="button">Начать разговор</button>
    <button class="round share" id="screen" type="button" aria-pressed="false" aria-label="Показать экран" title="Экран" disabled>
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="2" y="3" width="20" height="14" rx="2"/><path d="M8 21h8M12 17v4"/></svg></button>
    <button class="round" id="fresh" type="button" aria-label="Новый чат" title="Новый чат">
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 5v14M5 12h14"/></svg></button>
  </footer>
</div>
</div>
<script>
(() => {
  const $ = id => document.getElementById(id);
  const dot = $('dot'), statusEl = $('status'), headline = $('headline'), sub = $('sub'), log = $('log');
  const mainBtn = $('main'), muteBtn = $('mute'), camBtn = $('cam'), screenBtn = $('screen'), freshBtn = $('fresh'), menu = $('menu'), moreBtn = $('more');
  const vprev = $('vprev'), vvid = $('vvid'), vlabel = $('vlabel'), vstopBtn = $('vstop');
  const supportsScreen = !!(navigator.mediaDevices && typeof navigator.mediaDevices.getDisplayMedia === 'function');
  if (!supportsScreen) screenBtn.hidden = true;
  const supportsVideoModel = m => /^gpt-live-(?:1\.(?:[2-9]|\d{2,})|[2-9]\d*)(?:$|[-.])/i.test(String(m || ''));
  const APPEND_LIMIT = 1400;
  // «Спасибо за работу, выключайся» и похожие (Макс 13.12). Короткие слова — только целой фразой, длинные — где угодно.
  const STOP_ONLY = /^\s*((джарвис|jarvis)[\s,]+)?(стоп|хватит|отбой|пока|stop|bye|goodbye|выключись|выключайся|отключись|отключайся|закончи(м)?( разговор)?|заверши(м)?( (сессию|разговор))?|завершай( (сессию|разговор))?|это (всё|все)|на сегодня (всё|все))[\s.!,]*(джарвис|jarvis)?[\s.!,]*(пожалуйста|please)?[\s.!]*$/i;
  // Длинные фразы — в конце короткой реплики (до 7 слов): «передай команде спасибо за работу» не выключает.
  const STOP_END = /(выключайся|выключись|отключайся|отключись|спасибо за работу|конец связи|заканчиваем разговор|закончим разговор|заверши(м)? (сессию|разговор)|завершай (сессию|разговор)|до свидания|thank you|thanks|goodbye|that'?s all)[\s.!,]*(джарвис|jarvis)?[\s.!,]*(пожалуйста|please)?[\s.!]*$/i;
  // Вопрос о выключении — не команда (Макс 17.12): «как тебя выключить?», «а если скажу „выключись“, что будет?»,
  // «не выключайся». Знак вопроса, вопросительное начало или «как/чтобы … выключ…» — разговор продолжается.
  const NOT_STOP = /\?|^\s*((джарвис|jarvis)[\s,]+)?(а\s+)?(как|почему|зачем|что|когда|где|можно|можешь|сможешь|если|how|why|what|can|could|should|do you)(\s|$)|(^|\s)(как|чтобы|если)\s.*(выключ|отключ|заверш|законч)|(^|\s)не\s+(выключайся|выключись|отключайся|отключись|завершай|заканчивай)/i;
  const isStop = t => { t = (t || '').trim(); if (!t || NOT_STOP.test(t)) return false;
    return STOP_ONLY.test(t) || (STOP_END.test(t) && t.split(/\s+/).length <= 7); };
  let pc = null, dc = null, mic = null, audio = null, transcript = [], activeDelegation = null, muted = false, counter = 0;
  let videoTx = null, videoReady = false, shareMode = null, shareStream = null, shareTrack = null, sharingBusy = false, videoMs = 0, videoStartedAt = 0;
  let userBuf = '', userBubble = null, voiceBuf = '', voiceBubble = null, settleTimer = null, voiceTimer = null, speaking = false, probe = null;
  let turns = [], convId = null, saveTimer = null, localWake = null, saving = null;

  const params = new URLSearchParams(location.search), EMBED = params.get('embed') === '1' && window.parent !== window;
  // Orange Audio's tag for the talk it opened this page for (?talk=…, HQ#828): read once and removed from the address,
  // so a reload, a synced tab or a copied link does not carry it into another talk; only the page's first talk sends it.
  const TALK = /^[A-Za-z0-9-]{1,64}$/.test(params.get('talk') || '') ? params.get('talk') : undefined;
  if (params.has('talk')) {
    params.delete('talk');
    try { history.replaceState(history.state, '', location.pathname + (params.toString() ? '?' + params : '') + location.hash); } catch (e) {}
  }
  let talkSid = null;
  if (EMBED) document.body.classList.add('embed');
  const toParent = msg => { if (EMBED) try { window.parent.postMessage(msg, location.origin); } catch (e) {} };

  const api = async (method, path, body) => {
    const r = await fetch(path, { method, credentials: 'same-origin', keepalive: !!(body && (body.cancel_call || body.cancel_job)),
      headers: body ? { 'Content-Type': 'application/json' } : {}, body: body ? JSON.stringify(body) : undefined });
    let data = {}; try { data = await r.json(); } catch (e) {}
    if (!r.ok) throw new Error(data.error || data.state || ('HTTP ' + r.status));
    return data;
  };
  const scrollDown = () => { const v = $('v-talk'); v.scrollTop = v.scrollHeight; };
  function bubble(cls, text) {
    document.body.classList.add('has-log');
    const d = document.createElement('div'); d.className = 'msg ' + cls;
    if (cls === 'jarvis') {
      d.innerHTML = '<span class="lbl">Jarvis · подробно</span><span class="txt"></span>';
      d.querySelector('.txt').textContent = text;
      if (text.length > 320) { d.classList.add('long'); const b = document.createElement('button'); b.type = 'button'; b.className = 'more'; b.textContent = 'Показать полностью';
        b.addEventListener('click', () => { d.classList.toggle('open'); b.textContent = d.classList.contains('open') ? 'Свернуть' : 'Показать полностью'; }); d.appendChild(b); }
    } else d.textContent = text;
    log.appendChild(d); scrollDown(); return d;
  }
  const note = text => bubble('sys', text);
  // Ответ Jarvis — в свой чат, даже если Макс уже открыл другой (HQ#839): там он не показывается, но сохраняется.
  let opening = null;
  // Keep the append-only upload buffer independent of display order. Moving a
  // server reply ahead of a local question must never advance its save cursor.
  const visibleTurns = new Map();
  // Match the history writer's MAX_TEXT in Unicode code points.
  const turnKey = t => JSON.stringify([t.who, t.at, t.text.length <= 4000 ? t.text : Array.from(t.text).slice(0, 4000).join('')]);
  function showTurn(t, position, node) {
    const key = turnKey(t), old = visibleTurns.get(key);
    if (old) { if (position != null) old.position = position; return; }
    visibleTurns.set(key, { node: node || bubble(t.who, t.text), position, at: t.at });
  }
  function orderTurns() {
    // Positions come from the same file for speech, typed questions and
    // worker replies. Leave unacknowledged speech at the end until saved.
    const ordered = [...visibleTurns.values()].sort((a, b) =>
      (a.position ?? Infinity) - (b.position ?? Infinity) || a.at - b.at);
    let next;
    for (let i = ordered.length - 1; i >= 0; --i) {
      const { node } = ordered[i];
      if (next && (next.compareDocumentPosition(node) & Node.DOCUMENT_POSITION_FOLLOWING)) next.before(node);
      next = node;
    }
  }
  function showCommitted(conv, saved) {
    // A GET may have captured the chat just before another tab, job or
    // earlier opening of the same chat committed these turns.
    if (opening && opening.id === conv) opening.arrivals.push(...saved);
    if (conv === convId) {
      for (const t of saved) showTurn(t, t.position);
      orderTurns();
    }
  }
  function keepAnswer(conv, text, saved) {
    if (saved && saved.length) {
      showCommitted(conv, saved);
      refreshChats(); return;
    }
    if (conv === convId) { addTurn('jarvis', text); return; }
    if (!conv || goneIds.has(conv)) return;
    fetch('/api/jarvis-voice/history', { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ id: conv, from: 0, turns: [{ who: 'jarvis', text, at: Date.now() }] }) }).then(() => refreshChats()).catch(() => {});
  }

  // ---------- история: реплики → Mac mini (история + corp-crm) ----------
  const newConvId = () => 'v' + Date.now().toString(36) + Math.random().toString(36).slice(2, 8);
  function addTurn(who, text, node) {
    text = (text || '').replace(/\s+/g, ' ').trim(); if (!text) return;
    const t = { who, text, at: Date.now() };
    turns.push(t); showTurn(t, null, node); scheduleSave();
  }
  function scheduleSave() { clearTimeout(saveTimer); saveTimer = setTimeout(() => saveNow(false), 4000); }
  // Шлём только новые реплики (from = сколько уже на Mac mini): тело маленькое, keepalive переживает закрытие вкладки.
  const SAVE_BATCH = window.__JV_SAVE_BATCH || 400;  // = MAX_BATCH в jarvis_voice_history.py (тест ставит меньше)
  const goneIds = new Set();  // чаты, удалённые из списка (на этом или другом Mac): их не создаём заново
  // Each opening owns a different append-only buffer, even for the same
  // conversation. A question waits for its own prefix, never a later GET.
  const savedThrough = new WeakMap();
  function saveNow(ended, question = false) {
    clearTimeout(saveTimer);
    const id = convId, buffer = turns, target = buffer.length;
    if (!id || !target || goneIds.has(id)) return Promise.resolve(false);
    const run = async () => {
      let failures = 0, resynced = false;
      while (!goneIds.has(id)) {
        const from = savedThrough.get(buffer) || 0;
        if (from >= target && !ended) return true;
        const part = buffer.slice(from, Math.min(target, from + SAVE_BATCH));
        const through = from + part.length, more = through < target;
        const body = JSON.stringify({ id, from, turns: part, ended: !!ended && !more });
        let r, d;
        try {
          r = await fetch('/api/jarvis-voice/history', { method: 'POST', credentials: 'same-origin',
            keepalive: new TextEncoder().encode(body).length < 60000,
            headers: { 'Content-Type': 'application/json' }, body });
          d = await r.json();
        } catch (e) { /* retry the same prefix on a lost acknowledgement */ }
        if (r?.ok && d?.ok && !d.truncated && d.saved !== false) {
          savedThrough.set(buffer, through);
          if (part.length) showCommitted(id, part.map((t, i) => ({
            ...t, position: d.positions?.[i] ?? (d.have ?? through) - part.length + i
          })));
          if (buffer === turns) saveFailed(false);
          if (more) { failures = 0; continue; }
          if (!chatIds.has(id) || ended) refreshChats().catch(() => {});
          return true;
        }
        if (r?.status === 410) {
          goneIds.add(id);
          if (id === convId) note('🗑 Этот чат удалён из списка — новые реплики сюда не сохраняются. Начни новый чат.');
          return false;
        }
        if (r?.status === 409 && !resynced) {
          resynced = true; savedThrough.set(buffer, 0); continue;
        }
        if (question && ++failures < 2) continue;
        if (buffer === turns) saveFailed(true);
        return false;
      }
      return false;
    };
    saving = (saving || Promise.resolve()).then(run, run);
    return saving;
  }
  async function saveQuestion(conv) {
    if (conv !== convId || !await saveNow(false, true)) {
      throw new Error('Вопрос не сохранён. Запрос не запущен.');
    }
  }
  let failNoted = false;
  function saveFailed(bad) { if (bad && !failNoted) { failNoted = true; note('⚠️ Не сохраняется на Mac mini — разговор пока только в этой вкладке'); } if (!bad) failNoted = false; }

  // ---------- состояние ----------
  const STATE_TEXT = { idle: 'готов', connecting: 'подключаюсь…', listening: 'слушаю', speaking: 'говорю', thinking: 'думаю…' };
  const setState = (s, text) => {
    dot.dataset.state = s; sub.textContent = STATE_TEXT[s] || '';
    if (text !== undefined) statusEl.textContent = text;
    const live = s !== 'idle';
    headline.textContent = { idle: document.body.classList.contains('has-log') ? 'Jarvis' : 'Привет, Макс', connecting: 'Подключаюсь…', listening: 'Слушаю',
      speaking: 'Говорю', thinking: 'Думаю…' }[s] || 'Jarvis';
    dot.setAttribute('aria-label', live ? 'Закончить разговор' : 'Начать разговор');
    mainBtn.textContent = live ? 'Закончить' : 'Начать разговор'; mainBtn.classList.toggle('stop', live);
    muteBtn.disabled = !live;
    syncVideoButtons();
    if (localWake) { if (live) localWake.pause(); else localWake.resume(); }
    toParent({ type: 'jarvis-voice-state', state: s });
  };
  function syncVideoButtons() {
    const can = !finished && !!videoTx && videoReady && !sharingBusy;
    camBtn.disabled = !can;
    screenBtn.disabled = !can || !supportsScreen;
    camBtn.setAttribute('aria-pressed', String(shareMode === 'camera'));
    camBtn.setAttribute('aria-label', shareMode === 'camera' ? 'Выключить камеру' : 'Показать камеру');
    screenBtn.setAttribute('aria-pressed', String(shareMode === 'screen'));
    screenBtn.setAttribute('aria-label', shareMode === 'screen' ? 'Остановить показ экрана' : 'Показать экран');
  }
  const activeVideoSeconds = () => Math.round((videoMs + (videoStartedAt ? Math.max(0, Date.now() - videoStartedAt) : 0)) / 1000);
  function releaseVideoStream() {
    if (videoStartedAt) { videoMs += Math.max(0, Date.now() - videoStartedAt); videoStartedAt = 0; }
    if (shareStream) shareStream.getTracks().forEach(t => t.stop());
    shareStream = null; shareTrack = null; shareMode = null;
    vvid.srcObject = null; vvid.classList.remove('screen'); vprev.hidden = true;
    syncVideoButtons();
  }
  function sendVideoSync(kind, active) {
    if (active) {
      send({ type: 'session.thinking.append', event_id: nextId('vid'), delegation_id: null,
        content: kind === 'screen' ? 'Макс включил показ экрана.' : 'Макс включил камеру.' });
      send({ type: 'session.instructions.append', event_id: nextId('vinst'), delegation_id: null,
        content: (kind === 'screen'
          ? 'The user is sharing their screen now. Use new frames to describe what is on screen.'
          : 'The user is sharing their camera now. Use new frames to describe what is visible.') + " Don't announce this change." });
    } else {
      send({ type: 'session.thinking.append', event_id: nextId('vid'), delegation_id: null,
        content: 'Макс выключил видео. Прошлые кадры устарели.' });
      send({ type: 'session.instructions.append', event_id: nextId('vinst'), delegation_id: null,
        content: "Video sharing is now off. Treat earlier images as history. If asked what is visible now, say you have no live view. Don't announce this change." });
    }
  }
  async function stopVideo(silent = false) {
    const currentTx = videoTx;
    const had = !!shareMode;
    releaseVideoStream();
    if (currentTx && currentTx.sender) {
      try { await currentTx.sender.replaceTrack(null); } catch (e) {}
    }
    if (had && !silent && !finished) {
      sendVideoSync(null, false);
      note('Видео выключено.');
      statusEl.textContent = 'Видео выключено · говорю по голосу.';
    }
  }
  async function toggleVideo(kind) {
    const currentTx = videoTx;
    if (finished || !currentTx || !videoReady || sharingBusy) return;
    if (shareMode === kind) { await stopVideo(false); return; }
    sharingBusy = true; syncVideoButtons();
    let newStream = null;
    try {
      newStream = kind === 'screen'
        ? await navigator.mediaDevices.getDisplayMedia({ video: true, audio: false })
        : await navigator.mediaDevices.getUserMedia({ video: true });
      const [track] = newStream.getVideoTracks();
      if (!track || finished || currentTx !== videoTx) {
        newStream.getTracks().forEach(t => t.stop());
        return;
      }
      const prevStream = shareStream;
      await currentTx.sender.replaceTrack(track);
      if (finished || currentTx !== videoTx) {
        newStream.getTracks().forEach(t => t.stop());
        try { await currentTx.sender.replaceTrack(null); } catch (e) {}
        return;
      }
      shareStream = newStream; shareTrack = track; shareMode = kind;
      if (prevStream) prevStream.getTracks().forEach(t => t.stop());
      if (!videoStartedAt) videoStartedAt = Date.now();
      vvid.srcObject = newStream;
      vvid.classList.toggle('screen', kind === 'screen');
      vlabel.textContent = kind === 'screen' ? 'Экран виден Jarvis' : 'Камера видна Jarvis';
      vprev.hidden = false;
      if (track.readyState === 'ended') { await stopVideo(false); return; }
      track.addEventListener('ended', () => { if (shareTrack === track) stopVideo(false); });
      sendVideoSync(kind, true);
      note(kind === 'screen' ? '🖥️ Экран виден Jarvis' : '📷 Камера видна Jarvis');
      statusEl.textContent = kind === 'screen' ? 'Показываю экран Jarvis.' : 'Показываю камеру Jarvis.';
    } catch (e) {
      if (newStream) newStream.getTracks().forEach(t => t.stop());
      if (e && e.name === 'NotAllowedError') {
        note(kind === 'screen' ? '⚠️ Доступ к экрану не выдан — продолжаем голосом.' : '⚠️ Нет доступа к камере — продолжаем голосом.');
      } else if (e && e.name !== 'AbortError') {
        note('⚠️ Не удалось включить ' + (kind === 'screen' ? 'экран' : 'камеру') + ': ' + (e.message || e));
      }
    } finally {
      if (currentTx === videoTx) { sharingBusy = false; syncVideoButtons(); }
    }
  }
  const send = ev => { if (dc && dc.readyState === 'open') { dc.send(JSON.stringify(ev)); return true; } return false; };
  const nextId = p => p + '_' + (++counter);
  const chunks = text => { const clean = text.replace(/\s+/g, ' ').trim(); if (!clean) return [];
    const out = []; let cur = '';
    for (const s of clean.split(/(?<=[.!?])\s+/)) {
      if (s.length > APPEND_LIMIT) { if (cur) { out.push(cur); cur = ''; } for (let i = 0; i < s.length; i += APPEND_LIMIT) out.push(s.slice(i, i + APPEND_LIMIT)); continue; }
      const c = cur ? cur + ' ' + s : s; if (c.length > APPEND_LIMIT) { out.push(cur); cur = s; } else cur = c; }
    if (cur) out.push(cur); return out; };
  const speak = (id, text) => chunks(text).forEach(c => send({ type: 'session.commentary.append', delegation_id: id, event_id: nextId('say'), content: c }));
  const think = (id, text) => send({ type: 'session.thinking.append', delegation_id: id, event_id: nextId('think'), content: text.slice(0, APPEND_LIMIT) });

  function delegationPrompt() {
    const last = transcript.at(-1); if (!last) return { prompt: '', context: '' };
    const ts = [];
    for (const f of transcript) {
      const t = ts.at(-1);
      if (t && t.who === f.who && f.start - t.end < 1500) { t.text += f.text; t.end = f.end; }
      else ts.push({ who: f.who, text: f.text, end: f.end });
    }
    const lastUser = [...ts].reverse().find(t => t.who === 'user');
    const context = ts.filter(t => t !== lastUser).map(t => (t.who === 'user' ? 'User' : 'Voice assistant') + ': ' + t.text.replace(/\s+/g, ' ').trim()).filter(l => !l.endsWith(': ')).join('\n').slice(-20000);
    const prompt = (lastUser ? lastUser.text : '').replace(/\s+/g, ' ').trim();
    return { prompt: prompt || context.slice(-400), context };
  }

  // Only spoken requests belong to this call. A late POST response still
  // carries the original call object, even after a new conversation starts.
  let voiceCall = { stopped: false, id: newConvId() };
  function cancelVoiceCall(id) {
    api('POST', '/api/jarvis-voice/ask', { voice_call: id, cancel_call: true }).catch(() => note('Не удалось подтвердить остановку задачи.'));
  }
  async function askVoice(call, body) {
    if (call.stopped) return null;
    const job = await api('POST', '/api/jarvis-voice/ask', { ...body, voice_call: call.id, background: true });
    return call.stopped ? null : job;
  }
  async function onDelegation(id) {
    const call = voiceCall;
    const { prompt, context } = delegationPrompt();
    if (isStop(prompt)) { stop('phrase'); return; }
    const vc = volumeCmd(prompt); if (vc) { if (userBuf) flushUser(); speak(id, volumeSay(vc)); return; }
    const conv = convId; activeDelegation = id; lastDelegationAt = Date.now(); setState('thinking', 'Jarvis смотрит на Mac mini…');
    think(id, 'Jarvis уже смотрит, это займёт несколько секунд.');
    const current = () => !call.stopped && voiceCall === call && activeDelegation === id && convId === conv;
    try {
      flushUser(true); await saveQuestion(conv);
      if (call.stopped) return;
      const job = await askVoice(call, { text: prompt, context, conv: conv || undefined });
      if (!job) return;
      let lastTool = null;
      const st = await trackJob(job.id, conv, prompt, s => {
        if (!current()) return;
        if (s.seconds >= 20) {
          speak(id, 'Продолжаю в фоне. Ответ появится в этом чате.');
          activeDelegation = null; setState('listening', 'Слушаю');
        } else if (s.tool && s.tool !== lastTool) {
          lastTool = s.tool; think(id, 'Jarvis работает: ' + s.tool); statusEl.textContent = 'Jarvis работает: ' + s.tool;
        }
      });
      if (current()) {
        speak(id, st.state === 'done' ? st.text || 'Готово.' : jobError(st));
        activeDelegation = null; setState(speaking ? 'speaking' : 'listening', 'Слушаю');
      }
    } catch (e) {
      if (!current()) return;
      speak(id, 'Нет связи с Jarvis на Mac mini.'); activeDelegation = null; setState('listening', 'Ошибка: ' + e.message);
    }
  }

  function flushVoice() { clearTimeout(voiceTimer); if (voiceBuf.trim()) { addTurn('voice', voiceBuf, voiceBubble); if (voiceBubble) voiceBubble.classList.remove('live'); } voiceBuf = ''; voiceBubble = null; }
  function flushUser(delegated = false) {
    clearTimeout(settleTimer); const u = userBuf; userBuf = '';
    const node = userBubble; if (node) node.classList.remove('live'); userBubble = null;
    if (u.trim()) { addTurn('you', u, node); const vc = volumeCmd(u);
      if (isStop(u)) stop('phrase'); else if (vc) setVolume(vc); else if (!delegated && ACTION.test(u)) ensureBrain(u); }
  }
  // Громкость голоса (Макс 17.12, HQ#833: «громче» / «тише» / «на максимум», «голос иногда плохо слышно»).
  // До 100% — громкость самого плеера (прежний путь звука). Выше — усиление WebAudio до ×3 с лимитером, чтобы не
  // хрипело. Уровень помнит этот браузер между разговорами.
  const GAINS = [0.3, 0.5, 0.7, 1, 1.3, 1.7, 2.2, 3];
  // Команда — только если вся реплика про громкость («Джарвис, сделай погромче, пожалуйста»). «Запомни слово тише» и
  // «напомни сделать музыку тише» — не команда, они идут к Jarvis как раньше.
  const VOL_FILL = new Set(['джарвис', 'жарвис', 'jarvis', 'пожалуйста', 'please', 'сделай', 'давай', 'можно', 'ещё', 'еще',
    'чуть', 'чуть-чуть', 'немного', 'немножко', 'говори', 'ну', 'а', 'так', 'ок', 'окей', 'ok', 'бы', 'a', 'bit', 'little']);
  const VOL_MAX = /^((громкость|звук) )?(на максимум|на полную)( громкость)?$|^максимальн\S* громкость$|^(max|maximum|full) volume$/;
  const VOL_UP = /^(((звук|голос) )?(по)?громче( (по)?громче)*( (звук|голос))?|(прибавь|добавь|увеличь) (звук|громкость)|louder|volume up|turn it up)$/;
  const VOL_DOWN = /^(((звук|голос) )?(по)?тише( (по)?тише)*( (звук|голос))?|(убавь|уменьши) (звук|громкость)|quieter|volume down|turn it down)$/;
  const volumeCmd = t => {
    const w = String(t || '').toLowerCase().replace(/[^\p{L}\s-]/gu, ' ').split(/\s+/).filter(x => x && !VOL_FILL.has(x));
    if (!w.length || w.length > 6) return null; const r = w.join(' ');
    return VOL_MAX.test(r) ? 'max' : VOL_UP.test(r) ? 'up' : VOL_DOWN.test(r) ? 'down' : null; };
  const VOL_KEY = 'jarvis-voice.gain.v1';
  let gainIdx = (() => { try { const i = GAINS.indexOf(Number(localStorage.getItem(VOL_KEY))); return i >= 0 ? i : 3; } catch (e) { return 3; } })();
  let boostOut = null, volMsg = '';
  const volPct = () => Math.round(GAINS[gainIdx] * 100);
  function applyGain() {
    if (!audio) return; const g = GAINS[gainIdx];
    const boost = g > 1 && !!boostOut && boostOut.ctx.state === 'running';
    if (boostOut) boostOut.gain.gain.value = boost ? g : 0;
    audio.muted = boost; audio.volume = boost ? 1 : Math.min(1, g);
  }
  function routeAudio(stream) {
    if (boostOut) boostOut.ctx.close().catch(() => {}); boostOut = null;
    try {
      const ctx = new AudioContext(), gain = ctx.createGain(), lim = ctx.createDynamicsCompressor();
      lim.threshold.value = -3; lim.knee.value = 0; lim.ratio.value = 20; lim.attack.value = 0.003; lim.release.value = 0.15;
      gain.gain.value = 0; ctx.createMediaStreamSource(stream).connect(gain); gain.connect(lim); lim.connect(ctx.destination);
      boostOut = { ctx, gain }; ctx.onstatechange = applyGain; if (ctx.state !== 'running') ctx.resume().catch(() => {});
    } catch (e) { boostOut = null; }
    applyGain();
  }
  function setVolume(cmd) {
    const before = gainIdx;
    gainIdx = cmd === 'max' ? GAINS.length - 1 : Math.max(0, Math.min(GAINS.length - 1, gainIdx + (cmd === 'up' ? 1 : -1)));
    try { localStorage.setItem(VOL_KEY, String(GAINS[gainIdx])); } catch (e) {}
    if (GAINS[gainIdx] > 1 && boostOut && boostOut.ctx.state !== 'running') boostOut.ctx.resume().catch(() => {});
    applyGain();
    const same = gainIdx === before, noBoost = GAINS[gainIdx] > 1 && audio && !boostOut;
    note('🔊 Громкость голоса ' + volPct() + '%' + (same ? (cmd === 'down' ? ' — это минимум' : ' — это максимум') : '') +
      (noBoost ? ' (выше 100% этот браузер не усиливает)' : ''));
    volMsg = (same ? (cmd === 'down' ? 'Это уже минимум' : 'Это уже максимум') : (cmd === 'down' ? 'Сделал тише' : 'Сделал громче')) +
      ', громкость ' + volPct() + ' процентов.' + (noBoost ? ' Громче ста процентов этот браузер не усиливает.' : '');
  }
  // Голосом — то же, что сказала строка в ленте (а не «сделал громче», когда уже максимум).
  const volumeSay = cmd => volMsg || ((cmd === 'down' ? 'Сделал тише' : 'Сделал громче') + ', громкость ' + volPct() + ' процентов.');
  // Голосовая модель иногда сама обещает «запомню / пришлю», не спрашивая Jarvis (13.12: слова не записались, в
  // Telegram ничего не пришло). Такие просьбы всегда доходят до Jarvis: если за 6 с он не позван, зовём сами.
  const ACTION = /(запомни|запиши|сохрани|добавь в (мои )?слова|пришли|скинь|отправь мне|напомни|remember|save this|send me)/i;
  let lastDelegationAt = 0;
  function ensureBrain(text) {
    const said = Date.now(), conv = convId, call = voiceCall;
    setTimeout(async () => {
      if (finished || call !== voiceCall || call.stopped || lastDelegationAt >= said || activeDelegation) return;
      const { context } = delegationPrompt();
      note('Передаю Jarvis: «' + text.slice(0, 80) + '»');
      try {
        await saveQuestion(conv);
        const job = await askVoice(call, { text, context, conv: conv || undefined });
        if (!job) return;
        await trackJob(job.id, conv, text);
      } catch (e) { note('⚠️ Jarvis недоступен: ' + e.message); }
    }, 6000);
  }
  function onEvent(raw) {
    let ev; try { ev = JSON.parse(raw); } catch (e) { return; }
    switch (ev.type) {
      case 'session.started': videoReady = !!(videoTx && videoTx.currentDirection === 'sendonly'); syncVideoButtons(); if (shareMode) sendVideoSync(shareMode, true); setState('listening', 'Говори, я слушаю.'); break;
      case 'session.input_transcript.delta':
      case 'session.output_transcript.delta': {
        const who = ev.type === 'session.input_transcript.delta' ? 'user' : 'assistant';
        transcript.push({ who, text: ev.delta || '', start: ev.start_ms || 0, end: ev.end_ms || 0 });
        if (transcript.length > 2000) transcript.splice(0, 500);
        if (who === 'user') {
          if (voiceBuf) flushVoice();
          userBuf += ev.delta || ''; if (!userBubble) { userBubble = bubble('you live', ''); }
          userBubble.textContent = userBuf; scrollDown();
          clearTimeout(settleTimer); settleTimer = setTimeout(flushUser, 1500);
        } else {
          if (userBuf) flushUser();
          if (finished) return;
          voiceBuf += ev.delta || ''; if (!voiceBubble) voiceBubble = bubble('voice live', '');
          voiceBubble.textContent = voiceBuf; scrollDown();
          clearTimeout(voiceTimer); voiceTimer = setTimeout(flushVoice, 2500);
        }
        break;
      }
      case 'session.delegation.created': if (ev.delegation && ev.delegation.id) onDelegation(ev.delegation.id); break;
      case 'error': if ((ev.error || {}).code !== 'context_injection_incomplete') note('⚠️ ' + ((ev.error || {}).message || 'ошибка голоса')); break;
      case 'session.closed': if (talk && ev.usage && Number(ev.usage.seconds) > 0) talk.started = Date.now() - Number(ev.usage.seconds) * 1000; finish(ev.reason || 'closed'); break;
    }
  }

  function armProbe(stream) {
    try {
      const ctx = new AudioContext(), an = ctx.createAnalyser(); an.fftSize = 512; ctx.createMediaStreamSource(stream).connect(an);
      const buf = new Uint8Array(an.frequencyBinCount); let quiet = 0;
      probe = setInterval(() => { an.getByteTimeDomainData(buf); let peak = 0; for (const s of buf) peak = Math.max(peak, Math.abs(s - 128));
        quiet = peak > 6 ? 0 : quiet + 1; const now = peak > 6 || quiet < 4;
        if (now !== speaking) { speaking = now; if (!activeDelegation && !finished) setState(now ? 'speaking' : 'listening'); } }, 100);
      probe.ctx = ctx;
    } catch (e) {}
  }

  async function start() {
    // Разговор идёт в открытом чате (HQ#839): старый чат продолжается, новый получает номер при первом слове.
    if (!convId) { convId = newConvId(); remember(convId); }
    voiceCall = { stopped: false, id: newConvId() };
    const call = voiceCall;
    const stale = () => finished || voiceCall !== call;
    transcript = [];
    videoMs = 0; videoStartedAt = 0; videoTx = null; videoReady = false;
    setState('connecting', 'Подключаюсь к Jarvis…');
    try {
      const st = await api('GET', '/api/jarvis-voice/status');
      if (stale()) return;
      if (st.state !== 'ready') throw new Error({ not_installed: 'голос ещё не установлен на Mac mini', backend_down: 'Jarvis на Mac mini не отвечает', voice_off: 'в Jarvis выключен живой голос' }[st.state] || st.state);
      pc = new RTCPeerConnection();
      audio = new Audio(); audio.autoplay = true; audio.playsInline = true;
      pc.ontrack = e => { if (stale()) return; const s = new MediaStream([e.track]); audio.srcObject = s; audio.play().catch(() => {}); armProbe(s); routeAudio(s); };
      pc.onconnectionstatechange = () => { if (!stale() && ['failed', 'disconnected'].includes(pc && pc.connectionState)) finish('connection_lost'); };
      const stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
      if (stale()) { stream.getTracks().forEach(t => t.stop()); return; }
      mic = stream;
      mic.getAudioTracks().forEach(t => pc.addTrack(t, mic));
      if (supportsVideoModel(st.model) && typeof pc.addTransceiver === 'function') {
        videoTx = pc.addTransceiver('video', { direction: 'sendonly' });
      }
      dc = pc.createDataChannel('oai-events');
      const channel = dc;
      dc.onmessage = e => { if (dc === channel && !finished) onEvent(String(e.data)); };
      dc.onclose = () => { if (dc === channel) finish('connection_lost'); };
      const offer = await pc.createOffer(); if (stale()) return; await pc.setLocalDescription(offer); if (stale()) return;
      await new Promise(res => { if (pc.iceGatheringState === 'complete') return res();
        const t = setTimeout(res, 8000); pc.addEventListener('icegatheringstatechange', () => { if (stale() || pc.iceGatheringState === 'complete') { clearTimeout(t); res(); } }); });
      if (stale()) return;
      const ans = await api('POST', '/api/jarvis-voice/live', { sdp: pc.localDescription.sdp });
      if (stale()) return;
      await pc.setRemoteDescription({ type: 'answer', sdp: ans.sdp });
      if (stale()) return;
      videoReady = !!(videoTx && videoTx.currentDirection === 'sendonly');
      talk = { id: String(ans.session_id || ('t' + Date.now().toString(36) + Math.random().toString(36).slice(2, 8))).slice(0, 80),
               started: Date.now() };
      clearInterval(beat); beat = setInterval(report, 30000); report();
      if (bc) bc.postMessage({ type: 'started', id: talk.id });
      setState('listening', 'Говори, я слушаю.');
    } catch (e) {
      if (stale()) return;
      const msg = e && e.name === 'NotAllowedError' ? 'нет доступа к микрофону — разреши его в браузере' : (e.message || String(e));
      note('⚠️ ' + msg); finished = true; cleanup(); setState('idle', 'Не получилось: ' + msg);
    }
  }
  let finished = true, talk = null, beat = null;
  const SOURCE = params.get('autostart') === '1' ? 'wake' : (EMBED ? 'dock' : 'page');
  function report() {
    if (!talk) return;
    if (TALK && talkSid === null) talkSid = talk.id;  // the talk Orange Audio opened the page for
    const body = JSON.stringify({ session_id: talk.id, seconds: Math.round((Date.now() - talk.started) / 1000),
      video_seconds: activeVideoSeconds(), source: SOURCE, talk: TALK && talk.id === talkSid ? TALK : undefined });
    fetch('/api/jarvis-voice/usage', { method: 'POST', credentials: 'same-origin', keepalive: true,
      headers: { 'Content-Type': 'application/json' }, body }).catch(() => {});
  }
  // Один разговор на браузер: новый (например, по «Hey Jarvis») закрывает старый в другой вкладке.
  const bc = 'BroadcastChannel' in window ? new BroadcastChannel('jarvis-voice') : null;
  if (bc) bc.onmessage = e => { if (e.data && e.data.type === 'started' && talk && e.data.id !== talk.id) stop(); };
  window.addEventListener('pagehide', () => { report(); flushUser(); flushVoice(); saveNow(true); });
  function cleanup() {
    report(); talk = null; clearInterval(beat); beat = null;
    releaseVideoStream(); videoTx = null; videoReady = false; sharingBusy = false; videoMs = 0;
    clearInterval(probe); if (probe && probe.ctx) probe.ctx.close().catch(() => {}); probe = null; speaking = false;
    if (boostOut) boostOut.ctx.close().catch(() => {}); boostOut = null;
    if (mic) mic.getTracks().forEach(t => t.stop()); if (dc) try { dc.close(); } catch (e) {} if (pc) try { pc.close(); } catch (e) {}
    if (audio) { audio.srcObject = null; audio.pause(); }
    pc = dc = mic = audio = null; activeDelegation = null; muted = false; muteBtn.setAttribute('aria-pressed', 'false'); muteBtn.setAttribute('aria-label', 'Выключить микрофон');
    syncVideoButtons();
  }
  function finish(reason) {
    if (finished) return; finished = true; flushUser(); flushVoice(); cleanup(); saveNow(true);
    const ok = reason === 'close_requested';
    setState('idle', ok ? 'Разговор сохранён. Он в «Истории».' : 'Связь прервалась. Нажми на точку, чтобы начать снова.');
    if (turns.length) note(ok ? 'Разговор закончен и сохранён' : 'Связь прервалась · сказанное сохранено');
    if (convId && turns.some(t => t.who === 'you') && !leaving && reason !== 'switch') showSummary(convId);
  }
  function stop(why) {
    if (finished) return;
    const call = voiceCall;
    call.stopped = true;
    send({ type: 'session.close' });
    finish('close_requested');
    cancelVoiceCall(call.id);
  }
  const toggle = () => { if (finished) { finished = false; view('talk'); start(); } else stop(); };
  dot.addEventListener('click', toggle);
  mainBtn.addEventListener('click', toggle);
  camBtn.addEventListener('click', () => toggleVideo('camera'));
  screenBtn.addEventListener('click', () => toggleVideo('screen'));
  vstopBtn.addEventListener('click', () => stopVideo(false));
  muteBtn.addEventListener('click', () => { muted = !muted; if (mic) mic.getAudioTracks().forEach(t => t.enabled = !muted);
    send({ type: muted ? 'session.input_audio.mute' : 'session.input_audio.unmute', event_id: nextId('mute') });
    muteBtn.setAttribute('aria-pressed', String(muted)); muteBtn.setAttribute('aria-label', muted ? 'Включить микрофон' : 'Выключить микрофон');
    statusEl.textContent = muted ? 'Микрофон выключен: Jarvis тебя не слышит.' : 'Говори, я слушаю.'; });
  // ---------- чаты (HQ#839) ----------
  const CHAT_KEY = 'jarvis-voice.chat.v1';
  const remember = id => { try { if (id) sessionStorage.setItem(CHAT_KEY, id); else sessionStorage.removeItem(CHAT_KEY); } catch (e) {} };
  // Уйти из текущего чата: живой разговор закрывается, сказанное сохраняется.
  function leaveChat(endIt) {
    if (!finished) { send({ type: 'session.close' }); finish('switch'); }
    else { flushUser(); flushVoice(); if (convId && turns.length) saveNow(endIt); }
    voiceCall = { stopped: false, id: newConvId() };
    transcript = []; activeDelegation = null; failNoted = false;
    visibleTurns.clear(); log.textContent = ''; document.body.classList.remove('has-log');
  }
  function fresh() {
    opening = null;
    leaveChat(true); turns = []; convId = null; remember(null);
    view('talk'); setState('idle', 'Новый чат: Jarvis начнёт с чистого листа.'); markCurrent();
  }
  async function openChat(id) {
    if (id === convId) { opening = null; view('talk'); return true; }
    // A GET may have captured the chat just before a background write.
    const pending = opening = { id, arrivals: [] };
    let c;
    try { c = await api('GET', '/api/jarvis-voice/history?id=' + encodeURIComponent(id)); }
    catch (e) {
      if (opening === pending) { opening = null; note('⚠️ Чат не открылся: ' + e.message); }
      return false;
    }
    if (opening !== pending) return false;
    opening = null;
    leaveChat(false);
    convId = c.id; turns = (c.turns || []).map(t => ({ who: t.who, text: t.text, at: t.at })); savedThrough.set(turns, turns.length);
    turns.forEach((t, i) => showTurn(t, i));
    if (pending.arrivals.length) keepAnswer(id, '', pending.arrivals);
    remember(convId); view('talk'); markCurrent();
    setState('idle', 'Продолжаем этот чат: нажми на точку или напиши — Jarvis помнит, о чём говорили.');
    return true;
  }
  // «Hey Jarvis»: продолжить последний чат, если в нём говорили меньше 30 минут назад, иначе новый чат.
  async function recentChat() {
    try {
      const h = await Promise.race([refreshChats(), new Promise((_, no) => setTimeout(() => no(new Error('slow')), 4000))]);
      const top = h && h.items && h.items[0];
      return top && (h.now - (top.updated || 0)) < (h.recent_s || 1800) ? top.id : null;
    } catch (e) { return null; }
  }
  let waking = false;
  async function wakeStart() {
    if (!finished || waking) return; waking = true;
    try {
      const last = Math.max(0, ...Array.from(visibleTurns.values(), t => t.at));
      if (convId && Date.now() - last > 1800000) fresh();
      if (!convId) { const id = await recentChat(); if (id) await openChat(id); }
      if (!finished) return;
      finished = false; view('talk'); start();
    } finally { waking = false; }
  }
  freshBtn.addEventListener('click', fresh);
  $('side-new').addEventListener('click', fresh);

  // Текстом в тот же чат: удобно за столом и для проверки без микрофона.
  const tracking = new Map();
  function jobError(st) {
    if (st.error === 'turn_cancelled') return 'Задача остановлена.';
    if (st.error === 'turn_timeout') return 'Задача остановлена через 30 минут.';
    if (st.error === 'unknown_job') return 'Не удалось найти задачу на Mac mini. Проверь историю чата.';
    return 'Не получил ответ. Проверь историю чата.';
  }
  function trackJob(id, conv, label, onTick) {
    if (!tracking.has(id)) {
      const entry = { onTick };
      entry.promise = monitorJob(id, conv, label, entry).finally(() => tracking.delete(id));
      tracking.set(id, entry);
    } else if (onTick) tracking.get(id).onTick = onTick;
    return tracking.get(id).promise;
  }
  async function monitorJob(id, conv, label, entry) {
    const row = document.createElement('div'), open = document.createElement('button'), cancel = document.createElement('button');
    open.textContent = 'В работе · ' + label; open.title = label;
    open.onclick = () => openChat(conv);
    cancel.textContent = 'Остановить';
    cancel.onclick = async () => {
      cancel.disabled = true; cancel.textContent = 'Останавливаю…';
      try {
        const res = await api('POST', '/api/jarvis-voice/ask', { cancel_job: id });
        if (!res.requested) cancel.textContent = 'Завершается…';
      } catch (e) { cancel.disabled = false; cancel.textContent = 'Повторить остановку'; }
    };
    row.append(open, cancel); $('pending').appendChild(row);
    let st, errors = 0, background = false;
    try {
      while (true) {
        await new Promise(r => setTimeout(r, background ? 3000 : 900));
        try { st = await api('GET', '/api/jarvis-voice/ask?id=' + encodeURIComponent(id)); errors = 0; }
        catch (e) {
          if (++errors < 8 && !['unknown_job', 'owner_token_required'].includes(e.message)) continue;
          st = { state: 'error', error: e.message }; break;
        }
        if (st.state === 'unsaved') {
          if (!row.dataset.unsaved) {
            row.dataset.unsaved = '1';
            background = true;
            open.textContent = (st.error === 'history_full' ? 'Чат заполнен' : 'Повторяю сохранение') + ' · ' + label;
            cancel.disabled = false; cancel.textContent = 'Показать ответ';
            cancel.onclick = () => window.alert('Ответ пока не сохранён.\n\n' + st.text);
          }
          if (entry.onTick) entry.onTick(st);
          continue;
        }
        if (st.state !== 'running') break;
        if (!background && st.seconds >= 20) {
          background = true; open.textContent = 'В фоне · ' + label;
        }
        if (entry.onTick) entry.onTick(st);
      }
      if (st.state === 'done') {
        // A restored job, a delayed POST acknowledgement and a new turn
        // may reach the browser in any order. Never infer order from arrival.
        if (st.saved_turns?.length) {
          cancel.disabled = true; cancel.textContent = 'Готово';
          // Read the committed order, including jobs started in another tab.
          // Reuse the existing bubbles, including local speech.
          let history;
          try { history = await api('GET', '/api/jarvis-voice/history?id=' + encodeURIComponent(conv)); }
          catch (e) { /* the individual results remain available */ }
          const committed = history?.turns?.map((t, position) => ({ ...t, position })) || [];
          if (st.saved_turns.every(t => committed.some(r => r.who === t.who && r.at === t.at && r.text === t.text))) {
            keepAnswer(conv, st.text, committed);
            return st;
          }
        }
        keepAnswer(conv, st.text || 'Готово.', st.saved_turns);
      }
      else if (conv === convId) note(jobError(st));
      return st;
    } finally { row.remove(); }
  }
  async function pendingJobs() {
    try {
      const active = await api('GET', '/api/jarvis-voice/ask?active=1');
      return active.items || [];
    } catch (e) { return []; }
  }
  let typing = false;
  $('compose').addEventListener('submit', async e => {
    e.preventDefault(); const input = $('say'), text = input.value.replace(/\s+/g, ' ').trim();
    if (!text || typing) return; input.value = ''; typing = true;
    if (!convId) { convId = newConvId(); remember(convId); }
    const conv = convId;
    addTurn('you', text);
    try {
      await saveQuestion(conv);
      const job = await api('POST', '/api/jarvis-voice/ask', { text, context: '', conv, background: true });
      trackJob(job.id, conv, text).then(st => { if (st && st.state === 'done' && conv === convId && !st.saved_turns?.length) saveNow(false); });
    } catch (err) { if (conv === convId) note('⚠️ Jarvis недоступен: ' + err.message); }
    finally { typing = false; }
  });

  // ---------- меню, виды ----------
  const view = v => { document.body.dataset.view = v; closeMenu(); $('title').textContent = { talk: 'Jarvis', history: 'Чаты', costs: 'Расходы', sum: 'Резюме' }[v] || 'Jarvis';
    sub.hidden = v !== 'talk'; if (v === 'history') refreshChats(); if (v === 'costs') loadCosts(); };
  const openMenu = () => { menu.hidden = false; moreBtn.setAttribute('aria-expanded', 'true'); menu.querySelector('button').focus(); };
  const closeMenu = () => { if (!menu.hidden) { menu.hidden = true; moreBtn.setAttribute('aria-expanded', 'false'); } };
  moreBtn.addEventListener('click', e => { e.stopPropagation(); menu.hidden ? openMenu() : closeMenu(); });
  document.addEventListener('click', e => { if (!menu.contains(e.target) && e.target !== moreBtn) closeMenu(); });
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape') { if (!menu.hidden) { closeMenu(); moreBtn.focus(); } else if (document.body.dataset.view !== 'talk') view('talk'); else toParent({ type: 'jarvis-dock-minimize' }); }
  });
  $('back').addEventListener('click', () => view('talk'));

  // ---------- резюме после разговора (HQ#811) ----------
  let sumFor = null;
  function sumCard(box, s, meta) {
    const card = document.createElement('div'); card.className = 'sum';
    const when = document.createElement('div'); when.className = 'when'; when.textContent = meta; card.appendChild(when);
    const h = document.createElement('h3'); h.textContent = s.topic || 'Разговор с Jarvis'; card.appendChild(h);
    for (const [title, key, empty] of [['🗣 О чём говорили', 'talked', ''], ['✅ Что сделано', 'done', 'Ничего не менял — только разговор.'],
                                        ['⏳ Ждёт тебя', 'waiting', 'Ничего, всё закрыто.']]) {
      const items = s[key] || []; if (!items.length && !empty) continue;
      const h4 = document.createElement('h4'); h4.textContent = title; card.appendChild(h4);
      if (!items.length) { const p = document.createElement('p'); p.className = 'none'; p.textContent = empty; card.appendChild(p); continue; }
      const ul = document.createElement('ul'); for (const it of items) { const li = document.createElement('li'); li.textContent = it; ul.appendChild(li); }
      card.appendChild(ul);
    }
    box.appendChild(card);
  }
  async function showSummary(id) {
    sumFor = id; view('sum'); const box = $('sum-body');
    const render = (text, s, v) => {
      box.textContent = '';
      if (s) sumCard(box, s, fmtDay(v.started) + ' · ' + v.minutes + ' мин');
      else { const p = document.createElement('p'); p.className = 'empty'; p.textContent = text; box.appendChild(p); }
      if (s && v.telegram) { const n = document.createElement('p'); n.className = 'note'; n.textContent = '📨 Резюме и расшифровка отправлены тебе в Telegram.'; box.appendChild(n); }
      const act = document.createElement('div'); act.className = 'sum-actions';
      const add = (label, cls, fn) => { const b = document.createElement('button'); b.type = 'button'; b.className = 'pill ' + cls; b.textContent = label; b.addEventListener('click', fn); act.appendChild(b); };
      add('💬 Продолжить чат', 'primary', () => { openChat(id).then(() => view('talk')); });
      add('✨ Новый чат', '', () => fresh());
      if (EMBED) add('Закрыть', '', () => toParent({ type: 'jarvis-dock-off' }));
      box.appendChild(act);
    };
    render('📝 Собираю резюме разговора…');
    await Promise.race([saving || Promise.resolve(), new Promise(r => setTimeout(r, 3000))]);
    for (let i = 0; i < 90 && sumFor === id && document.body.dataset.view === 'sum'; i++) {
      let v = null; try { v = await api('GET', '/api/jarvis-voice/summary?id=' + encodeURIComponent(id)); } catch (e) {}
      const st = v && v.summary && v.summary.state;
      if (st === 'ready') { render('', v.summary, v); if (v.telegram || i > 40) return; }
      else if (st === 'skipped') { render('Короткий разговор — резюме не нужно. Сказанное сохранено в «Истории».'); return; }
      await new Promise(r => setTimeout(r, 2000));
    }
    if (sumFor === id && box.querySelector('.empty')) render('Резюме пока не готово — оно придёт в Telegram и появится в «Истории».');
  }
  $('hist').addEventListener('click', () => view(document.body.dataset.view === 'history' ? 'talk' : 'history'));
  $('m-hist').addEventListener('click', () => view('history'));
  $('m-costs').addEventListener('click', () => view('costs'));
  $('m-new').addEventListener('click', () => { view('talk'); fresh(); });
  $('m-help').addEventListener('click', () => { view('talk'); note('Начать: «Hey Jarvis» или точка. Во время разговора можно нажать кнопки камеры или экрана внизу, чтобы показать Jarvis происходящее. Закончить: «Джарвис, выключись», «заверши сессию», «спасибо за работу, выключайся» или «стоп» — микрофон и видео выключатся, а резюме появится здесь и придёт в Telegram. Вопрос «как тебя выключить?» разговор не заканчивает. Всё сказанное сохраняется в «Истории» и в CRM на Mac mini.'); });
  $('min').addEventListener('click', () => toParent({ type: 'jarvis-dock-minimize' }));
  // «Выключить» закрывает панель сразу: разговор сначала закрывается и сохраняется как законченный (с записью в CRM).
  // Во время разговора «Выключить» заканчивает его и показывает резюме (HQ#811); второе нажатие закрывает панель.
  $('off').addEventListener('click', () => { if (!finished) { stop(); if (document.body.dataset.view === 'sum') return; }
    Promise.race([saving || Promise.resolve(), new Promise(r => setTimeout(r, 3000))]).then(() => toParent({ type: 'jarvis-dock-off' })); });

  // «← Назад»: во встроенной панели сворачивает её (Командный центр уже под ней), на отдельной странице
  // сначала закрывает и сохраняет разговор (как «Выключить»), потом открывает главную Командного центра.
  let leaving = false;
  $('home').addEventListener('click', e => {
    if (EMBED) { e.preventDefault(); toParent({ type: 'jarvis-dock-minimize' }); return; }
    if (finished && !saving) return;
    e.preventDefault(); if (leaving) return; leaving = true;
    if (!finished) { stop(); }
    statusEl.textContent = 'Сохраняю разговор и возвращаюсь…';
    Promise.race([saving || Promise.resolve(), new Promise(r => setTimeout(r, 3000))]).then(() => { location.href = '/'; });
  });

  // «Hey Jarvis»: во встроенной панели слушает кнопка снаружи, на отдельной странице — сама страница.
  const wakeItem = $('m-wake'), wakeSub = $('m-wake-sub');
  function showWake(s) {
    wakeItem.setAttribute('aria-checked', String(!!s.on));
    wakeSub.textContent = !s.supported ? 'этот браузер не умеет — открой в Chrome или Safari'
      : s.blocked ? 'нет доступа к микрофону — разреши его сайту' : s.on ? 'слушаю «Джарвис» / «Hey Jarvis»' : 'включать голосом';
  }
  if (EMBED) toParent({ type: 'jarvis-wake-query' });
  else { localWake = makeJarvisWake(() => { wakeStart(); }, showWake); showWake(localWake.state()); }
  wakeItem.addEventListener('click', () => { const on = wakeItem.getAttribute('aria-checked') !== 'true';
    if (localWake) localWake.set(on); else toParent({ type: 'jarvis-wake-set', on }); });
  window.addEventListener('message', e => {
    if (e.origin !== location.origin || e.source !== window.parent) return;
    const d = e.data || {};
    if (d.type === 'jarvis-wake-state') showWake(d);
    if (d.type === 'jarvis-voice-start' && finished) wakeStart();
  });

  const fmtDay = ts => { const d = new Date(ts * 1000), now = new Date(); const y = new Date(now); y.setDate(now.getDate() - 1);
    const hm = d.toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit' });
    if (d.toDateString() === now.toDateString()) return 'сегодня, ' + hm;
    if (d.toDateString() === y.toDateString()) return 'вчера, ' + hm;
    return d.toLocaleDateString('ru-RU', { day: 'numeric', month: 'long' }) + ', ' + hm; };
  const plural = (n, a, b, c) => n % 10 === 1 && n % 100 !== 11 ? a : (n % 10 >= 2 && n % 10 <= 4 && (n % 100 < 10 || n % 100 >= 20) ? b : c);
  // Список чатов: слева на широком экране и в виде «Чаты» на узком. Данные — только с Mac mini владельцу.
  let chatIds = new Set();
  function chatRow(it) {
    const row = document.createElement('div'); row.className = 'chat-row'; row.dataset.id = it.id;
    const b = document.createElement('button'); b.type = 'button'; b.className = 'chat';
    b.innerHTML = '<span class="t"></span><span class="d"></span>';
    b.querySelector('.t').textContent = it.title; b.title = it.title;
    b.querySelector('.d').textContent = fmtDay(it.updated || it.started) + ' · ' + it.turns + ' ' + plural(it.turns, 'реплика', 'реплики', 'реплик');
    b.addEventListener('click', () => openChat(it.id));
    const del = document.createElement('button'); del.type = 'button'; del.className = 'del'; del.setAttribute('aria-label', 'Удалить чат «' + it.title + '»'); del.title = 'Удалить из списка';
    del.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M6 6l12 12M18 6L6 18"/></svg>';
    del.addEventListener('click', () => removeChat(it));
    row.append(b, del); return row;
  }
  function markCurrent() {
    document.querySelectorAll('.chat-row').forEach(r => { const on = r.dataset.id === convId; r.dataset.current = String(on); r.querySelector('.chat').setAttribute('aria-current', on ? 'true' : 'false'); });
  }
  function renderChats(box, h, full) {
    box.textContent = '';
    if (full) { const n = document.createElement('button'); n.type = 'button'; n.className = 'newchat'; n.textContent = '＋ Новый чат'; n.addEventListener('click', fresh); box.appendChild(n); }
    if (!h.items.length) { const p = document.createElement('p'); p.className = 'empty'; p.textContent = 'Пока пусто. Начни разговор или напиши Jarvis — чат появится здесь.'; box.appendChild(p); return; }
    let group = '';
    for (const it of h.items) {
      const g = fmtDay(it.updated || it.started).split(',')[0];
      if (g !== group) { group = g; const t = document.createElement('div'); t.className = 'h'; t.textContent = g; box.appendChild(t); }
      box.appendChild(chatRow(it));
    }
    if (full) { const p = document.createElement('p'); p.className = 'note'; p.textContent = 'Чаты хранятся на Mac mini и видны с любого Mac. Законченные разговоры копируются в CRM: ' + h.crm_dir + '.'; box.appendChild(p); }
  }
  let chatsLoading = null;
  function refreshChats() {
    if (chatsLoading) return chatsLoading;
    chatsLoading = api('GET', '/api/jarvis-voice/history').then(h => {
      chatIds = new Set(h.items.map(i => i.id));
      renderChats($('side-list'), h, false);
      if (document.body.dataset.view === 'history') renderChats($('hist-body'), h, true);
      markCurrent(); return h;
    }).catch(e => {
      const msg = e.message === 'owner_token_required' ? 'Только для Макса: войди через Command Center.' : 'Чаты недоступны: ' + e.message;
      for (const box of [$('side-list'), $('hist-body')]) { box.innerHTML = '<p class="empty"></p>'; box.firstChild.textContent = msg; }
      throw e;
    }).finally(() => { chatsLoading = null; });
    return chatsLoading;
  }
  async function removeChat(it) {
    if (!confirm('Удалить чат «' + it.title + '» из списка? Копия в CRM останется.')) return;
    if (it.id === convId) { if (!finished) { send({ type: 'session.close' }); finish('switch'); } clearTimeout(saveTimer); convId = null; turns = []; remember(null);
      visibleTurns.clear(); log.textContent = ''; document.body.classList.remove('has-log'); setState('idle', 'Чат удалён. Начни новый.');
      await Promise.race([saving || Promise.resolve(), new Promise(r => setTimeout(r, 3000))]); }
    try { await api('POST', '/api/jarvis-voice/history/delete', { id: it.id }); } catch (e) { note('⚠️ Не удалился: ' + e.message); }
    refreshChats().catch(() => {});
  }
  window.addEventListener('focus', () => refreshChats().catch(() => {}));

  const usd = v => '$' + (Number(v) || 0).toFixed(2);
  function costRow(name, b) { return '<tr><td>' + name + '</td><td>' + (b ? usd(b.usd) + (b.minutes !== undefined ? ' · ' + b.minutes + ' мин' : '') : '—') + '</td></tr>'; }
  async function loadCosts() {
    const box = $('costs-body');
    try {
      const c = await api('GET', '/api/jarvis-voice/costs'); const v = c.voice || {}; const br = c.brain;
      const max = Math.max(0.01, ...(v.days || []).map(d => d.usd));
      let h = '<div class="card"><table>' + costRow('🎙 Голос сегодня', v.today) + costRow('🎙 Голос, 7 дней', v.week) + costRow('🎙 Голос, месяц', v.month);
      if (br) { h += costRow('🧠 Jarvis сегодня', br.today) + costRow('🧠 Jarvis, месяц', br.month); }
      h += '</table><div class="bars">' + (v.days || []).map(d => '<div title="' + d.day + ': ' + usd(d.usd) + '" style="height:' + Math.round(d.usd / max * 100) + '%"></div>').join('') +
           '</div><div class="days">' + (v.days || []).map(d => '<span>' + d.day + '</span>').join('') + '</div></div>' +
           '<p class="note">Голос: ' + usd(v.price_per_min) + '/мин' + (v.video_price_per_min ? ', с видео: ' + usd(v.video_price_per_min) + '/мин' : '') + '. ' + (br ? '' : 'Расход «мозга» Jarvis сейчас недоступен. ') + (c.note || '') + '</p>';
      box.innerHTML = h;
    } catch (e) { box.innerHTML = '<p class="empty">Расходы недоступны.</p>'; }
  }

  // Открыть чат: перезагрузка вкладки возвращает тот же чат; «Hey Jarvis» (autostart) — последний недавний или новый.
  (async () => {
    // Take the job snapshot before reading the chat. A completion during
    // restore is then either in the history, tracked, or safely deduplicated.
    const pending = await pendingJobs();
    let kept = null; try { kept = sessionStorage.getItem(CHAT_KEY); } catch (e) {}
    let h = null; try { h = await refreshChats(); } catch (e) {}
    // Пока список грузился, Макс мог уже начать говорить или открыть чат — тогда ничего не переключаем.
    if (kept && h && finished && !convId && h.items.some(i => i.id === kept)) await openChat(kept);
    for (const j of pending) trackJob(j.id, j.conv, j.label);
    if (params.get('autostart') === '1') wakeStart();
  })();
  api('GET', '/api/jarvis-voice/status').then(st => { if (st.state !== 'ready' && finished) statusEl.textContent = 'Голос недоступен: ' + st.state; })
    .catch(e => { if (finished) statusEl.textContent = e.message === 'owner_token_required' ? 'Только для Макса: войди через Command Center.' : 'Нет связи с Command Center'; });
})();
</script>
</body>
</html>
"""

PAGE = _HTML.replace("<script>\n(() => {", "<script>\n" + WAKE_JS + "\n(() => {", 1).encode("utf-8")
