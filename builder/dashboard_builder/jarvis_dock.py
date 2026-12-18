"""🎙 Кнопка Jarvis на каждой странице Command Center (Макс 2026-12-08: «нормальная интеграция в командный центр,
чтобы я мог переключаться, когда захотел»).

Плавающая кнопка внизу справа (и Alt+J; страница может поднять её через --jd-bottom/--jd-right, чтобы она
стояла над «Спросить» — Макс 2026-12-09 «наслоился на спросить») открывает панель с живым голосом — та же страница
/voice во встроенном окне. Шапка панели (история, меню, «Свернуть», «Выключить») живёт в самой странице и
просит кнопку свернуть/закрыть панель через postMessage. «Свернуть» прячет панель, а разговор продолжается;
«Выключить» закрывает его.

«Hey Jarvis» (Макс 2026-12-13: «сделай чтобы он включился по hey jarvis»): если включено в меню панели, кнопка
слушает микрофон распознаванием речи браузера и на «Джарвис» / «Hey Jarvis» открывает панель и сразу начинает
разговор. Пока идёт разговор, она не слушает. Скрипт без данных: всё рабочее — в /api/jarvis-voice/* только владельцу.

🍊 Orange Audio (Макс 2026-12-17, HQ#807: «кнопка Orange Audio там же, где Jarvis, сразу над ней»): ссылка с
оранжевым маскотом над кнопкой Jarvis открывает /call — чат по звонкам и встречам, живая расшифровка, стоп-кадр,
→ задача. Отдельным окном, как значок Orange Audio. Пока панель Jarvis открыта, ссылка прячется, чтобы не лечь на
панель. На самой /call скрипт не подключён.
"""

# Оранжевый маскот: апельсин с листиком и улыбкой, без внешних файлов (CSP страниц — только 'self' и data:).
ORANGE_MASCOT_SVG = (
    '<svg id="oa-face" viewBox="0 0 32 32" width="22" height="22" aria-hidden="true" focusable="false">'
    '<path d="M16 7c1-3 4-4.5 7-4-1 3-3.5 4.5-7 4z" fill="#4c8a2f"/>'
    '<circle cx="16" cy="18" r="12" fill="#f28a2e"/>'
    '<circle cx="12" cy="14" r="3.2" fill="#ffc48a" opacity=".55"/>'
    '<circle cx="12" cy="18" r="1.6" fill="#2b2420"/><circle cx="20" cy="18" r="1.6" fill="#2b2420"/>'
    '<path d="M12.5 22.2q3.5 2.6 7 0" stroke="#2b2420" stroke-width="1.6" fill="none" stroke-linecap="round"/>'
    '</svg>'
)

