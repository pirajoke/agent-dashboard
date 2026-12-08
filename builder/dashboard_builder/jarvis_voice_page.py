"""Страница 🎙 /voice: живой голосовой разговор с Jarvis с телефона, Mac mini и MacBook (Макс 2026-12-08).

Своих данных страница не содержит: всё приходит из /api/jarvis-voice/* только владельцу.
Протокол как в Hermes Desktop (apps/desktop/src/lib/voice-live.ts): WebRTC + канал `oai-events`; на
`session.delegation.created` спрашиваем Jarvis и возвращаем ответ `session.commentary.append` — голос его пересказывает.
"""

CSP = ("default-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; "
       "media-src 'self' blob: mediastream:; img-src 'self' data:; frame-ancestors 'self'; base-uri 'none'")

PAGE = r"""<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="theme-color" content="#0d0f14">
<link rel="apple-touch-icon" href="/dashboard-assets/apple-touch-icon.png">
<title>Jarvis · голос</title>
<style>
  :root { color-scheme: dark; --bg:#0d0f14; --card:#161a22; --fg:#e8ecf3; --mute:#8b94a7; --acc:#4f8cff; --ok:#38c172; --warn:#f0b429; --err:#ef5f5f; }
  * { box-sizing: border-box; }
  html, body { margin:0; height:100%; background:var(--bg); color:var(--fg);
    font: 16px/1.45 -apple-system, BlinkMacSystemFont, "SF Pro Text", "Segoe UI", Roboto, sans-serif; }
  main { min-height:100%; display:flex; flex-direction:column; align-items:center; padding:max(24px, env(safe-area-inset-top)) 20px max(24px, env(safe-area-inset-bottom)); gap:20px; }
  header { width:100%; max-width:560px; display:flex; justify-content:space-between; align-items:center; }
  header h1 { font-size:18px; margin:0; font-weight:600; }
  header a { color:var(--mute); text-decoration:none; font-size:14px; }
  #orb { margin-top:6vh; width:180px; height:180px; border-radius:50%; border:0; cursor:pointer;
    background: radial-gradient(circle at 35% 30%, #6fa3ff, #2d5bd8 60%, #1b3170); color:#fff; font-size:17px; font-weight:600;
    box-shadow: 0 0 0 0 rgba(79,140,255,.5); transition: transform .2s ease, box-shadow .3s ease; }
  #orb:focus-visible { outline:3px solid #fff; outline-offset:4px; }
  #orb[data-state="listening"] { box-shadow: 0 0 0 14px rgba(79,140,255,.18); }
  #orb[data-state="speaking"] { transform: scale(1.06); box-shadow: 0 0 0 22px rgba(56,193,114,.22); background: radial-gradient(circle at 35% 30%, #7be0a5, #2a9d5c 60%, #155234); }
  #orb[data-state="thinking"] { box-shadow: 0 0 0 18px rgba(240,180,41,.2); background: radial-gradient(circle at 35% 30%, #ffd36e, #d39a12 60%, #6b4d05); }
  @media (prefers-reduced-motion: reduce) { #orb { transition:none; } #orb[data-state="speaking"] { transform:none; } }
  #status { font-size:15px; color:var(--mute); min-height:22px; text-align:center; }
  .row { display:flex; gap:10px; }
  .row button { background:var(--card); color:var(--fg); border:1px solid #262c38; border-radius:12px; padding:10px 16px; font-size:15px; cursor:pointer; }
  .row button:focus-visible { outline:2px solid var(--acc); }
  .row button[hidden] { display:none; }
  #log { width:100%; max-width:560px; display:flex; flex-direction:column; gap:8px; }
  .msg { background:var(--card); border-radius:14px; padding:10px 14px; white-space:pre-wrap; word-wrap:break-word; }
  .msg.you { align-self:flex-end; background:#1f2d4d; }
  .msg.j { align-self:flex-start; }
  .msg.sys { align-self:center; background:transparent; color:var(--mute); font-size:13px; padding:2px; }
  .hint { color:var(--mute); font-size:13px; text-align:center; max-width:420px; }
  body.embed header { display:none; } body.embed #orb { margin-top:2vh; width:150px; height:150px; }
  body.embed main { padding-top:16px; }
  #costs { width:100%; max-width:560px; background:var(--card); border-radius:14px; padding:4px 14px; }
  #costs summary { cursor:pointer; padding:8px 0; color:var(--fg); font-weight:600; }
  #costs summary:focus-visible { outline:2px solid var(--acc); }
  #costs table { width:100%; border-collapse:collapse; font-size:14px; margin-bottom:8px; }
  #costs td { padding:4px 0; } #costs td:last-child { text-align:right; font-variant-numeric:tabular-nums; }
  #costs .sub { color:var(--mute); font-size:12px; margin:4px 0 10px; }
  #costs .bars { display:flex; gap:4px; align-items:flex-end; height:44px; margin:6px 0 2px; }
  #costs .bars div { flex:1; background:#2d5bd8; border-radius:3px 3px 0 0; min-height:2px; }
  #costs .days { display:flex; gap:4px; font-size:10px; color:var(--mute); } #costs .days span { flex:1; text-align:center; }
</style>
</head>
<body>
<main>
  <header><h1>🎙 Jarvis</h1><a href="/">Command Center</a></header>
  <button id="orb" type="button" data-state="idle" aria-live="polite">Говорить</button>
  <div id="status" role="status">Нажми и говори. Скажи «стоп», чтобы закончить.</div>
  <div class="row">
    <button id="mute" type="button" hidden>🔇 Микрофон</button>
    <button id="end" type="button" hidden>⏹ Закончить</button>
    <button id="fresh" type="button">🧹 Новый разговор</button>
  </div>
  <div id="log" aria-live="polite"></div>
  <details id="costs"><summary>💸 Расходы: <span id="costs-head">…</span></summary><div id="costs-body"></div></details>
  <p class="hint">Отвечает Jarvis на Mac mini со всем контекстом: задачи, план, календарь, поиск по HQ и Drive, статус агентов, «поставь агенту задачу». Деньги, ключи, удаление и письма от твоего имени — только в Telegram.</p>
</main>
<script>
(() => {
  const orb = document.getElementById('orb'), statusEl = document.getElementById('status'), log = document.getElementById('log');
  const muteBtn = document.getElementById('mute'), endBtn = document.getElementById('end'), freshBtn = document.getElementById('fresh');
  const APPEND_LIMIT = 1400, STOP = /^\s*(стоп|хватит|отбой|stop|закончи(м)?( разговор)?)[.!\s]*$/i;
  let pc = null, dc = null, mic = null, audio = null, transcript = [], activeDelegation = null, muted = false, counter = 0;
  let userBuf = '', userBubble = null, jBubble = null, settleTimer = null, speaking = false, probe = null;

  const api = async (method, path, body) => {
    const r = await fetch(path, { method, credentials: 'same-origin',
      headers: body ? { 'Content-Type': 'application/json' } : {}, body: body ? JSON.stringify(body) : undefined });
    let data = {}; try { data = await r.json(); } catch (e) {}
    if (!r.ok) throw new Error(data.error || data.state || ('HTTP ' + r.status));
    return data;
  };
  const say = (cls, text) => { const d = document.createElement('div'); d.className = 'msg ' + cls; d.textContent = text; log.prepend(d); return d; };
  const params = new URLSearchParams(location.search), EMBED = params.get('embed') === '1';
  if (EMBED) document.body.classList.add('embed');
  const setState = (s, text) => { orb.dataset.state = s; if (text !== undefined) statusEl.textContent = text;
    if (window.parent !== window) try { window.parent.postMessage({ type: 'jarvis-voice-state', state: s }, location.origin); } catch (e) {}
    orb.textContent = { idle: 'Говорить', connecting: '…', listening: 'Слушаю', speaking: 'Говорю', thinking: 'Думаю' }[s] || 'Говорить'; };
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
    const recent = transcript.filter(f => f.end >= last.end - 300000).slice(-80);
    const turns = [];
    for (const f of recent) { const t = turns.at(-1); if (t && t.who === f.who) t.text += f.text; else turns.push({ who: f.who, text: f.text }); }
    const lastUser = [...turns].reverse().find(t => t.who === 'user');
    const context = turns.map(t => (t.who === 'user' ? 'User' : 'Voice assistant') + ': ' + t.text.replace(/\s+/g, ' ').trim()).filter(l => !l.endsWith(': ')).join('\n');
    const prompt = (lastUser ? lastUser.text : '').replace(/\s+/g, ' ').trim();
    return { prompt: prompt || context.slice(-400), context };
  }

  async function onDelegation(id) {
    const { prompt, context } = delegationPrompt();
    if (STOP.test(prompt)) { stop(); return; }
    activeDelegation = id; setState('thinking', 'Jarvis думает…');
    think(id, 'Jarvis уже смотрит, это займёт несколько секунд.');
    let job;
    try { job = await api('POST', '/api/jarvis-voice/ask', { text: prompt, context }); }
    catch (e) { speak(id, 'Не могу достучаться до Jarvis на Mac mini: ' + e.message); activeDelegation = null; setState('listening', 'Ошибка: ' + e.message); return; }
    const started = Date.now(); let lastThink = Date.now(), lastTool = null, pollErrors = 0;
    while (activeDelegation === id) {
      await new Promise(r => setTimeout(r, 900));
      let st;
      try { st = await api('GET', '/api/jarvis-voice/ask?id=' + encodeURIComponent(job.id)); pollErrors = 0; }
      catch (e) {
        pollErrors += 1;
        const lost = e.message === 'owner_token_required' || e.message === 'unknown_job' || pollErrors >= 8;
        if (lost || Date.now() - started > 230000) {
          const why = e.message === 'owner_token_required' ? 'вход в Command Center истёк, обнови страницу' : 'связь с Jarvis потеряна';
          speak(id, 'Не получил ответ: ' + why + '.'); activeDelegation = null; setState('listening', 'Ошибка: ' + why); return;
        }
        continue;
      }
      if (activeDelegation !== id) return;
      if (st.state === 'done') {
        const text = st.text || 'Готово.';
        speak(id, text); jBubble = say('j', text); activeDelegation = null; setState(speaking ? 'speaking' : 'listening', 'Слушаю'); return;
      }
      if (st.state === 'error') { speak(id, 'Jarvis не ответил: ' + (st.error || 'ошибка')); activeDelegation = null; setState('listening', 'Ошибка: ' + (st.error || '')); return; }
      if (st.tool && st.tool !== lastTool) { lastTool = st.tool; think(id, 'Jarvis работает: ' + st.tool); lastThink = Date.now(); }
      else if (Date.now() - lastThink > 12000) { think(id, 'Всё ещё смотрю, ещё немного.'); lastThink = Date.now(); }
      if (Date.now() - started > 230000) { speak(id, 'Jarvis слишком долго думает, спроси ещё раз.'); activeDelegation = null; setState('listening'); return; }
    }
  }

  function onEvent(raw) {
    let ev; try { ev = JSON.parse(raw); } catch (e) { return; }
    switch (ev.type) {
      case 'session.started': setState('listening', 'Слушаю. Говори.'); break;
      case 'session.input_transcript.delta':
      case 'session.output_transcript.delta': {
        const who = ev.type === 'session.input_transcript.delta' ? 'user' : 'assistant';
        transcript.push({ who, text: ev.delta || '', start: ev.start_ms || 0, end: ev.end_ms || 0 });
        if (transcript.length > 2000) transcript.splice(0, 500);
        if (who === 'user') {
          userBuf += ev.delta || ''; if (!userBubble) userBubble = say('you', ''); userBubble.textContent = userBuf;
          clearTimeout(settleTimer);
          settleTimer = setTimeout(() => { const u = userBuf; userBuf = ''; userBubble = null; if (STOP.test(u)) stop(); }, 1500);
        }
        break;
      }
      case 'session.delegation.created': if (ev.delegation && ev.delegation.id) onDelegation(ev.delegation.id); break;
      case 'error': if ((ev.error || {}).code !== 'context_injection_incomplete') say('sys', '⚠️ ' + ((ev.error || {}).message || 'ошибка голоса')); break;
      case 'session.closed': if (talk && ev.usage && Number(ev.usage.seconds) > 0) talk.started = Date.now() - Number(ev.usage.seconds) * 1000; finish(ev.reason || 'closed'); break;
    }
  }

  function armProbe(stream) {
    try {
      const ctx = new AudioContext(), an = ctx.createAnalyser(); an.fftSize = 512; ctx.createMediaStreamSource(stream).connect(an);
      const buf = new Uint8Array(an.frequencyBinCount); let quiet = 0;
      probe = setInterval(() => { an.getByteTimeDomainData(buf); let peak = 0; for (const s of buf) peak = Math.max(peak, Math.abs(s - 128));
        quiet = peak > 6 ? 0 : quiet + 1; const now = peak > 6 || quiet < 4;
        if (now !== speaking) { speaking = now; if (!activeDelegation) setState(now ? 'speaking' : 'listening'); } }, 100);
      probe.ctx = ctx;
    } catch (e) {}
  }

  async function start() {
    setState('connecting', 'Подключаюсь…');
    try {
      const st = await api('GET', '/api/jarvis-voice/status');
      if (st.state !== 'ready') throw new Error({ not_installed: 'голос ещё не установлен на Mac mini', backend_down: 'бэкенд Jarvis не отвечает', voice_off: 'в Jarvis выключен режим живого голоса' }[st.state] || st.state);
      pc = new RTCPeerConnection();
      audio = new Audio(); audio.autoplay = true; audio.playsInline = true;
      pc.ontrack = e => { const s = new MediaStream([e.track]); audio.srcObject = s; audio.play().catch(() => {}); armProbe(s); };
      pc.onconnectionstatechange = () => { if (['failed', 'disconnected'].includes(pc && pc.connectionState)) finish('connection_lost'); };
      mic = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
      mic.getAudioTracks().forEach(t => pc.addTrack(t, mic));
      dc = pc.createDataChannel('oai-events');
      dc.onmessage = e => onEvent(String(e.data));
      dc.onclose = () => finish('connection_lost');
      const offer = await pc.createOffer(); await pc.setLocalDescription(offer);
      await new Promise(res => { if (pc.iceGatheringState === 'complete') return res();
        const t = setTimeout(res, 8000); pc.addEventListener('icegatheringstatechange', () => { if (pc.iceGatheringState === 'complete') { clearTimeout(t); res(); } }); });
      const ans = await api('POST', '/api/jarvis-voice/live', { sdp: pc.localDescription.sdp });
      await pc.setRemoteDescription({ type: 'answer', sdp: ans.sdp });
      talk = { id: String(ans.session_id || ('t' + Date.now().toString(36) + Math.random().toString(36).slice(2, 8))).slice(0, 80),
               started: Date.now() };
      clearInterval(beat); beat = setInterval(report, 30000); report();
      if (bc) bc.postMessage({ type: 'started', id: talk.id });
      muteBtn.hidden = false; endBtn.hidden = false; setState('listening', 'Слушаю. Говори.');
    } catch (e) {
      const msg = e && e.name === 'NotAllowedError' ? 'нет доступа к микрофону — разреши его в браузере' : (e.message || String(e));
      say('sys', '⚠️ ' + msg); finished = true; cleanup(); setState('idle', 'Не получилось: ' + msg);
    }
  }
  let finished = true, talk = null, beat = null;
  const SOURCE = params.get('autostart') === '1' ? 'wake' : (EMBED ? 'dock' : 'page');
  function report() {
    if (!talk) return;
    const body = JSON.stringify({ session_id: talk.id, seconds: Math.round((Date.now() - talk.started) / 1000), source: SOURCE });
    fetch('/api/jarvis-voice/usage', { method: 'POST', credentials: 'same-origin', keepalive: true,
      headers: { 'Content-Type': 'application/json' }, body }).catch(() => {});
  }
  // Один разговор на браузер: новый (например, по «Hey Jarvis») закрывает старый в другой вкладке.
  const bc = 'BroadcastChannel' in window ? new BroadcastChannel('jarvis-voice') : null;
  if (bc) bc.onmessage = e => { if (e.data && e.data.type === 'started' && talk && e.data.id !== talk.id) stop(); };
  window.addEventListener('pagehide', () => report());
  function cleanup() {
    report(); talk = null; clearInterval(beat); beat = null; loadCosts();
    clearInterval(probe); if (probe && probe.ctx) probe.ctx.close().catch(() => {}); probe = null;
    if (mic) mic.getTracks().forEach(t => t.stop()); if (dc) try { dc.close(); } catch (e) {} if (pc) try { pc.close(); } catch (e) {}
    if (audio) { audio.srcObject = null; audio.pause(); }
    pc = dc = mic = audio = null; activeDelegation = null; muted = false; muteBtn.textContent = '🔇 Микрофон'; muteBtn.hidden = true; endBtn.hidden = true;
  }
  function finish(reason) { if (finished) return; finished = true; cleanup();
    setState('idle', reason === 'close_requested' ? 'Разговор закончен.' : 'Связь прервалась. Нажми, чтобы начать снова.'); }
  function stop() { if (!send({ type: 'session.close' })) { finish('close_requested'); return; } setTimeout(() => finish('close_requested'), 4000); }

  orb.addEventListener('click', () => { if (finished) { finished = false; start(); } else stop(); });
  endBtn.addEventListener('click', stop);
  muteBtn.addEventListener('click', () => { muted = !muted; if (mic) mic.getAudioTracks().forEach(t => t.enabled = !muted);
    send({ type: muted ? 'session.input_audio.mute' : 'session.input_audio.unmute', event_id: nextId('mute') });
    muteBtn.textContent = muted ? '🎤 Включить' : '🔇 Микрофон'; });
  freshBtn.addEventListener('click', async () => { transcript = []; activeDelegation = null; try { await api('POST', '/api/jarvis-voice/reset', { fresh: true }); say('sys', 'Новый разговор: Jarvis начнёт с чистого листа.'); } catch (e) { say('sys', '⚠️ ' + e.message); } });
  const usd = v => '$' + (Number(v) || 0).toFixed(2);
  function costRow(name, b) { return '<tr><td>' + name + '</td><td>' + (b ? usd(b.usd) + (b.minutes !== undefined ? ' · ' + b.minutes + ' мин' : '') : '—') + '</td></tr>'; }
  async function loadCosts() {
    try {
      const c = await api('GET', '/api/jarvis-voice/costs'); const v = c.voice || {}; const br = c.brain;
      document.getElementById('costs-head').textContent = br
        ? 'сегодня ' + usd((v.today || {}).usd + ((br.today || {}).usd || 0)) + ' · месяц ' + usd(c.month_total_usd)
        : 'голос сегодня ' + usd((v.today || {}).usd) + ' · мозг Jarvis неизвестен';
      const max = Math.max(0.01, ...(v.days || []).map(d => d.usd));
      let h = '<table>' + costRow('🎙 Голос сегодня', v.today) + costRow('🎙 Голос 7 дней', v.week) + costRow('🎙 Голос месяц', v.month);
      if (br) { h += costRow('🧠 Jarvis сегодня', br.today) + costRow('🧠 Jarvis месяц', br.month); if (br.tokens_today !== undefined) h += '<tr><td>🧠 Токенов сегодня</td><td>' + Number(br.tokens_today).toLocaleString('ru-RU') + '</td></tr>'; }
      h += '</table><div class="bars">' + (v.days || []).map(d => '<div title="' + d.day + ': ' + usd(d.usd) + '" style="height:' + Math.round(d.usd / max * 100) + '%"></div>').join('') +
           '</div><div class="days">' + (v.days || []).map(d => '<span>' + d.day + '</span>').join('') + '</div>' +
           '<p class="sub">Голос: ' + usd(v.price_per_min) + ' за минуту разговора. ' + (br ? '' : 'Расход «мозга» Jarvis пока недоступен. ') + (c.note || '') + '</p>';
      document.getElementById('costs-body').innerHTML = h;
    } catch (e) { document.getElementById('costs-head').textContent = 'недоступно'; }
  }
  loadCosts();
  if (params.get('autostart') === '1') { finished = false; start(); }
  api('GET', '/api/jarvis-voice/status').then(st => { if (st.state !== 'ready') statusEl.textContent = 'Голос недоступен: ' + st.state; })
    .catch(e => { statusEl.textContent = e.message === 'owner_token_required' ? 'Только для Макса: войди через Command Center.' : 'Нет связи с Command Center'; });
})();
</script>
</body>
</html>
""".encode("utf-8")
