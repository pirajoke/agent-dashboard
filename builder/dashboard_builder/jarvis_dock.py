"""🎙 Кнопка Jarvis на каждой странице Command Center (Макс 2026-12-08: «нормальная интеграция в командный центр,
чтобы я мог переключаться, когда захотел»).

Плавающая кнопка внизу справа (и Alt+J; страница может поднять её через --jd-bottom/--jd-right, чтобы она
стояла над «Спросить» — Макс 2026-12-09 «наслоился на спросить») открывает панель с живым голосом — та же страница /voice во встроенном
окне. «Свернуть» прячет панель, а разговор продолжается; «Выключить» закрывает его. Состояние (слушает / думает /
говорит) видно на кнопке. Скрипт без данных: всё рабочее — в /api/jarvis-voice/* только владельцу.
"""

SCRIPT = r"""(() => {
  if (window.__jarvisDock || window.top !== window) return; window.__jarvisDock = true;
  const css = `
  #jd-btn{position:fixed;right:var(--jd-right,18px);bottom:var(--jd-bottom,18px);z-index:2147483000;display:flex;align-items:center;gap:8px;
    padding:10px 16px;border-radius:999px;border:1px solid #2b3445;background:#141925;color:#e8ecf3;cursor:pointer;
    font:600 14px/1 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;box-shadow:0 6px 24px rgba(0,0,0,.35)}
  #jd-btn:focus-visible{outline:3px solid #4f8cff;outline-offset:3px}
  #jd-dot{width:10px;height:10px;border-radius:50%;background:#5b6578}
  #jd-btn[data-state=listening] #jd-dot{background:#4f8cff}
  #jd-btn[data-state=speaking] #jd-dot{background:#38c172}
  #jd-btn[data-state=thinking] #jd-dot{background:#f0b429}
  #jd-btn[data-state=connecting] #jd-dot{background:#9aa5b8}
  #jd-panel{position:fixed;right:var(--jd-right,18px);bottom:calc(var(--jd-bottom,18px) + 54px);z-index:2147483000;width:400px;height:min(680px,calc(100vh - var(--jd-bottom,18px) - 82px));
    border-radius:18px;overflow:hidden;border:1px solid #2b3445;background:#0d0f14;box-shadow:0 12px 40px rgba(0,0,0,.5);
    display:flex;flex-direction:column}
  #jd-panel[hidden]{display:none}
  #jd-bar{white-space:nowrap;display:flex;align-items:center;justify-content:space-between;padding:8px 10px 8px 14px;color:#e8ecf3;
    font:600 13px -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;border-bottom:1px solid #1d2330}
  #jd-bar button{white-space:nowrap;background:transparent;border:0;color:#8b94a7;font-size:13px;cursor:pointer;padding:4px 8px;border-radius:8px}
  #jd-bar button:hover,#jd-bar button:focus-visible{color:#fff;background:#1d2330;outline:none}
  #jd-frame{flex:1;border:0;width:100%;background:#0d0f14}
  @media (max-width:600px){#jd-panel{right:0;left:0;bottom:0;width:auto;height:88vh;border-radius:18px 18px 0 0}
    #jd-btn{right:var(--jd-right,12px);bottom:var(--jd-bottom,12px)}}
  @media (prefers-reduced-motion:reduce){#jd-btn,#jd-panel{transition:none}}`;
  const st = document.createElement('style'); st.textContent = css; document.head.appendChild(st);
  const btn = document.createElement('button'); btn.id = 'jd-btn'; btn.type = 'button';
  btn.setAttribute('aria-expanded', 'false'); btn.setAttribute('aria-controls', 'jd-panel');
  btn.title = 'Jarvis голосом (Alt+J)'; btn.dataset.state = 'off';
  btn.innerHTML = '<span id="jd-dot" aria-hidden="true"></span><span id="jd-label">🎙 Jarvis</span>';
  const panel = document.createElement('section'); panel.id = 'jd-panel'; panel.hidden = true;
  panel.setAttribute('aria-label', 'Jarvis голосом');
  panel.innerHTML = '<div id="jd-bar"><span>🎙 Jarvis</span><span>' +
    '<button type="button" id="jd-min" title="Свернуть, разговор продолжится">▁ Свернуть</button>' +
    '<button type="button" id="jd-off" title="Закончить разговор">✕ Выключить</button></span></div>';
  document.body.append(panel, btn);
  const label = btn.querySelector('#jd-label');
  const LABELS = { off: '🎙 Jarvis', idle: '🎙 Jarvis', connecting: 'Подключаюсь…', listening: 'Слушает',
                   thinking: 'Думает…', speaking: 'Говорит' };
  let frame = null;
  function setState(s) { btn.dataset.state = s; label.textContent = LABELS[s] || LABELS.off; }
  function open(autostart) {
    if (!frame) {
      frame = document.createElement('iframe'); frame.id = 'jd-frame'; frame.title = 'Jarvis голосом';
      frame.allow = 'microphone; autoplay';
      frame.src = '/voice?embed=1' + (autostart ? '&autostart=1' : '');
      panel.appendChild(frame); setState('idle');
    }
    panel.hidden = false; btn.setAttribute('aria-expanded', 'true');
  }
  function minimize() { panel.hidden = true; btn.setAttribute('aria-expanded', 'false'); btn.focus(); }
  function off() { if (frame) { frame.remove(); frame = null; } setState('off'); minimize(); }
  btn.addEventListener('click', () => { if (panel.hidden) open(false); else minimize(); });
  panel.querySelector('#jd-min').addEventListener('click', minimize);
  panel.querySelector('#jd-off').addEventListener('click', off);
  document.addEventListener('keydown', e => {
    if (e.altKey && (e.code === 'KeyJ')) { e.preventDefault(); if (panel.hidden) open(false); else minimize(); }
    if (e.key === 'Escape' && !panel.hidden) minimize();
  });
  window.addEventListener('message', e => {
    if (e.origin !== location.origin || !frame || e.source !== frame.contentWindow) return;
    const d = e.data || {}; if (d.type === 'jarvis-voice-state' && typeof d.state === 'string') setState(d.state);
  });
  if (new URLSearchParams(location.search).get('jarvis') === 'talk') open(true);
})();
""".encode("utf-8")