# Общий слушатель «Hey Jarvis» для кнопки и отдельной страницы /voice: распознавание речи браузера
# (Chrome, Safari, Edge). Ничего не пишет и никуда не шлёт сам: только зовёт onWake().
WAKE_JS = r"""
const makeJarvisWake = (onWake, onChange) => {
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  const KEY = 'jarvis.wake.v1', WAKE = /(^|[^а-яёa-z])(джарвис|jarvis|жарвис|джервис|джарвиз|джарви)([^а-яёa-z]|$)/i;
  const w = { supported: !!SR, on: false, listening: false, blocked: false, paused: false };
  let rec = null, retry = 0, timer = null;
  const visible = () => document.visibilityState !== 'hidden';
  try { w.on = !!SR && localStorage.getItem(KEY) === 'on'; } catch (e) {}
  const tell = () => { try { onChange && onChange({ supported: w.supported, on: w.on, listening: w.listening, blocked: w.blocked }); } catch (e) {} };
  function begin() {
    clearTimeout(timer);
    // Слушает только видимая вкладка: скрытые не перебивают друг друга и не зовут Jarvis в фоне.
    if (!SR || !w.on || w.paused || rec || !visible()) { tell(); return; }
    rec = new SR(); rec.lang = 'ru-RU'; rec.continuous = true; rec.interimResults = true; rec.maxAlternatives = 3;
    rec.onstart = () => { w.listening = true; w.blocked = false; tell(); };
    rec.onresult = e => { retry = 0;
      for (let i = e.resultIndex; i < e.results.length; i++) for (let a = 0; a < e.results[i].length; a++) {
        if (WAKE.test(e.results[i][a].transcript || '')) { stopRec(); w.paused = true; tell(); onWake(); return; }
      }
    };
    rec.onerror = e => { if (e.error === 'not-allowed' || e.error === 'service-not-allowed') { w.blocked = true; w.on = false; save(); }
      else if (e.error === 'aborted' || e.error === 'audio-capture' || e.error === 'network') retry = Math.max(retry, 3); };
    rec.onend = () => { rec = null; w.listening = false; tell();
      if (w.on && !w.paused && visible()) { retry = Math.min(retry + 1, 8); timer = setTimeout(begin, retry < 3 ? 300 : 1500 * retry); } };
    try { rec.start(); } catch (e) { rec = null; timer = setTimeout(begin, 1500); }
  }
  function stopRec() { clearTimeout(timer); if (rec) { const r = rec; rec = null; r.onend = null; try { r.abort(); } catch (e) {} } w.listening = false; }
  function save() { try { localStorage.setItem(KEY, w.on ? 'on' : 'off'); } catch (e) {} tell(); }
  w.set = on => { w.on = !!on && !!SR; if (w.on) w.blocked = false; save(); if (w.on) begin(); else stopRec(); tell(); };
  w.pause = () => { w.paused = true; stopRec(); tell(); };
  w.resume = () => { w.paused = false; begin(); };
  w.state = () => ({ supported: w.supported, on: w.on, listening: w.listening, blocked: w.blocked });
  document.addEventListener('visibilitychange', () => { if (visible()) { retry = 0; begin(); } else stopRec(); tell(); });
  if (w.on) setTimeout(begin, 800);
  return w;
};
"""

SCRIPT = (r"""(() => {
  if (window.__jarvisDock || window.top !== window) return; window.__jarvisDock = true;
""" + WAKE_JS + r"""
  const css = `
  #jd-btn{--jd-bg:#fffaf2;--jd-ink:#2b2420;--jd-line:rgba(60,40,20,.14);--jd-mute:#a89b8c;
    position:fixed;right:var(--jd-right,18px);bottom:var(--jd-bottom,18px);z-index:2147483000;display:flex;align-items:center;gap:9px;
    padding:10px 16px 10px 12px;border-radius:999px;border:1px solid var(--jd-line);background:var(--jd-bg);color:var(--jd-ink);cursor:pointer;
    font:600 14px/1 -apple-system,BlinkMacSystemFont,"SF Pro Text","Segoe UI",Roboto,sans-serif;box-shadow:0 8px 28px rgba(40,25,10,.16)}
  :root[data-theme=dark] #jd-btn{--jd-bg:#1c1814;--jd-ink:#f3ebe1;--jd-line:rgba(255,240,220,.14);--jd-mute:#6f665c;box-shadow:0 8px 28px rgba(0,0,0,.45)}
  #jd-btn:focus-visible{outline:3px solid #e07a3a;outline-offset:3px}
  #jd-dot{width:12px;height:12px;border-radius:50%;background:radial-gradient(circle at 35% 30%,#ffd2a8,#e07a3a 70%);opacity:.55;transition:transform .3s ease,opacity .3s ease}
  #jd-btn[data-state=listening] #jd-dot{opacity:1;background:radial-gradient(circle at 35% 30%,#a9c6ff,#4f7fe0 70%)}
  #jd-btn[data-state=speaking] #jd-dot{opacity:1;transform:scale(1.25);background:radial-gradient(circle at 35% 30%,#b6f0c9,#2f9d62 70%)}
  #jd-btn[data-state=thinking] #jd-dot{opacity:1;background:radial-gradient(circle at 35% 30%,#ffe1a1,#d99a1a 70%);animation:jd-pulse 1.1s ease-in-out infinite}
  #jd-btn[data-state=connecting] #jd-dot{opacity:.8;animation:jd-pulse 1.1s ease-in-out infinite}
  #jd-btn[data-wake=on] #jd-dot{box-shadow:0 0 0 3px rgba(224,122,58,.22)}
  #jd-btn[data-wake=on][data-state=off] #jd-dot,#jd-btn[data-wake=on][data-state=idle] #jd-dot{opacity:1}
  #jd-ear{font-size:11px;font-weight:500;color:var(--jd-mute)}
  #jd-ear[hidden]{display:none}
  @keyframes jd-pulse{50%{transform:scale(.8);opacity:.6}}
  #jd-panel{position:fixed;right:var(--jd-right,18px);bottom:calc(var(--jd-bottom,18px) + 56px);z-index:2147483000;width:400px;height:min(700px,calc(100vh - var(--jd-bottom,18px) - 84px));
    border-radius:22px;overflow:hidden;border:1px solid rgba(60,40,20,.14);background:#fbf7f0;box-shadow:0 18px 60px rgba(40,25,10,.22);
    display:flex;flex-direction:column}
  :root[data-theme=dark] #jd-panel{border-color:rgba(255,240,220,.14);background:#15120f;box-shadow:0 18px 60px rgba(0,0,0,.55)}
  #jd-panel[hidden]{display:none}
  #jd-frame{flex:1;border:0;width:100%;background:transparent}
  #oa-btn{--jd-bg:#fffaf2;--jd-ink:#2b2420;--jd-line:rgba(60,40,20,.14);
    position:fixed;right:var(--jd-right,18px);bottom:calc(var(--jd-bottom,18px) + 52px);z-index:2147483000;display:flex;align-items:center;gap:7px;
    padding:6px 14px 6px 7px;border-radius:999px;border:1px solid var(--jd-line);background:var(--jd-bg);color:var(--jd-ink);text-decoration:none;
    font:600 14px/1 -apple-system,BlinkMacSystemFont,"SF Pro Text","Segoe UI",Roboto,sans-serif;box-shadow:0 8px 28px rgba(40,25,10,.16)}
  :root[data-theme=dark] #oa-btn{--jd-bg:#1c1814;--jd-ink:#f3ebe1;--jd-line:rgba(255,240,220,.14);box-shadow:0 8px 28px rgba(0,0,0,.45)}
  #oa-btn:hover #oa-face{transform:rotate(-8deg)}
  #oa-btn:focus-visible{outline:3px solid #e07a3a;outline-offset:3px}
  #oa-face{transition:transform .2s ease}
  #jd-btn[aria-expanded=true] ~ #oa-btn{display:none}
  @media (max-width:600px){#oa-btn{right:var(--jd-right,12px);bottom:calc(var(--jd-bottom,12px) + 50px)}}
  @media (max-width:600px){#jd-panel{right:0;left:0;bottom:0;width:auto;height:90vh;border-radius:22px 22px 0 0}
    #jd-btn{right:var(--jd-right,12px);bottom:var(--jd-bottom,12px)} #jd-btn[aria-expanded=true]{display:none}}
  @media (prefers-reduced-motion:reduce){#jd-dot,#oa-face{transition:none;animation:none!important}}`;
  const st = document.createElement('style'); st.textContent = css; document.head.appendChild(st);
  const btn = document.createElement('button'); btn.id = 'jd-btn'; btn.type = 'button';
  btn.setAttribute('aria-expanded', 'false'); btn.setAttribute('aria-controls', 'jd-panel');
  btn.title = 'Jarvis голосом (Alt+J)'; btn.dataset.state = 'off';
  btn.innerHTML = '<span id="jd-dot" aria-hidden="true"></span><span id="jd-label">Jarvis</span><span id="jd-ear" hidden>· ждёт «Hey Jarvis»</span>';
  const panel = document.createElement('section'); panel.id = 'jd-panel'; panel.hidden = true;
  panel.setAttribute('aria-label', 'Jarvis голосом');
  const orange = document.createElement('a'); orange.id = 'oa-btn'; orange.href = '/call';
  orange.target = '_blank'; orange.rel = 'noopener'; orange.title = 'Orange Audio: звонки и встречи, живая расшифровка, стоп-кадр, → задача';
  orange.innerHTML = '""" + ORANGE_MASCOT_SVG + r"""<span>Orange Audio</span>';
  document.body.append(panel, btn, orange);
  const label = btn.querySelector('#jd-label'), ear = btn.querySelector('#jd-ear');
  const LABELS = { off: 'Jarvis', idle: 'Jarvis', connecting: 'Подключаюсь…', listening: 'Слушает',
                   thinking: 'Думает…', speaking: 'Говорит' };
  let frame = null, talking = false, watchdog = null;
  const toFrame = msg => { if (frame && frame.contentWindow) try { frame.contentWindow.postMessage(msg, location.origin); } catch (e) {} };
  const wake = makeJarvisWake(() => { open(true); }, s => {
    btn.dataset.wake = s.on ? 'on' : 'off';
    ear.hidden = !(s.on && s.listening && !talking);
    toFrame(Object.assign({ type: 'jarvis-wake-state' }, s));
  });
  function setState(s) {
    clearTimeout(watchdog);
    btn.dataset.state = s; label.textContent = LABELS[s] || LABELS.off;
    talking = !['off', 'idle'].includes(s);
    if (talking) wake.pause(); else wake.resume();
    ear.hidden = !(wake.on && wake.listening && !talking);
  }
  function open(autostart) {
    if (!frame) {
      frame = document.createElement('iframe'); frame.id = 'jd-frame'; frame.title = 'Jarvis голосом';
      frame.allow = 'microphone; camera; display-capture; autoplay';
      frame.src = '/voice?embed=1' + (autostart ? '&autostart=1' : '');
      panel.appendChild(frame); setState(autostart ? 'connecting' : 'idle');
    } else if (autostart) {
      toFrame({ type: 'jarvis-voice-start' });
    }
    panel.hidden = false; btn.setAttribute('aria-expanded', 'true');
    // Окно не ответило (страница входа, сбой загрузки) — через 15 с кнопка снова «Jarvis» и «Hey Jarvis» слушает.
    if (autostart) { clearTimeout(watchdog); watchdog = setTimeout(() => { if (btn.dataset.state === 'connecting') setState('idle'); }, 15000); }
  }
  function minimize() { panel.hidden = true; btn.setAttribute('aria-expanded', 'false'); btn.focus(); }
  function off() { if (frame) { frame.remove(); frame = null; } setState('off'); minimize(); }
  btn.addEventListener('click', () => { if (panel.hidden) open(false); else minimize(); });
  document.addEventListener('keydown', e => {
    if (e.altKey && (e.code === 'KeyJ')) { e.preventDefault(); if (panel.hidden) open(false); else minimize(); }
    if (e.key === 'Escape' && !panel.hidden) minimize();
  });
  window.addEventListener('message', e => {
    if (e.origin !== location.origin || !frame || e.source !== frame.contentWindow) return;
    const d = e.data || {};
    if (d.type === 'jarvis-voice-state' && typeof d.state === 'string') setState(d.state);
    else if (d.type === 'jarvis-dock-minimize') minimize();
    else if (d.type === 'jarvis-dock-off') off();
    else if (d.type === 'jarvis-wake-set') wake.set(!!d.on);
    else if (d.type === 'jarvis-wake-query') toFrame(Object.assign({ type: 'jarvis-wake-state' }, wake.state()));
  });
  if (new URLSearchParams(location.search).get('jarvis') === 'talk') open(true);
})();
""").encode("utf-8")
