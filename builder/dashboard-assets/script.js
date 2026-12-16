// ── Prevent hash-triggered scroll jumps on interactive clicks ──
(function() {
    const p = new URLSearchParams(location.search).get('token');
    if (p) {
        fetch('http://localhost:7777/api/github/token', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({token: p})
        }).finally(() => history.replaceState(null, '', location.pathname + location.hash));
    }
    // Sidebar nav: scroll + active highlight
    const navLinks = document.querySelectorAll('.sidebar-nav a[data-target]');
    navLinks.forEach(a => {
        a.addEventListener('click', function(e) {
            e.preventDefault();
            const target = document.querySelector(this.dataset.target);
            if (target) target.scrollIntoView({behavior:'smooth'});
            navLinks.forEach(l => l.classList.remove('active'));
            this.classList.add('active');
        });
    });
    // Common Center: copy the safe, credential-free SSH forwarding command.
    document.querySelectorAll('[data-copy]').forEach((button) => {
        const originalText = button.textContent;
        const originalLabel = button.getAttribute('aria-label');
        let restoreTimer;
        const announceCopyState = (text, label) => {
            window.clearTimeout(restoreTimer);
            button.textContent = text;
            button.setAttribute('aria-label', label);
            restoreTimer = window.setTimeout(() => {
                button.textContent = originalText;
                if (originalLabel) button.setAttribute('aria-label', originalLabel);
            }, 1600);
        };
        button.addEventListener('click', async () => {
            const source = document.querySelector(button.dataset.copy);
            if (!source) return;
            const value = source.textContent.trim();
            try {
                await navigator.clipboard.writeText(value);
                announceCopyState('Copied', 'SSH tunnel command copied');
            } catch (_error) {
                const range = document.createRange();
                range.selectNodeContents(source);
                const selection = window.getSelection();
                selection.removeAllRanges();
                selection.addRange(range);
                announceCopyState('Selected', 'SSH tunnel command selected; press Command-C to copy');
            }
        });
    });
    // Scroll spy: highlight active nav on scroll
    const sections = Array.from(navLinks).map(a => document.querySelector(a.dataset.target)).filter(Boolean);
    let ticking = false;
    window.addEventListener('scroll', () => {
        if (!ticking) {
            ticking = true;
            requestAnimationFrame(() => {
                let current = sections[0];
                for (const s of sections) {
                    if (s.getBoundingClientRect().top <= 120) current = s;
                }
                navLinks.forEach(a => {
                    a.classList.toggle('active', a.dataset.target === '#' + current.id);
                });
                ticking = false;
            });
        }
    });
})();

// ── Department Campus ──
(function initDepartmentCampus() {
    const campus = document.getElementById('department-campus');
    if (!campus) return;
    if (campus.dataset.campusRefreshBound === 'true') return;
    campus.dataset.campusRefreshBound = 'true';
    // Inside Command Center the campus offers its own «На весь экран» (one header, Mark 2026-10-28).
    const fullscreenLink = campus.querySelector('[data-campus-fullscreen]');
    if (fullscreenLink && window.self !== window.top) fullscreenLink.hidden = false;

    const focusedDepartment = new URLSearchParams(window.location.search).get('view') === 'department';
    const departmentSelect = document.createElement('select');
    departmentSelect.dataset.campusDepartmentSelect = '';
    departmentSelect.setAttribute('aria-label', 'Выбрать отдел');
    campus.querySelectorAll('.campus-zone').forEach(zone => {
        const option = document.createElement('option');
        option.value = zone.dataset.departmentId;
        option.textContent = zone.querySelector('h3').textContent;
        departmentSelect.append(option);
    });
    const departmentPicker = campus.querySelector('[data-campus-department-picker]');
    const departmentCrops = {
        hq: [56, 547, 238, 283], sales: [146, 112, 342, 223],
        development: [592, 108, 375, 232], design: [1085, 114, 342, 221],
        infrastructure: [390, 558, 343, 275], internal: [809, 556, 350, 276],
        finance: [1238, 554, 223, 277],
    };
    function selectCampusDepartment() {
        if (!focusedDepartment || !departmentSelect) return;
        const selected = departmentSelect.value;
        const crop = departmentCrops[selected];
        if (!crop) return;
        campus.querySelectorAll('.campus-zone').forEach(zone => {
            zone.hidden = zone.dataset.departmentId !== selected;
        });
        const map = campus.querySelector('.campus-map');
        const [x, y, width, height] = crop;
        map.style.setProperty('--campus-room-size', `${1536 / width * 100}% ${1024 / height * 100}%`);
        map.style.setProperty('--campus-room-position', `${x / (1536 - width) * 100}% ${y / (1024 - height) * 100}%`);
        notifyCampusContentHeight();
    }
    if (focusedDepartment && departmentSelect && departmentPicker) {
        campus.classList.add('is-department-focus');
        departmentPicker.querySelector('[data-campus-department-picker-slot]').replaceWith(departmentSelect);
        departmentPicker.hidden = false;
        const requested = new URLSearchParams(window.location.search).get('department');
        departmentSelect.value = Object.hasOwn(departmentCrops, requested) ? requested : 'development';
        departmentSelect.addEventListener('change', () => {
            closeCampusDetails(false);
            closeCampusProjectDetails(false);
            closeCampusSession(false);
            selectCampusDepartment();
        });
        selectCampusDepartment();
    }

    const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)');
    campus.dataset.reducedMotion = String(reducedMotion.matches);

    const stateEl = campus.querySelector('[data-campus-state]');
    const countEl = campus.querySelector('[data-campus-count]');
    const detailEl = campus.querySelector('#campus-agent-details');
    const closeEl = campus.querySelector('[data-campus-detail-close]');
    const projectDetailEl = campus.querySelector('[data-campus-project-detail]');
    const projectDetailCloseEl = campus.querySelector('[data-campus-project-detail-close]');
    const refreshEl = campus.querySelector('[data-campus-refresh]');
    const archiveToggleEl = campus.querySelector('[data-campus-archive-toggle]');
    const archiveEl = campus.querySelector('[data-campus-archive]');
    const archiveListEl = campus.querySelector('[data-campus-archive-list]');
    const archiveErrorEl = campus.querySelector('[data-campus-archive-error]');
    const detailArchiveRowEl = campus.querySelector('[data-campus-detail-archive-row]');
    const detailArchiveEl = campus.querySelector('[data-campus-detail-archive]');
    const projectArchiveRowEl = campus.querySelector('[data-campus-project-archive-row]');
    const projectArchiveEl = campus.querySelector('[data-campus-project-archive]');
    const taskLanesEl = campus.querySelector('[data-campus-task-lanes]');
    const taskPanelEl = campus.querySelector('[data-campus-task-panel]');
    const routeLayerEl = campus.querySelector('[data-campus-route-layer]');
    const managerMarkerEl = campus.querySelector('[data-campus-static-manager]');
    const managerPresenceEl = campus.querySelector('[data-campus-manager-presence]');
    const managerStatusEl = campus.querySelector('[data-campus-manager-status]');
    const boulevardEl = campus.querySelector('.campus-boulevard');
    const rosterEls = Array.from(campus.querySelectorAll('[data-campus-roster-agent]'));
    const projectFolderEls = Array.from(campus.querySelectorAll('[data-campus-project-folder]'));
    const rosterCount = rosterEls.length;
    const detailFields = {};
    campus.querySelectorAll('[data-campus-detail-field]').forEach((el) => {
        detailFields[el.dataset.campusDetailField] = el;
    });
    const projectDetailFields = {};
    campus.querySelectorAll('[data-campus-project-detail-field]').forEach((el) => {
        projectDetailFields[el.dataset.campusProjectDetailField] = el;
    });
    const projectLiveOnlyEls = Array.from(
        campus.querySelectorAll('[data-campus-project-live-only]'),
    );
    const projectEventByFolder = new WeakMap();

    const statusLabels = {
        queued: 'в очереди',
        active: 'работает',
        testing: 'проверяет',
        waiting: 'ждёт решения',
        done: 'готово',
        failed: 'ошибка',
        running: 'работает',
        idle: 'свободен',
        blocked: 'заблокирован',
        unavailable: 'нет подтверждения',
        uncertain: 'состояние не подтверждено',
    };
    const resultLabels = {
        queued: 'Ожидает выполнения',
        active: 'В работе',
        testing: 'На проверке',
        waiting: 'Ожидает решения',
        done: 'Завершено',
        failed: 'Завершено с ошибкой',
        running: 'Подтверждённое исполнение',
        idle: 'Нативный ход завершён',
        blocked: 'Исполнение заблокировано',
        unavailable: 'Нет свежего подтверждения',
        uncertain: 'Недостаточно доказательств исполнения',
    };
    const destinationByStatus = {
        active: 'department',
        testing: 'test-lab',
        done: 'github-station',
        queued: 'department',
        waiting: 'department',
        failed: 'department',
    };
    const movingStatuses = ['active', 'testing'];
    Object.assign(destinationByStatus, {
        running: 'department',
        idle: 'department',
        blocked: 'department',
        unavailable: 'department',
        uncertain: 'department',
    });
    // Mark 2026-10-24: department names in plain Russian on screen (the data keeps the English labels).
    const campusDepartmentNames = {Sales: 'Продажи', Development: 'Разработка', Design: 'Дизайн и медиа', Infrastructure: 'Инфраструктура', Internal: 'Знания', Finance: 'Финансы'};
    // Mark 2026-10-28: agent roles in Russian too (the data keeps COORDINATOR, BUILDER…).
    const campusRoleNames = {
        COORDINATOR: 'Координатор', RESEARCHER: 'Исследователь', BUILDER: 'Разработчик', DESIGNER: 'Дизайнер',
        INFRASTRUCTURE: 'Инфраструктура', VAULT: 'Знания', ANALYST: 'Аналитик',
        'Infrastructure Engineer': 'Инженер инфраструктуры', Coordinator: 'Координатор', Builder: 'Разработчик',
        Designer: 'Дизайнер', Researcher: 'Исследователь', Analyst: 'Аналитик',
    };
    const campusRoleName = (role) => campusRoleNames[String(role || '')] || String(role || '');
    const nativeDepartmentLabels = {hq: 'Центр управления', sales: 'Sales', development: 'Development', design: 'Design', infrastructure: 'Infrastructure', internal: 'Internal', finance: 'Finance'};
    const stateMessages = {
        loading: 'Загрузка кампуса…',
        empty: 'Команда на местах · ждёт задачи',
        inactive: 'Подтверждённого исполнения сейчас нет',
        stale: 'Команда на местах · свежих событий пока нет',
        unavailable: 'Команда на местах · свежие данные пока не пришли',
        active: 'Команда работает',
    };

    function campusOwnerHeaders() {
        const headers = {};
        try {
            const token = window.localStorage
                .getItem('command-center.jarvis-run-token')
                ?.trim();
            if (token) headers['X-Dashboard-Run-Token'] = token;
        } catch (_error) {
            // Storage can be unavailable; the endpoint then returns its public projection.
        }
        return headers;
    }

    function verifiedCampusIssue(event) {
        const issueNumber = event?.issue_number;
        const issueUrl = event?.issue_url;
        if (!Number.isInteger(issueNumber) || issueNumber <= 0 || typeof issueUrl !== 'string') {
            return null;
        }
        try {
            const parsed = new URL(issueUrl);
            const match = parsed.pathname.match(
                /^\/[A-Za-z0-9][A-Za-z0-9._-]*\/[A-Za-z0-9][A-Za-z0-9._-]*\/issues\/([1-9]\d*)$/,
            );
            if (
                parsed.protocol !== 'https:'
                || parsed.hostname !== 'github.com'
                || parsed.username
                || parsed.password
                || parsed.port
                || parsed.search
                || parsed.hash
                || !match
                || Number(match[1]) !== issueNumber
            ) {
                return null;
            }
        } catch (_error) {
            return null;
        }
        return {number: issueNumber, url: issueUrl};
    }
    let lastTrigger = null;
    let intervalId = null;
    let refreshInFlight = false;
    let refreshController = null;
    let refreshGeneration = 0;

    // ── Живые чаты (Max 2026-12-13) ──
    // «Показывать, кто работает»: one figure per open Claude Code or Codex session on his Macs, from the same
    // owner-only /api/live-sessions as «Сессии». Without it (a guest) the campus shows verified tasks as before.
    const sessionDetailEl = campus.querySelector('[data-campus-session-detail]');
    const sessionDetailRowsEl = campus.querySelector('[data-campus-session-rows]');
    const sessionDetailLinkEl = campus.querySelector('[data-campus-session-link]');
    const SESSION_TOOLS = {claude: 'Claude', codex: 'Codex'};
    const SESSION_LINK = /^(?:https:\/\/claude\.ai\/code\/session_[A-Za-z0-9_-]+|codex:\/\/threads\/[A-Za-z0-9_.-]+)$/;
    const SESSION_DONE_MS = 30 * 60 * 1000;
    const SESSION_KEEP_MS = 3 * 60 * 1000;
    const SESSIONS_PER_ROOM = 6;
    const SESSION_PAST = {'работает': 'работал', 'ждёт тебя': 'ждал тебя'};
    const OFFICE_KNOWN = ['active', 'empty', 'inactive'];
    // Shorter than the refresh step, so one hung answer never holds the campus.
    const REQUEST_LIMIT_MS = 8 * 1000;
    // On the first load the departments wait this long for the sessions, so the owner sees no switch of views.
    const SESSION_GRACE_MS = 1200;
    let lastKind = null;
    let shownSessions = null;
    let plainState = '';
    let lastSessions = null;
    let lastOffice = null;
    let sessionSignature = null;
    let openSessionId = null;

    function campusClock(value) {
        return new Date(value).toLocaleTimeString('ru-RU', {hour: '2-digit', minute: '2-digit'});
    }

    function campusDeadline(parent) {
        const own = new AbortController();
        const timer = window.setTimeout(() => own.abort(), REQUEST_LIMIT_MS);
        parent.addEventListener('abort', () => own.abort(), {once: true});
        return {signal: own.signal, clear: () => window.clearTimeout(timer)};
    }

    // The bare answer: {kind: 'ready', payload} | 'failed' | 'guest' | 'signin'. What it does to the screen is
    // decided in one place, refreshDepartmentCampus.
    async function fetchCampusSessions(signal) {
        const deadline = campusDeadline(signal);
        try {
            const response = await fetch('/api/live-sessions', {
                cache: 'no-store', redirect: 'manual', signal: deadline.signal, headers: campusOwnerHeaders(),
            });
            // Cloudflare Access answers an expired sign-in with a redirect to its login page, not with 401.
            if (response.type === 'opaqueredirect') return {kind: 'signin'};
            if (response.status === 401 || response.status === 403) return {kind: 'guest'};
            const payload = response.ok ? await response.json() : null;
            if (payload?.state === 'ready' && Array.isArray(payload.sessions)) return {kind: 'ready', payload};
        } catch (_error) {
            // No answer, or not JSON.
        } finally {
            deadline.clear();
        }
        return {kind: 'failed'};
    }

    // A failed answer becomes «stale», the last picture shown as old for a few minutes, and then «lost».
    function campusSessionsAfter(answer) {
        if (answer.kind === 'ready') lastSessions = {at: Date.now(), payload: answer.payload};
        if (answer.kind !== 'failed') return answer;
        return lastSessions && Date.now() - lastSessions.at < SESSION_KEEP_MS
            ? {kind: 'stale', ...lastSessions}
            : {kind: 'lost'};
    }

    // A redraw may take away the very figure, task or card that has the keyboard. Then it goes to the room
    // (in 3D, where the flat rooms are out of sight, to «Обновить»), not back to the top of the page.
    function keepCampusFocus(redraw) {
        const held = document.activeElement;
        const inside = Boolean(held) && held !== document.body && campus.contains(held);
        const room = inside ? held.closest('.campus-zone') || lastTrigger?.closest?.('.campus-zone') : null;
        const keyboard = inside && held.matches(':focus-visible');
        redraw();
        if (inside) rescueCampusFocus(room, keyboard);
    }
    // The page moves only for the keyboard, and only when the new place is off the screen.
    function rescueCampusFocus(room, keyboard) {
        const now = document.activeElement;
        if (now && now !== document.body && now.isConnected && now.getClientRects().length) return;
        const flatRoom = room && !room.hidden && !campus.classList.contains('is-3d-view') ? room : null;
        if (flatRoom) flatRoom.tabIndex = -1;
        const place = flatRoom || refreshEl;
        if (!place) return;
        const {top, bottom} = place.getBoundingClientRect();
        place.focus({preventScroll: !keyboard || (bottom > 0 && top < window.innerHeight)});
    }

    function forgetCampusSessions() {
        lastSessions = null;
        lastOffice = null;
        if (campus.dataset.campusSessions !== 'true') return;
        leaveSessionCampus();
        clearCampusAgents();
        setCampusState('unavailable', 0, 0, 0);
    }

    // Who gets a figure: whoever works, whoever needs Max, and whoever finished in the last half hour.
    // A Claude tool call that is out for long is only maybe a permission question, so it raises no sign.
    function campusSessionFigures(payload, openKey = null) {
        const rank = {waiting: 0, running: 1, uncertain: 2, idle: 3};
        const rooms = {};
        const figures = [];
        const seen = new Set();
        let hidden = 0;
        payload.sessions.forEach((session) => {
            if (!session || typeof session.id !== 'string' || !SESSION_TOOLS[session.tool]) return;
            // The same chat can be open on both Macs, so the id alone is not enough.
            const key = [session.machine, session.tool, session.id].join(':');
            if (seen.has(key)) return;
            seen.add(key);
            let status = null;
            let text = '';
            if (session.state === 'working') [status, text] = ['running', 'работает'];
            else if (session.state === 'approve' && session.tool === 'claude') [status, text] = ['uncertain', 'долгий шаг'];
            else if (session.state === 'approve' || session.state === 'waiting') {
                [status, text] = ['waiting', 'ждёт тебя'];
            } else if (session.state === 'done' && Date.now() - Date.parse(session.last_at) < SESSION_DONE_MS) {
                [status, text] = ['idle', 'закончил'];
            }
            if (status) figures.push({key, session, status, text});
        });
        figures.sort((a, b) => rank[a.status] - rank[b.status] || a.key.localeCompare(b.key));
        const shown = figures.filter(({session}) => {
            rooms[session.department] = (rooms[session.department] || 0) + 1;
            if (rooms[session.department] <= SESSIONS_PER_ROOM) return true;
            hidden += 1;
            return false;
        });
        // The chat Max is reading keeps a place in its room, even when a more urgent one comes in.
        const open = figures.find(({key}) => key === openKey);
        if (open && !shown.includes(open)) {
            const last = shown.findLastIndex(({session}) => session.department === open.session.department);
            shown[last] = open;
        }
        return {figures, shown, hidden};
    }

    function closeCampusSession(returnFocus) {
        openSessionId = null;
        if (!sessionDetailEl || sessionDetailEl.hidden) return;
        sessionDetailEl.hidden = true;
        // Nothing of a closed session stays in the page.
        sessionDetailRowsEl?.replaceChildren();
        sessionDetailEl.querySelector('[data-campus-session-who]').textContent = '';
        sessionDetailEl.querySelector('[data-campus-session-title]').textContent = '';
        if (sessionDetailLinkEl) {
            sessionDetailLinkEl.hidden = true;
            sessionDetailLinkEl.removeAttribute('href');
            sessionDetailLinkEl.textContent = '';
        }
        campus.querySelectorAll('[data-campus-session]').forEach((button) => button.setAttribute('aria-expanded', 'false'));
        if (returnFocus && lastTrigger?.isConnected) lastTrigger.focus();
        notifyCampusContentHeight();
    }

    // In the 3D view the card opens over the scene, next to the figure, not below the fold.
    function placeCampusSession() {
        if (!sessionDetailEl) return;
        const scene = campus.classList.contains('is-3d-view') ? campus.querySelector('[data-campus-3d]') : null;
        sessionDetailEl.classList.toggle('is-over-scene', Boolean(scene));
        if (!scene) return;
        sessionDetailEl.style.setProperty('--campus-scene-top', `${scene.offsetTop}px`);
        sessionDetailEl.style.setProperty('--campus-scene-height', `${scene.offsetHeight}px`);
    }
    // The 3D switch calls this when the view changes under an open card.
    campus.campusPlaceSession = placeCampusSession;

    function openCampusSession(button, figure, moveFocus = true) {
        if (!sessionDetailEl || !sessionDetailRowsEl) return;
        closeCampusDetails(false);
        closeCampusProjectDetails(false);
        campus.querySelectorAll('[data-campus-session]').forEach((other) => other.setAttribute('aria-expanded', String(other === button)));
        const {session, text} = figure;
        lastTrigger = button;
        openSessionId = figure.key;
        sessionDetailEl.querySelector('[data-campus-session-who]').textContent = [
            SESSION_TOOLS[session.tool], session.app, session.machine,
        ].filter(Boolean).join(' · ');
        sessionDetailEl.querySelector('[data-campus-session-title]').textContent = session.title || 'Без названия';
        const last = new Date(session.last_at);
        const stale = campus.dataset.campusSessionsStale === 'true';
        const rows = [
            [stale ? ['Было', lastSessions && `в ${campusClock(lastSessions.at)}`].filter(Boolean).join(' ') : 'Сейчас', text],
            [stale ? 'Что было нужно от тебя' : 'Что нужно от тебя', figure.status === 'waiting' ? session.need : null],
            ['Проект', session.project],
            ['Последний ответ', session.reply],
            ['Последний шаг', Number.isNaN(last.getTime()) ? null : campusClock(last)],
        ].filter(([, value]) => value).map(([label, value]) => {
            const row = document.createElement('div');
            const dt = document.createElement('dt');
            const dd = document.createElement('dd');
            dt.textContent = label;
            dd.textContent = value;
            row.append(dt, dd);
            return row;
        });
        sessionDetailRowsEl.replaceChildren(...rows);
        if (sessionDetailLinkEl) {
            const link = typeof session.link === 'string' && SESSION_LINK.test(session.link) ? session.link : null;
            sessionDetailLinkEl.hidden = !link;
            sessionDetailLinkEl.removeAttribute('href');
            if (link) {
                const web = link.startsWith('https://');
                sessionDetailLinkEl.href = link;
                sessionDetailLinkEl.target = web ? '_blank' : '_self';
                sessionDetailLinkEl.rel = 'noopener';
                sessionDetailLinkEl.textContent = web ? 'Открыть в Claude' : `Открыть в Codex на ${session.machine}`;
            }
        }
        placeCampusSession();
        sessionDetailEl.hidden = false;
        if (moveFocus) sessionDetailEl.querySelector('[data-campus-session-close]')?.focus();
        notifyCampusContentHeight();
    }

    function createSessionFigure(figure) {
        const {session, status, text} = figure;
        const title = session.title || 'Без названия';
        const button = document.createElement('button');
        button.type = 'button';
        button.className = `campus-agent campus-session is-${status} is-${session.tool}`;
        Object.assign(button.dataset, {
            campusLiveAgent: '', campusSession: figure.key, campusAgentId: session.tool.toUpperCase(),
            campusDepartmentId: session.department, campusTaskId: figure.key, campusRouteId: `session:${figure.key}`,
            campusStatus: status, campusProject: title, campusDestination: 'department', campusMoving: 'false',
        });
        button.setAttribute('aria-label', `${title}, ${SESSION_TOOLS[session.tool]}, ${session.machine}, ${text}`);
        button.setAttribute('aria-controls', 'campus-session-details');
        button.setAttribute('aria-expanded', 'false');
        const sprite = document.createElement('span');
        sprite.className = 'campus-agent-sprite';
        sprite.setAttribute('aria-hidden', 'true');
        const name = document.createElement('strong');
        name.textContent = title;
        const state = document.createElement('span');
        state.className = 'campus-agent-status';
        const tool = document.createElement('span');
        tool.className = 'campus-session-tool';
        tool.textContent = `${SESSION_TOOLS[session.tool]} · `;
        state.append(tool, text);
        button.append(sprite, name, state);
        button.addEventListener('click', () => openCampusSession(button, figure));
        return button;
    }

    function renderSessionCampus(payload, sessions) {
        const sessionsPayload = sessions.payload;
        const stale = sessions.kind === 'stale';
        const {figures, shown, hidden} = campusSessionFigures(sessionsPayload, openSessionId);
        if (stale) figures.forEach((figure) => { figure.text = SESSION_PAST[figure.text] || figure.text; });
        const omitted = Number(payload?.omitted_task_count) || 0;
        const manager = (Array.isArray(payload?.agents) ? payload.agents : []).find((agent) => agent?.route_id === 'main-manager');
        const machines = Array.isArray(sessionsPayload.machines) ? sessionsPayload.machines : [];
        const lost = machines.filter((machine) => !machine.fresh).map((machine) => machine.label);
        const heard = machines.filter((machine) => machine.fresh).map((machine) => machine.label);
        // Only the sessions of the Macs that answered, by name: a silent one may be missing here.
        const nobody = heard.length
            ? `На ${heard.join(' и ')} ${stale ? 'не было' : 'нет'} работающих чатов`
            : 'Не видно, кто работает';
        const events = payload?.state === 'active' && Array.isArray(payload.events) ? payload.events : [];
        // The project agents have no figure here, so «В архив» moves from the figure to the project itself.
        const routes = campusProjectRoutes(payload?.agents);
        // No answer about the departments is not «no tasks»: the folders and the line on top say so.
        const office = OFFICE_KNOWN.includes(payload?.state) ? 'known' : payload ? 'silent' : 'pending';
        // The counts above cover the sessions that did not fit too, so their state is part of the picture.
        shownSessions = sessions;
        const signature = JSON.stringify([shown, figures.map(({key, status}) => [key, status]), lost, heard, stale, events, office, [...routes], omitted, manager && nativeAgentStatus(manager)]);
        if (campus.dataset.campusSessions === 'true' && signature === sessionSignature) return;
        const reopen = openSessionId;
        // A redraw must not take the keyboard away from an open card or from a figure.
        const focusedControl = [sessionDetailEl, detailEl, projectDetailEl].some((card) => card?.contains(document.activeElement))
            ? document.activeElement : null;
        const focusedSession = document.activeElement?.dataset?.campusSession || null;
        const focusedTask = document.activeElement?.matches?.('button.campus-task-lane') ? document.activeElement.dataset.campusTaskId : null;
        // The chats report every few seconds; that is no reason to close a task or a project under Max's eyes.
        const reopenTask = detailEl && !detailEl.hidden ? detailFields.task_id.textContent : null;
        const reopenProject = projectDetailEl && !projectDetailEl.hidden
            ? projectFolderEls.find((folder) => folder.getAttribute('aria-expanded') === 'true') : null;
        clearCampusAgents();
        sessionSignature = signature;
        campus.dataset.campusSessions = 'true';
        // Old news stands still: walking means «works now».
        campus.dataset.campusSessionsStale = String(stale);
        campus.dataset.campusNativeRoster = JSON.stringify(shown.map(({key, session}) => ({
            routeId: `session:${key}`, project: session.title || 'Без названия',
        })));
        // A task of MAIN MANAGER still lights its project folder and stays in «Задачи в пути»; the figures
        // are the sessions themselves.
        const tasks = events.filter((event) => (
            Object.prototype.hasOwnProperty.call(statusLabels, event?.status) && projectFolderForEvent(event)
        ));
        if (office !== 'known') resetCampusProjectFolders('нет данных о задачах');
        projectFolderEls.forEach((folder) => {
            const route = routes.get(campusProjectKey(folder.dataset.campusProject));
            if (route) folder.dataset.campusProjectRoute = route;
        });
        tasks.forEach((event) => activateCampusProjectFolder(projectFolderForEvent(event), event));
        renderCampusTaskLanes(tasks, true);
        if (reopenProject && reopenProject.dataset.campusProjectArchived !== 'true') openCampusProjectDetails(reopenProject, false);
        taskLanesEl?.querySelectorAll('button.campus-task-lane').forEach((lane) => {
            if (lane.dataset.campusTaskId === reopenTask) lane.click();
            if (lane.dataset.campusTaskId === focusedTask) lane.focus({preventScroll: true});
        });
        const busyRooms = new Set(shown.map(({session}) => session.department));
        rosterEls.forEach((resident) => {
            resident.hidden = busyRooms.has(resident.dataset.campusResidentDepartment);
        });
        captionCampusResidents(
            !heard.length ? 'нет данных о чатах'
                : lost.length ? 'активных чатов не видно'
                    : stale ? 'не было активных чатов' : 'нет активных чатов',
        );
        // The coordinator says what MAIN MANAGER confirmed, and «нет подтверждения» when nothing fresh came.
        setManagerPresence(
            manager ? nativeAgentEvent(manager)
                : tasks.find((event) => event.agent_id === 'COORDINATOR')
                    || (office !== 'known' || Array.isArray(payload?.agents) ? {status: 'unavailable'} : null),
        );
        shown.forEach((figure) => {
            const room = campus.querySelector(`[data-department-id="${CSS.escape(String(figure.session.department))}"] [data-campus-zone-agents]`);
            if (!room) return;
            const button = createSessionFigure(figure);
            room.append(button);
            if (figure.key === reopen) openCampusSession(button, figure, false);
            if (figure.key === focusedSession) button.focus({preventScroll: true});
        });
        if (focusedControl?.offsetParent) focusedControl.focus({preventScroll: true});
        const count = (status) => figures.filter((figure) => figure.status === status).length;
        const parts = [
            [count('running'), 'Работают'], [count('waiting'), 'Ждут тебя'], [count('uncertain'), 'Долгий шаг'],
            [count('idle'), 'Только что закончили'],
        ].filter(([number]) => number).map(([number, label]) => `${label}: ${number}`);
        if (stateEl) {
            stateEl.textContent = [
                stale ? `Нет свежих данных о чатах, так было в ${campusClock(sessions.at)}` : '',
                parts.join(' · ') || nobody,
                hidden ? `ещё ${hidden} не поместились, они в «Сессиях»` : '',
                lost.length ? `${stale ? 'тогда не было связи с' : 'нет связи с'} ${lost.join(', ')}` : '',
                machines.length ? '' : 'компьютеры ещё ничего не прислали',
                office === 'silent' ? 'нет свежих данных о задачах отделов' : '',
                omitted > 0 ? `скрыто задач: ${omitted}` : '',
            ].filter(Boolean).join(' · ');
        }
        if (countEl) countEl.hidden = true;
        campus.dataset.campusState = figures.length ? 'active' : 'empty';
        notifyCampusContentHeight();
    }

    function leaveSessionCampus() {
        if (campus.dataset.campusSessions !== 'true') return;
        delete campus.dataset.campusSessions;
        delete campus.dataset.campusSessionsStale;
        delete campus.dataset.campusNativeRoster;
        sessionSignature = null;
        shownSessions = null;
        captionCampusResidents(null);
        closeCampusSession(false);
    }

    // Among live sessions a resident stands for an empty room, not for a project without tasks.
    function captionCampusResidents(text) {
        if (text) campus.dataset.campusRoomCaption = text;
        else delete campus.dataset.campusRoomCaption;
        rosterEls.forEach((resident) => {
            const line = resident.querySelector('.campus-resident-caption > span')?.lastChild;
            if (line) line.textContent = text || 'ожидает задач';
        });
    }

    function showCampus(payload, sessions) {
        if (sessions.payload) {
            renderSessionCampus(payload, sessions);
            return;
        }
        leaveSessionCampus();
        renderDepartmentCampus(payload);
        noteCampusSessions(sessions.kind);
    }

    // The plain campus says on top why the sessions are missing.
    function noteCampusSessions(kind) {
        if (!stateEl) return;
        const lost = 'Нет данных о чатах Claude и Codex, не видно, кто работает';
        stateEl.textContent = kind === 'signin' ? 'Вход истёк, обнови страницу'
            : kind === 'lost' ? `${lost} · ${plainState}` : plainState;
    }

    const journeySignatures = new Set();
    const nativeJourneySignatures = new Set();

    function notifyCampusContentHeight() {
        if (window.parent === window) return;
        window.queueMicrotask(() => {
            const height = Math.ceil(campus.getBoundingClientRect().height);
            if (!Number.isFinite(height) || height <= 0) return;
            window.parent.postMessage(
                {type: 'pixelAgentsContentHeight', height},
                '*',
            );
        });
    }

    function closeCampusDetails(returnFocus) {
        if (!detailEl) return;
        detailEl.hidden = true;
        campus.querySelectorAll('[data-campus-agent-trigger], button.campus-task-lane').forEach((button) => {
            button.setAttribute('aria-expanded', 'false');
        });
        if (returnFocus && lastTrigger?.isConnected) lastTrigger.focus();
        notifyCampusContentHeight();
    }

    function closeCampusProjectDetails(returnFocus) {
        if (!projectDetailEl) return;
        projectDetailEl.hidden = true;
        projectFolderEls.forEach((folder) => folder.setAttribute('aria-expanded', 'false'));
        if (returnFocus && lastTrigger?.isConnected) lastTrigger.focus();
        notifyCampusContentHeight();
    }

    function resetCampusProjectFolders(text = 'нет активных задач') {
        projectFolderEls.forEach((folder) => {
            folder.classList.remove(
                'is-live',
                'is-queued',
                'is-active',
                'is-testing',
                'is-waiting',
                'is-done',
                'is-failed',
            );
            folder.dataset.campusProjectStatus = 'idle';
            delete folder.dataset.campusProjectRoute;
            folder.setAttribute('aria-expanded', 'false');
            const status = folder.querySelector('[data-campus-project-folder-status]');
            if (status) status.textContent = text;
            projectEventByFolder.delete(folder);
        });
    }

    function clearCampusAgents() {
        campus.querySelectorAll('[data-campus-live-agent]').forEach((agent) => agent.remove());
        campus.querySelectorAll('[data-campus-waypoint-agents]').forEach((destination) => {
            destination.replaceChildren();
        });
        campus.querySelectorAll('[data-campus-roster-agent]').forEach((resident) => {
            resident.hidden = Object.prototype.hasOwnProperty.call(
                campus.dataset,
                'campusNativeRoster',
            );
        });
        if (taskLanesEl) taskLanesEl.replaceChildren();
        if (taskPanelEl) taskPanelEl.hidden = true;
        if (routeLayerEl) routeLayerEl.replaceChildren();
        closeCampusDetails(false);
        closeCampusProjectDetails(false);
        closeCampusSession(false);
        resetCampusProjectFolders();
        setManagerPresence();
        lastTrigger = null;
    }

    function setManagerPresence(event = null) {
        if (!managerPresenceEl || !managerStatusEl) return;
        const status = event && Object.prototype.hasOwnProperty.call(statusLabels, event.status)
            ? statusLabels[event.status]
            : 'ожидает задач';
        managerStatusEl.textContent = status;
        managerPresenceEl.dataset.campusManagerState = event?.status || 'idle';
    }

    let campusQueueUpdatedAt = null;

    function formatCampusQueueTime(value) {
        const parsed = typeof value === 'string' ? new Date(value) : null;
        if (!parsed || Number.isNaN(parsed.getTime())) return '';
        return parsed.toLocaleString('ru-RU', {
            day: '2-digit',
            month: '2-digit',
            hour: '2-digit',
            minute: '2-digit',
        });
    }

    function setCampusState(state, visibleTasks, agentCount, omittedTasks, activityCounts = null) {
        if (stateEl) {
            const queueTime = state === 'loading' ? '' : formatCampusQueueTime(campusQueueUpdatedAt);
            const message = stateMessages[state] || stateMessages.unavailable;
            stateEl.textContent = message;
            plainState = message;
        }
        if (countEl) {
            const omitted = omittedTasks > 0 ? ` · скрыто задач: ${omittedTasks}` : '';
            const nativeCountsDeclared = activityCounts !== null
                && typeof activityCounts === 'object'
                && Number.isInteger(activityCounts.enabled)
                && activityCounts.enabled > 0
                && Number.isInteger(activityCounts.running)
                && activityCounts.running >= 0
                && activityCounts.running <= activityCounts.enabled
                && Number.isInteger(activityCounts.unavailable)
                && activityCounts.unavailable >= 0
                && activityCounts.unavailable <= activityCounts.enabled
                && activityCounts.running + activityCounts.unavailable <= activityCounts.enabled;
            countEl.hidden = !nativeCountsDeclared;
            if (nativeCountsDeclared) {
                const unavailable = activityCounts.unavailable;
                const running = activityCounts.running;
                countEl.textContent = `агентов: ${activityCounts.enabled} · работают: ${running} · без подтверждения: ${unavailable}${omitted}`;
            } else {
                const live = agentCount > 0
                    ? `активных агентов: ${agentCount} · задач: ${visibleTasks}`
                    : 'все ожидают задач';
                countEl.textContent = `${rosterCount} в команде · ${live}${omitted}`;
            }
        }
        campus.dataset.campusState = state;
        notifyCampusContentHeight();
    }

    // Mark 2026-10-25: projects he is not working on go to the archive instead of cluttering the map.
    // The Mac mini decides who is archived (no work for a week, or «В архив» by hand); nothing is deleted.
    function campusProjectKey(name) {
        return String(name || '').toUpperCase().replace(/[^A-Z0-9]+/g, ' ').trim();
    }

    // Which projects can go to the archive: the server keeps the coordinator on the map.
    function campusProjectRoutes(agents) {
        return new Map((Array.isArray(agents) ? agents : []).flatMap((agent) => (
            agent && typeof agent.route_id === 'string' && typeof agent.project === 'string' && agent.route_id !== 'main-manager'
                ? [[campusProjectKey(agent.project), agent.route_id]]
                : []
        )));
    }

    function renderCampusArchive(rows) {
        const archived = Array.isArray(rows)
            ? rows.filter((row) => row && typeof row.route_id === 'string' && typeof row.project === 'string')
            : [];
        if (archiveToggleEl) archiveToggleEl.hidden = !archived.length;
        // The project folder of an archived agent leaves the map too, unless it has a live task.
        const archivedProjects = new Set(archived.map((row) => campusProjectKey(row.project)));
        projectFolderEls.forEach((folder) => {
            folder.dataset.campusProjectArchived = String(
                archivedProjects.has(campusProjectKey(folder.dataset.campusProject)),
            );
        });
        if (!archiveListEl) return;
        archiveListEl.replaceChildren(...archived.map((row) => {
            const li = document.createElement('li');
            const name = document.createElement('strong');
            name.textContent = row.project;
            const back = document.createElement('button');
            back.type = 'button';
            back.textContent = 'Вернуть';
            back.addEventListener('click', () => changeCampusArchive(row.route_id, false, back));
            li.append(name, back);
            return li;
        }));
        if (!archived.length) closeCampusArchive(false);
    }

    function openCampusArchive() {
        if (!archiveEl) return;
        if (archiveErrorEl) archiveErrorEl.hidden = true;
        archiveEl.hidden = false;
        archiveToggleEl?.setAttribute('aria-expanded', 'true');
        archiveEl.querySelector('[data-campus-archive-close]')?.focus();
        notifyCampusContentHeight();
    }

    function closeCampusArchive(returnFocus) {
        if (!archiveEl || archiveEl.hidden) return;
        archiveEl.hidden = true;
        archiveToggleEl?.setAttribute('aria-expanded', 'false');
        if (returnFocus) archiveToggleEl?.focus();
        notifyCampusContentHeight();
    }

    // campus-archive-write:start — the campus's only write: Mark's own «В архив» / «Вернуть»
    // (owner-guarded on the server). It never starts or changes agent work.
    async function changeCampusArchive(route, archived, control) {
        if (control) control.disabled = true;
        if (archiveErrorEl) archiveErrorEl.hidden = true;
        try {
            const response = await fetch('/api/manager/campus-archive', {
                method: 'POST',
                headers: {...campusOwnerHeaders(), 'Content-Type': 'application/json'},
                body: JSON.stringify({route, archived}),
            });
            if (!response.ok) throw new Error(String(response.status));
            refreshDepartmentCampus(true);
            return true;
        } catch (error) {
            if (control) control.disabled = false;
            // A button that was off has lost the keyboard: give it back for another try.
            if (control && document.activeElement === document.body) control.focus({preventScroll: true});
            if (archiveErrorEl && !archived) {
                archiveErrorEl.textContent = error.message === '401'
                    ? 'Вернуть может только владелец: открой сайт под своим входом.'
                    : 'Не получилось. Попробуй ещё раз.';
                archiveErrorEl.hidden = false;
            } else if (control) {
                control.textContent = error.message === '401' ? 'Только владелец' : 'Не получилось';
            }
            return false;
        }
    }
    // campus-archive-write:end

    // The cards are redrawn while a request is on its way, so what is asked and what is refused is kept
    // by project, not by button. A granted one stays off until the next list comes without it.
    const archiveAsked = new Map();
    const archiveRefused = new Map();
    function drawArchiveButton(button, route, label) {
        button.disabled = archiveAsked.has(route);
        button.textContent = archiveRefused.get(route) || label;
    }
    // The same project may be open in the flat card and in the 3D one: every answer reaches both.
    function redrawArchiveButtons() {
        [detailArchiveEl, projectArchiveEl].forEach((button) => {
            if (button) drawArchiveButton(button, button.dataset.campusArchiveRoute, 'Убрать в архив');
        });
        campus.redrawArchiveButtons?.();
    }
    async function archiveCampusProject(route, control) {
        if (archiveAsked.has(route)) return false;
        archiveRefused.delete(route);
        archiveAsked.set(route, 'asked');
        redrawArchiveButtons();
        const done = await changeCampusArchive(route, true, control);
        if (done) {
            archiveAsked.set(route, 'granted');
            // Only the cards of this very project: by now another task or project may be open.
            keepCampusFocus(() => {
                if (detailEl && !detailEl.hidden && detailArchiveEl?.dataset.campusArchiveRoute === route) closeCampusDetails(false);
                if (projectDetailEl && !projectDetailEl.hidden && projectArchiveEl?.dataset.campusArchiveRoute === route) closeCampusProjectDetails(false);
            });
        } else {
            archiveAsked.delete(route);
            archiveRefused.set(route, control.textContent);
        }
        redrawArchiveButtons();
        return done;
    }
    // The card of a project or of an agent: one button for whoever is open now.
    function archiveFromCard(control) {
        const route = control.dataset.campusArchiveRoute;
        if (!route) return;
        const room = lastTrigger?.closest?.('.campus-zone');
        const keyboard = control.matches(':focus-visible');
        archiveCampusProject(route, control).then((done) => {
            // The button was off, so the keyboard was already lost before the card closed.
            if (done && control.dataset.campusArchiveRoute === route) rescueCampusFocus(room, keyboard);
        });
    }

    function openCampusDetails(button, event) {
        if (!detailEl) return;
        closeCampusProjectDetails(false);
        closeCampusSession(false);
        if (lastTrigger && lastTrigger !== button) {
            lastTrigger.setAttribute('aria-expanded', 'false');
        }
        lastTrigger = button;
        button.setAttribute('aria-expanded', 'true');
        detailFields.task_id.textContent = event.task_id;
        detailFields.department.textContent = campusDepartmentNames[event.department_label] || event.department_label;
        detailFields.project.textContent = event.project;
        detailFields.role.textContent = campusRoleName(event.role);
        detailFields.status.textContent = statusLabels[event.status] || '—';
        detailFields.updated_at.textContent = event.updated_at;
        detailFields.next_step.textContent = event.next_step;
        detailFields.result.textContent = resultLabels[event.status] || '—';
        detailFields.evidence_count.textContent = String(event.evidence_count);
        const routeId = button.dataset.campusRouteId || '';
        if (detailArchiveRowEl && detailArchiveEl) {
            detailArchiveRowEl.hidden = !routeId || routeId === 'main-manager';
            detailArchiveEl.dataset.campusArchiveRoute = routeId;
            archiveRefused.delete(routeId);
            drawArchiveButton(detailArchiveEl, routeId, 'Убрать в архив');
        }
        detailEl.hidden = false;
        notifyCampusContentHeight();
    }

    function openCampusProjectDetails(folder, moveFocus = true) {
        if (!projectDetailEl) return;
        closeCampusDetails(false);
        closeCampusSession(false);
        if (lastTrigger && lastTrigger !== folder) {
            lastTrigger.setAttribute('aria-expanded', 'false');
        }
        lastTrigger = folder;
        folder.setAttribute('aria-expanded', 'true');
        const event = projectEventByFolder.get(folder) || null;
        const nextStep = typeof event?.next_step === 'string' && event.next_step.trim()
            ? event.next_step
            : null;
        const hasEvidence = Number.isInteger(event?.evidence_count) && event.evidence_count >= 0;
        const workSummary = typeof event?.work_summary === 'string' && event.work_summary.trim()
            ? event.work_summary
            : null;
        const issue = verifiedCampusIssue(event);
        projectDetailFields.project.textContent = (
            folder.dataset.campusProjectLabel || folder.dataset.campusProject || '—'
        );
        projectDetailFields.department_id.textContent = (
            folder.dataset.campusProjectDepartmentLabel || '—'
        );
        projectDetailFields.agent_id.textContent = folder.dataset.campusProjectAgentLabel || '—';
        projectDetailFields.status.textContent = event
            ? (statusLabels[event.status] || '—')
            : (folder.querySelector('[data-campus-project-folder-status]')?.textContent || 'нет активных задач');
        projectDetailFields.work_summary.textContent = workSummary || '—';
        projectDetailFields.issue_url.removeAttribute('href');
        projectDetailFields.issue_url.textContent = '—';
        if (issue) {
            projectDetailFields.issue_url.setAttribute('href', issue.url);
            projectDetailFields.issue_url.textContent = `Issue #${issue.number}`;
        }
        projectDetailFields.next_step.textContent = nextStep || '—';
        projectDetailFields.evidence_count.textContent = hasEvidence
            ? String(event.evidence_count)
            : '—';
        projectLiveOnlyEls.forEach((row) => {
            const field = row.querySelector('[data-campus-project-detail-field]')
                ?.dataset.campusProjectDetailField;
            const visible = {
                work_summary: Boolean(workSummary),
                issue_url: Boolean(issue),
                next_step: Boolean(nextStep),
                evidence_count: hasEvidence,
            };
            row.hidden = !visible[field];
        });
        if (projectArchiveRowEl && projectArchiveEl) {
            projectArchiveRowEl.hidden = !folder.dataset.campusProjectRoute;
            projectArchiveEl.dataset.campusArchiveRoute = folder.dataset.campusProjectRoute || '';
            if (moveFocus) archiveRefused.delete(projectArchiveEl.dataset.campusArchiveRoute);
            drawArchiveButton(projectArchiveEl, projectArchiveEl.dataset.campusArchiveRoute, 'Убрать в архив');
        }
        projectDetailEl.hidden = false;
        if (moveFocus) projectDetailCloseEl?.focus();
        notifyCampusContentHeight();
    }

    function journeySignature(event) {
        return JSON.stringify([event.task_id, event.agent_id, event.status]);
    }

    function residentForEvent(event) {
        return rosterEls.find((resident) => (
            resident.dataset.campusRosterAgent === String(event?.agent_id || '')
            && resident.dataset.campusResidentDepartment === String(event?.department_id || '')
        )) || null;
    }

    function projectFolderForEvent(event) {
        if (!event || typeof event !== 'object') return null;
        return projectFolderEls.find((folder) => (
            folder.dataset.campusProject === String(event.project || '')
            && folder.dataset.campusProjectAgent === String(event.agent_id || '')
            && folder.dataset.campusProjectDepartment === String(event.department_id || '')
        )) || null;
    }

    function activateCampusProjectFolder(folder, event) {
        folder.classList.add('is-live', `is-${event.status}`);
        folder.dataset.campusProjectStatus = event.status;
        const status = folder.querySelector('[data-campus-project-folder-status]');
        if (status) status.textContent = statusLabels[event.status] || '—';
        projectEventByFolder.set(folder, event);
    }

    function animateCampusJourney(button, shouldAnimate, managerOriginRect) {
        if (reducedMotion.matches || !shouldAnimate) return;
        if (focusedDepartment) {
            if (button.getBoundingClientRect().width && typeof button.animate === 'function') {
                const arrival = button.animate(
                    [{transform: 'translateX(-18px)', opacity: 0.45}, {transform: 'translateX(0)', opacity: 1}],
                    {duration: 700, easing: 'ease-out'},
                );
                arrival.finished.then(() => { button.dataset.campusMoving = 'false'; }).catch(() => {});
            }
            return;
        }
        if (!managerMarkerEl || !boulevardEl || typeof button.animate !== 'function') return;
        const managerRect = managerOriginRect || managerMarkerEl.getBoundingClientRect();
        const boulevardRect = boulevardEl.getBoundingClientRect();
        const destinationRect = button.getBoundingClientRect();
        const destinationX = destinationRect.left + (destinationRect.width / 2);
        const destinationY = destinationRect.top + (destinationRect.height / 2);
        const startX = managerRect.left + (managerRect.width / 2) - destinationX;
        const startY = managerRect.top + (managerRect.height / 2) - destinationY;
        const boulevardX = boulevardRect.left + (boulevardRect.width / 2) - destinationX;
        const boulevardY = boulevardRect.top + (boulevardRect.height / 2) - destinationY;
        button.animate(
            [
                {transform: `translate(${startX}px, ${startY}px)`, opacity: 0.35},
                {transform: `translate(${boulevardX}px, ${boulevardY}px)`, opacity: 0.8, offset: 0.55},
                {transform: 'translate(0px, 0px)', opacity: 1},
            ],
            {duration: 900, easing: 'ease-out'},
        );
    }

    function createCampusAgent(event, shouldAnimate, resident) {
        const destination = destinationByStatus[event.status] || 'department';
        const moving = shouldAnimate && !reducedMotion.matches;
        const button = document.createElement('button');
        button.type = 'button';
        button.className = `campus-agent is-${event.status}`;
        button.dataset.campusLiveAgent = '';
        button.dataset.campusAgentTrigger = '';
        button.setAttribute('data-campus-destination', destination);
        button.setAttribute('data-campus-moving', String(moving));
        // Public projection fields only; the 3D scene mirrors these buttons.
        button.dataset.campusAgentId = String(event.agent_id || '');
        button.dataset.campusDepartmentId = String(event.department_id || '');
        button.dataset.campusTaskId = String(event.task_id || '');
        button.dataset.campusStatus = String(event.status || '');
        button.dataset.campusProject = String(event.project || '');
        button.setAttribute('aria-label', `${event.project}, ${campusRoleName(event.role)}, ${statusLabels[event.status] || event.status}`);
        button.setAttribute('aria-controls', 'campus-agent-details');
        button.setAttribute('aria-expanded', 'false');

        const sprite = document.createElement('span');
        sprite.className = 'campus-agent-sprite';
        sprite.setAttribute('aria-hidden', 'true');
        if (resident) {
            for (const property of (
                ['--campus-sprite-x', '--campus-sprite-step-x', '--campus-sprite-y']
            )) {
                sprite.style.setProperty(property, resident.style.getPropertyValue(property));
            }
        }
        const name = document.createElement('strong');
        name.textContent = campusRoleName(event.role);
        const status = document.createElement('span');
        status.className = 'campus-agent-status';
        status.textContent = statusLabels[event.status] || '—';
        button.append(sprite, name, status);
        button.addEventListener('click', () => openCampusDetails(button, event));
        button.addEventListener('keydown', (keyEvent) => {
            if (
                !keyEvent.repeat
                && (keyEvent.key === 'Enter' || keyEvent.key === ' ' || keyEvent.key === 'Spacebar')
            ) {
                keyEvent.preventDefault();
                openCampusDetails(button, event);
            }
        });
        return button;
    }

    // Among live sessions a task has no figure to press, so every task line opens its own card. A task that
    // several projects share is still one line: it names them all and opens the one that matters most now.
    const TASK_PRECEDENCE = ['waiting', 'failed', 'testing', 'active', 'queued', 'done'];
    function renderCampusTaskButtons(events) {
        const tasks = new Map();
        events.forEach((event) => {
            if (!tasks.has(event.task_id) && tasks.size >= 3) return;
            tasks.set(event.task_id, [...(tasks.get(event.task_id) || []), event]);
        });
        taskLanesEl.replaceChildren(...Array.from(tasks, ([taskId, steps]) => {
            steps.sort((a, b) => TASK_PRECEDENCE.indexOf(a.status) - TASK_PRECEDENCE.indexOf(b.status));
            const button = document.createElement('button');
            button.type = 'button';
            button.className = 'campus-task-lane';
            button.dataset.campusTaskId = taskId;
            button.setAttribute('aria-controls', 'campus-agent-details');
            button.setAttribute('aria-expanded', 'false');
            const name = document.createElement('strong');
            name.textContent = taskId;
            const state = document.createElement('small');
            state.textContent = steps.map((step) => `${step.project} · ${statusLabels[step.status]}`).join(', ');
            button.append(name, state);
            button.addEventListener('click', () => openCampusDetails(button, steps[0]));
            return button;
        }));
        if (taskPanelEl) taskPanelEl.hidden = tasks.size === 0;
    }

    function renderCampusTaskLanes(events, asButtons = false) {
        if (!taskLanesEl) return;
        if (asButtons) {
            renderCampusTaskButtons(events);
            return;
        }
        const taskIds = [];
        events.forEach((event) => {
            if (taskIds.length < 3 && !taskIds.includes(event.task_id)) {
                taskIds.push(event.task_id);
                const lane = document.createElement('span');
                lane.className = 'campus-task-lane';
                lane.textContent = event.task_id;
                taskLanesEl.append(lane);
            }
        });
        if (taskPanelEl) taskPanelEl.hidden = taskIds.length === 0;
    }

    function renderCampusRoutes(events, newJourneySignatures) {
        if (!routeLayerEl) return;
        const route_status_precedence = ['testing', 'active', 'done', 'queued', 'waiting', 'failed'];
        const routedTasks = new Set();
        events.forEach((event) => {
            if (routedTasks.size >= 3 || routedTasks.has(event.task_id)) return;
            routedTasks.add(event.task_id);
            const routeEvent = route_status_precedence
                .map((status) => events.find((candidate) => (
                    candidate.task_id === event.task_id && candidate.status === status
                )))
                .find(Boolean) || event;
            const destination = destinationByStatus[routeEvent.status];
            const moving = !reducedMotion.matches
                && newJourneySignatures.has(journeySignature(routeEvent));
            const route = document.createElement('span');
            route.className = 'campus-route';
            route.setAttribute('data-campus-destination', destination);
            route.setAttribute('data-campus-moving', String(moving));
            route.setAttribute('data-campus-route-task-id', event.task_id);
            route.setAttribute('data-campus-route-status', routeEvent.status);
            route.style.setProperty('--campus-route-index', String(routedTasks.size - 1));
            routeLayerEl.append(route);
        });
    }

    function destinationForEvent(event) {
        const destination = destinationByStatus[event.status] || 'department';
        if (destination === 'test-lab' || destination === 'github-station') {
            return campus.querySelector(
                `[data-campus-waypoint="${destination}"] [data-campus-waypoint-agents]`,
            );
        }
        return campus.querySelector(
            `[data-department-id="${event.department_id}"] [data-campus-zone-agents]`,
        );
    }

    function nativeAgentStatus(agent) {
        if (typeof agent?.state === 'string' && Object.prototype.hasOwnProperty.call(statusLabels, agent.state)) {
            return agent.state;
        }
        return agent?.availability === 'uncertain' ? 'uncertain' : 'unavailable';
    }

    function nativeAgentEvent(agent) {
        const status = nativeAgentStatus(agent);
        return {
            task_id: agent.route_id,
            route_id: agent.route_id,
            agent_id: agent.agent_role,
            department_id: agent.department_id,
            department_label: nativeDepartmentLabels[agent.department_id] || agent.department_id,
            project: agent.project,
            role: agent.agent_role,
            status,
            updated_at: agent.state_at || 'нет подтверждённого события',
            next_step: agent.outcome_stage === 'turn_completed'
                ? 'Нативный ход завершён; результат проекта не подтверждён'
                : (status === 'running' ? 'Идёт подтверждённое исполнение' : 'Ожидается свежее подтверждение'),
            evidence_count: 0,
        };
    }

    function renderNativeAgents(agents, nativeRosterDeclared) {
        rosterEls.forEach((resident) => { resident.hidden = nativeRosterDeclared; });
        if (!nativeRosterDeclared) return;
        const liveRoutes = new Set();
        const managerOriginRect = managerMarkerEl?.getBoundingClientRect() || null;
        agents.forEach((agent) => {
            if (!agent || typeof agent.route_id !== 'string') return;
            const event = nativeAgentEvent(agent);
            const canMove = agent.state === 'running'
                && agent.availability === 'available'
                && agent.freshness === 'fresh';
            const signature = JSON.stringify([agent.route_id, agent.state_at, agent.state]);
            const shouldAnimate = canMove && !nativeJourneySignatures.has(signature);
            if (canMove) liveRoutes.add(signature);
            const destination = destinationForEvent(event);
            if (!destination) return;
            const resident = residentForEvent(event);
            const button = createCampusAgent(event, shouldAnimate, resident);
            button.dataset.campusRouteId = agent.route_id;
            button.dataset.campusOutcomeStage = agent.outcome_stage || '';
            destination.append(button);
            animateCampusJourney(button, shouldAnimate, managerOriginRect);
            if (agent.route_id === 'main-manager') setManagerPresence(event);
        });
        if (!agents.some((agent) => agent?.route_id === 'main-manager')) {
            setManagerPresence({status: 'unavailable'});
        }
        nativeJourneySignatures.clear();
        liveRoutes.forEach((signature) => nativeJourneySignatures.add(signature));
    }

    function renderDepartmentCampus(payload) {
        campusQueueUpdatedAt = typeof payload?.queue_updated_at === 'string'
            ? payload.queue_updated_at
            : null;
        const state = payload && typeof payload.state === 'string' ? payload.state : 'unavailable';
        const events = state === 'active' && Array.isArray(payload.events) ? payload.events : [];
        const nativeRosterDeclared = Array.isArray(payload?.agents);
        const nativeAgents = nativeRosterDeclared ? payload.agents : [];
        const nativeProjects = new Set(nativeAgents.map((agent) => agent?.project).filter(Boolean));
        const activityCounts = payload && typeof payload.activity_counts === 'object'
            ? payload.activity_counts
            : null;
        if (nativeRosterDeclared) {
            campus.dataset.campusNativeRoster = JSON.stringify(nativeAgents.flatMap((agent) => (
                agent
                && typeof agent.route_id === 'string'
                && typeof agent.project === 'string'
                    ? [{routeId: agent.route_id, project: agent.project}]
                    : []
            )));
        } else {
            delete campus.dataset.campusNativeRoster;
        }
        const nativeRunningDeclared = Number.isInteger(activityCounts?.running)
            && activityCounts.running >= 0
            && Number.isInteger(activityCounts?.enabled)
            && activityCounts.enabled > 0
            && activityCounts.enabled >= activityCounts.running
            && Number.isInteger(activityCounts?.unavailable)
            && activityCounts.unavailable >= 0
            && activityCounts.running + activityCounts.unavailable <= activityCounts.enabled;
        const nativeRunning = nativeRunningDeclared ? activityCounts.running : 0;
        const nativeCampusState = () => {
            if (!nativeRosterDeclared) return state;
            if (state === 'stale' || state === 'unavailable') return state;
            if (!nativeRunningDeclared) return 'unavailable';
            if (nativeRunning > 0) return 'active';
            if (
                activityCounts.enabled > 0
                && activityCounts.unavailable === activityCounts.enabled
            ) return 'unavailable';
            return 'inactive';
        };
        if (
            state === 'empty'
            || state === 'stale'
            || state === 'unavailable'
            || (state === 'active' && !events.length)
        ) {
            journeySignatures.clear();
        }
        clearCampusAgents();
        renderNativeAgents(nativeAgents, nativeRosterDeclared);
        if (state !== 'active' || !events.length) {
            setCampusState(
                nativeRosterDeclared
                    ? nativeCampusState()
                    : (state === 'active' ? 'empty' : state),
                0,
                nativeRunning,
                Number(payload?.omitted_task_count) || 0,
                activityCounts,
            );
            return;
        }
        const matchedEvents = [];
        events.forEach((event) => {
            if (!Object.prototype.hasOwnProperty.call(statusLabels, event?.status)) return;
            const folder = projectFolderForEvent(event);
            if (!folder) return;
            matchedEvents.push(event);
        });
        if (!matchedEvents.length) {
            journeySignatures.clear();
            setCampusState(
                nativeRosterDeclared ? nativeCampusState() : 'empty',
                0,
                nativeRunning,
                Number(payload?.omitted_task_count) || 0,
                activityCounts,
            );
            return;
        }
        if (!nativeAgents.some((agent) => agent?.route_id === 'main-manager')) {
            setManagerPresence(
                matchedEvents.find((event) => event.agent_id === 'COORDINATOR') || null,
            );
        }
        const newJourneySignatures = new Set();
        const managerOriginRect = managerMarkerEl?.getBoundingClientRect() || null;
        matchedEvents.forEach((event) => {
            const signature = journeySignature(event);
            const unseen = !journeySignatures.has(signature);
            if (unseen) journeySignatures.add(signature);
            if (unseen && movingStatuses.includes(event.status)) {
                newJourneySignatures.add(signature);
            }
        });
        renderCampusTaskLanes(matchedEvents);
        renderCampusRoutes(matchedEvents, newJourneySignatures);
        matchedEvents.forEach((event) => {
            const folder = projectFolderForEvent(event);
            if (!folder) return;
            activateCampusProjectFolder(folder, event);
            // A gate remains a folder/task overlay; the native route is the
            // single agent presence for this project.
            if (nativeProjects.has(event.project)) return;
            const destination = focusedDepartment
                ? folder.closest('.campus-zone')?.querySelector('[data-campus-zone-agents]')
                : destinationForEvent(event);
            if (!destination) return;
            const shouldAnimate = newJourneySignatures.has(journeySignature(event));
            const resident = residentForEvent(event);
            if (resident) resident.hidden = true;
            const button = createCampusAgent(event, shouldAnimate, resident);
            destination.append(button);
            animateCampusJourney(button, shouldAnimate, managerOriginRect);
        });
        const activeAgentCount = new Set(
            matchedEvents.map((event) => String(event.task_id || '')).filter(Boolean),
        ).size;
        setCampusState(
            nativeRosterDeclared ? nativeCampusState() : 'active',
            new Set(matchedEvents.map((event) => event.task_id)).size,
            nativeRosterDeclared ? nativeRunning : activeAgentCount,
            Number(payload.omitted_task_count) || 0,
            activityCounts,
        );
    }

    async function refreshDepartmentCampus(force = false) {
        if (document.hidden) return;
        if (refreshInFlight && !force) return;
        const generation = ++refreshGeneration;
        if (refreshController) refreshController.abort();
        const controller = new AbortController();
        refreshController = controller;
        refreshInFlight = true;
        // With live sessions on screen the figures keep walking until the new answer is here.
        if (campus.dataset.campusSessions !== 'true') {
            clearCampusAgents();
            setCampusState('loading', 0, 0, 0);
        }
        const current = () => generation === refreshGeneration && !document.hidden;
        // Either answer may say that the sign-in is over. From then on this round shows no session at all,
        // even one that has already come.
        let signedOut = false;
        // The sessions are drawn as soon as they answer, over the last known tasks of the departments.
        const sessionsRequest = fetchCampusSessions(controller.signal).then((answer) => {
            if (!current() || signedOut) return {kind: 'signin'};
            lastKind = answer.kind;
            if (answer.kind === 'guest' || answer.kind === 'signin') {
                keepCampusFocus(forgetCampusSessions);
                return answer;
            }
            const sessions = campusSessionsAfter(answer);
            lastKind = sessions.kind;
            if (sessions.payload || campus.dataset.campusSessions === 'true') keepCampusFocus(() => showCampus(lastOffice, sessions));
            return sessions;
        });
        const drawOffice = async (payload) => {
            lastOffice = payload;
            const live = campus.dataset.campusSessions === 'true';
            const known = signedOut ? {kind: 'signin'} : await Promise.race([
                sessionsRequest,
                new Promise((resolve) => { window.setTimeout(resolve, lastKind || live ? 0 : SESSION_GRACE_MS); }),
            ]);
            if (!current()) return;
            archiveAsked.forEach((state, route) => { if (state === 'granted') archiveAsked.delete(route); });
            redrawArchiveButtons();
            if (known) {
                keepCampusFocus(() => showCampus(payload, known));
                return;
            }
            // The sessions hang: the departments are drawn now, under the sessions already on screen or plainly.
            if (live && shownSessions) keepCampusFocus(() => renderSessionCampus(payload, shownSessions));
            else {
                keepCampusFocus(() => renderDepartmentCampus(payload));
                noteCampusSessions(lastKind);
            }
            const sessions = await sessionsRequest;
            if (!current() || sessions.payload) return;
            if (live) keepCampusFocus(() => showCampus(payload, sessions));
            else noteCampusSessions(sessions.kind);
        };
        const deadline = campusDeadline(controller.signal);
        try {
            const response = await fetch('/api/manager/departments', {
                cache: 'no-store',
                redirect: 'manual',
                signal: deadline.signal,
                headers: campusOwnerHeaders(),
            });
            if (response.type === 'opaqueredirect' && current()) {
                signedOut = true;
                keepCampusFocus(forgetCampusSessions);
            }
            if (!response.ok) throw new Error('unavailable');
            const payload = await response.json();
            if (!current()) return;
            renderCampusArchive(payload?.archive);
            await drawOffice(payload);
        } catch (_error) {
            if (!current()) return;
            await drawOffice({state: 'unavailable', events: []});
        } finally {
            deadline.clear();
            if (generation === refreshGeneration) {
                refreshInFlight = false;
                refreshController = null;
            }
        }
    }

    function startCampusRefresh() {
        if (intervalId || document.hidden) return;
        intervalId = window.setInterval(() => {
            if (!document.hidden) refreshDepartmentCampus();
        }, 15000);
    }

    function stopCampusRefresh() {
        if (!intervalId) return;
        window.clearInterval(intervalId);
        intervalId = null;
    }

    if (closeEl) closeEl.addEventListener('click', () => closeCampusDetails(true));
    campus.querySelector('[data-campus-session-close]')
        ?.addEventListener('click', () => closeCampusSession(true));
    if (projectDetailCloseEl) {
        projectDetailCloseEl.addEventListener('click', () => closeCampusProjectDetails(true));
    }
    if (refreshEl) refreshEl.addEventListener('click', () => refreshDepartmentCampus(true));
    archiveToggleEl?.addEventListener('click', () => (
        archiveEl?.hidden ? openCampusArchive() : closeCampusArchive(true)
    ));
    campus.querySelector('[data-campus-archive-close]')
        ?.addEventListener('click', () => closeCampusArchive(true));
    detailArchiveEl?.addEventListener('click', () => archiveFromCard(detailArchiveEl));
    projectArchiveEl?.addEventListener('click', () => archiveFromCard(projectArchiveEl));
    // The 3D department card's «В архив» uses these.
    campus.campusArchive = archiveCampusProject;
    campus.drawArchiveButton = drawArchiveButton;
    campus.forgetArchiveRefusals = () => archiveRefused.clear();
    campus.querySelectorAll('[data-campus-project-folder]').forEach((folder) => {
        folder.addEventListener('click', () => openCampusProjectDetails(folder));
        folder.addEventListener('keydown', (event) => {
            if (!event.repeat && (event.key === 'Enter' || event.key === ' ' || event.key === 'Spacebar')) {
                event.preventDefault();
                openCampusProjectDetails(folder);
            }
        });
    });
    campus.addEventListener('keydown', (event) => {
        if (event.key === 'Escape' && archiveEl && !archiveEl.hidden) {
            event.preventDefault();
            closeCampusArchive(true);
            return;
        }
        if (event.key === 'Escape' && sessionDetailEl && !sessionDetailEl.hidden) {
            event.preventDefault();
            closeCampusSession(true);
            return;
        }
        if (event.key === 'Escape' && projectDetailEl && !projectDetailEl.hidden) {
            event.preventDefault();
            closeCampusProjectDetails(false);
            if (lastTrigger?.isConnected) lastTrigger.focus();
            return;
        }
        if (event.key === 'Escape' && detailEl && !detailEl.hidden) {
            event.preventDefault();
            closeCampusDetails(true);
        }
    });
    document.addEventListener('visibilitychange', () => {
        if (document.hidden) {
            refreshGeneration += 1;
            if (refreshController) refreshController.abort();
            refreshController = null;
            refreshInFlight = false;
            stopCampusRefresh();
            return;
        }
        if (!document.hidden) {
            refreshDepartmentCampus(true);
            startCampusRefresh();
        }
    });
    window.addEventListener('resize', notifyCampusContentHeight);
    window.addEventListener('resize', placeCampusSession);
    if (!document.hidden) {
        refreshDepartmentCampus();
        startCampusRefresh();
    }
})();
// ── End Department Campus ──

// ── Campus 3D Scene ──
// Read-only 3D mirror of the Department Campus. The semantic 2D campus stays
// the single source of truth: this block never fetches events itself, it only
// reads the public state the campus has already rendered. Characters walk only
// for verified active/testing journeys; idle, stale and unavailable states keep
// everyone at their own desk and stop the frame loop.
(function initCampus3dScene() {
    const campus = document.getElementById('department-campus');
    if (!campus || campus.dataset.campus3dBound === 'true') return;
    campus.dataset.campus3dBound = 'true';
    const stage = campus.querySelector('[data-campus-3d]');
    const labelsEl = campus.querySelector('[data-campus-3d-labels]');
    const focusEl = campus.querySelector('[data-campus-3d-focus]');
    const map = campus.querySelector('.campus-map');
    const toggle = campus.querySelector('[data-campus-view-toggle]');
    if (!stage || !labelsEl || !focusEl || !map || !toggle) return;
    // The focused single-department iframe keeps its 2D room crops.
    if (new URLSearchParams(window.location.search).get('view') === 'department') return;

    const VIEW_KEY = 'command-center.campus.view';
    const THREE_URL = new URL('/dashboard-assets/three.module.min.js', window.location.href).href;
    const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)');

    function webglSupported() {
        if (typeof window.WebGLRenderingContext === 'undefined') return false;
        try {
            const probe = document.createElement('canvas');
            const context = probe.getContext('webgl2') || probe.getContext('webgl');
            context?.getExtension('WEBGL_lose_context')?.loseContext();
            return Boolean(context);
        } catch (_error) {
            return false;
        }
    }
    if (!webglSupported()) return;

    function readViewPreference() {
        try {
            return window.localStorage.getItem(VIEW_KEY);
        } catch (_error) {
            return null;
        }
    }

    function writeViewPreference(view) {
        try {
            window.localStorage.setItem(VIEW_KEY, view);
        } catch (_error) {
            // Storage can be unavailable; the view then resets on reload.
        }
    }

    function postContentHeight() {
        if (window.parent === window) return;
        window.queueMicrotask(() => {
            const height = Math.ceil(campus.getBoundingClientRect().height);
            if (!Number.isFinite(height) || height <= 0) return;
            window.parent.postMessage({type: 'pixelAgentsContentHeight', height}, '*');
        });
    }

    let scene3d = null;
    let scenePromise = null;
    let active = false;

    function applyView(want3d) {
        active = Boolean(want3d && scene3d);
        campus.classList.toggle('is-3d-view', active);
        stage.hidden = !active;
        toggle.setAttribute('aria-pressed', String(active));
        toggle.textContent = active ? '2D' : '3D';
        toggle.setAttribute('aria-label', active ? 'Плоский план кампуса' : 'Объёмный 3D-вид кампуса');
        if (active) {
            scene3d.resize();
            scene3d.sync();
        } else {
            focusEl.hidden = true;
        }
        campus.campusPlaceSession?.();
        postContentHeight();
    }

    function loadScene() {
        if (!scenePromise) {
            stage.setAttribute('data-campus-3d-state', 'loading');
            scenePromise = import(THREE_URL)
                .then((THREE) => {
                    stage.hidden = false;
                    scene3d = createCampusScene(THREE);
                    stage.setAttribute('data-campus-3d-state', 'ready');
                    return scene3d;
                })
                .catch(() => {
                    stage.hidden = true;
                    stage.setAttribute('data-campus-3d-state', 'unavailable');
                    toggle.hidden = true;
                    return null;
                });
        }
        return scenePromise;
    }

    async function show3d(persist) {
        const ready = await loadScene();
        applyView(Boolean(ready));
        if (persist && ready) writeViewPreference('3d');
    }

    toggle.hidden = false;
    toggle.addEventListener('click', () => {
        if (active) {
            applyView(false);
            writeViewPreference('2d');
            return;
        }
        show3d(true);
    });
    if (readViewPreference() !== '2d') show3d(false);

    function createCampusScene(THREE) {
        const STATUS_GLYPHS = {
            queued: '…', active: '▶', testing: '◎', waiting: '‖', done: '✓', failed: '✕',
        };
        const STATUS_COLORS = {
            queued: 0x9e9aa0, active: 0xe6a23c, testing: 0x6fa8dc,
            waiting: 0xc792ea, done: 0x5fae74, failed: 0xe06c5a,
        };
        const ROUTE_PRECEDENCE = ['testing', 'active', 'done', 'queued', 'waiting', 'failed'];
        const WALK_SPEED = 4.6;
        const MEETING_SECONDS = 1.4;
        const CHEER_SECONDS = 2;
        const LOOKS = {
            COORDINATOR: {shirt: '#e6a23c', pants: '#3a2c22', skin: '#e9bf98', hair: '#3b2a20'},
            RESEARCHER: {shirt: '#905553', pants: '#2b2b38', skin: '#f1cdb0', hair: '#592c23'},
            BUILDER: {shirt: '#4f7cc2', pants: '#26262e', skin: '#f0c9a4', hair: '#d7b46a'},
            DESIGNER: {shirt: '#4e7a5a', pants: '#2d2a26', skin: '#c99068', hair: '#2a2a2a'},
            INFRASTRUCTURE: {shirt: '#7c838e', pants: '#22252b', skin: '#e3b693', hair: '#e8e6e1'},
            VAULT: {shirt: '#8a6bb0', pants: '#26242c', skin: '#8d5a3b', hair: '#1f1a17'},
            ANALYST: {shirt: '#3f9a8f', pants: '#24282a', skin: '#6f4630', hair: '#151515'},
            // Live sessions: the shirt says whose session it is.
            CLAUDE: {shirt: '#b96547', pants: '#293344', skin: '#f0c9a4', hair: '#5a3b27'},
            CODEX: {shirt: '#365e97', pants: '#222736', skin: '#e9bf98', hair: '#2a2a2a'},
        };
        const ROOMS = {
            sales: {x: -8.25, z: -6, w: 6.5, d: 6.5},
            development: {x: -0.5, z: -6, w: 8, d: 6.5},
            design: {x: 7.75, z: -6, w: 6.5, d: 6.5},
            hq: {x: -11, z: 6, w: 6, d: 6.5},
            infrastructure: {x: -4.25, z: 6, w: 6.5, d: 6.5},
            internal: {x: 2.75, z: 6, w: 6.5, d: 6.5},
            finance: {x: 9.5, z: 6, w: 6, d: 6.5},
        };
        Object.entries(ROOMS).forEach(([id, room]) => {
            room.id = id;
            room.top = room.z < 0;
            room.farZ = room.z - room.d / 2;
            room.nearZ = room.z + room.d / 2;
            room.doorZ = room.top ? room.nearZ : room.farZ;
            room.doorInner = new THREE.Vector3(room.x, 0, room.top ? room.doorZ - 0.9 : room.doorZ + 0.9);
            room.doorOuter = new THREE.Vector3(room.x, 0, room.top ? -1.5 : 1.5);
            room.aisleZ = room.farZ + 2.3;
        });
        const WAYPOINTS = {
            'test-lab': {x: 2.6, z: 0, color: 0x6fa8dc, label: 'Проверка'},
            'github-station': {x: 10.4, z: 0, color: 0x5fae74, label: 'Готово'},
        };

        const renderer = new THREE.WebGLRenderer({antialias: true, powerPreference: 'low-power'});
        renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
        renderer.setClearColor(0xd3dfed, 1);
        renderer.shadowMap.enabled = true;
        renderer.shadowMap.type = THREE.PCFSoftShadowMap;
        renderer.outputColorSpace = THREE.SRGBColorSpace;
        renderer.domElement.className = 'campus-3d-canvas';
        renderer.domElement.setAttribute('aria-hidden', 'true');
        stage.prepend(renderer.domElement);

        const scene = new THREE.Scene();
        scene.fog = new THREE.Fog(0xd3dfed, 46, 90);
        const camera = new THREE.PerspectiveCamera(30, 16 / 9, 0.5, 200);
        const lookTarget = new THREE.Vector3(-0.8, 0, 0);
        const defaultView = {azimuth: -0.14, elevation: 0.76};
        const view = {...defaultView};

        scene.add(new THREE.HemisphereLight(0xf1f6ff, 0xc0c9e2, 1.48));
        const sun = new THREE.DirectionalLight(0xffeed9, 1.93);
        sun.position.set(-12, 21, 6);
        sun.castShadow = true;
        sun.shadow.mapSize.set(2048, 2048);
        Object.assign(sun.shadow.camera, {left: -19, right: 19, top: 14, bottom: -14, near: 2, far: 70});
        sun.shadow.bias = -0.0006;
        sun.shadow.normalBias = 0.02;
        scene.add(sun);

        const materials = new Map();
        function material(color, options = {}) {
            const key = JSON.stringify([color, options]);
            if (!materials.has(key)) {
                materials.set(key, new THREE.MeshStandardMaterial({
                    color, roughness: 0.82, metalness: 0.04, flatShading: true, ...options,
                }));
            }
            return materials.get(key);
        }

        function box(parent, w, h, d, color, x, y, z, options) {
            const mesh = new THREE.Mesh(new THREE.BoxGeometry(w, h, d), material(color, options));
            mesh.position.set(x, y + h / 2, z);
            mesh.castShadow = true;
            mesh.receiveShadow = true;
            parent.add(mesh);
            return mesh;
        }

        function canvasTexture(size, draw, repeatX, repeatY, height = size) {
            const canvas = document.createElement('canvas');
            canvas.width = size;
            canvas.height = height;
            draw(canvas.getContext('2d'), size);
            const texture = new THREE.CanvasTexture(canvas);
            texture.wrapS = THREE.RepeatWrapping;
            texture.wrapT = THREE.RepeatWrapping;
            texture.repeat.set(repeatX, repeatY);
            texture.colorSpace = THREE.SRGBColorSpace;
            texture.anisotropy = 4;
            return texture;
        }

        // A cutaway office. Repeated architectural elements share one draw per finish and shape.
        // Desks with clickable folders and moving figures remain independent.
        const pickRoots = [];
        const graphite = '#233143';
        const oak = '#d7aa7b';
        const blue = '#2853ed';
        const paper = '#f5f6f7';
        const light = material('#fff8e4', {emissive: '#ffebc1', emissiveIntensity: 0.75});
        const reflections = canvasTexture(128, (ctx, size) => {
            const gradient = ctx.createLinearGradient(0, 0, size, size / 2);
            for (const [at, color] of [[0, '#95b3cf'], [0.26, '#dff7ff'], [0.28, '#fff'], [0.38, '#fff'],
                [0.4, '#a3c6d9'], [0.72, '#efffff'], [0.78, '#85a7b9'], [1, '#a8c9dd']]) gradient.addColorStop(at, color);
            ctx.fillStyle = gradient;
            ctx.fillRect(0, 0, size, size);
        }, 1, 1);
        const glazing = new THREE.MeshBasicMaterial({map: reflections, transparent: true, opacity: 0.21, depthWrite: false});
        // A padded box with a soft welt around the edge, shared by every upholstered piece.
        function cushionGeometry() {
            const geometry = new THREE.BoxGeometry(1, 1, 1, 6, 6, 6);
            const vertices = geometry.attributes.position;
            const point = new THREE.Vector3();
            const core = new THREE.Vector3();
            for (let i = 0; i < vertices.count; i++) {
                point.fromBufferAttribute(vertices, i);
                core.copy(point).clampScalar(-0.31, 0.31);
                point.sub(core).setLength(0.19).add(core);
                vertices.setXYZ(i, point.x, point.y, point.z);
            }
            geometry.computeVertexNormals();
            return geometry;
        }
        const shapes = {
            cushion: cushionGeometry(),
            block: new THREE.BoxGeometry(1, 1, 1),
            round: new THREE.CylinderGeometry(0.5, 0.5, 1, 24),
            leaf: new THREE.SphereGeometry(0.5, 8, 6),
        };
        const batches = new Map();
        function fixture(shape, finish, x, y, z, w, h, d, tilt = 0, yaw = 0) {
            const surface = finish.isMaterial ? finish : material(finish);
            const key = shape + surface.uuid;
            if (!batches.has(key)) batches.set(key, {shape, surface, matrices: []});
            const rotation = new THREE.Quaternion().setFromEuler(new THREE.Euler(0, yaw, tilt, 'YXZ'));
            batches.get(key).matrices.push(new THREE.Matrix4().compose(
                new THREE.Vector3(x, y + h / 2, z), rotation, new THREE.Vector3(w, h, d)));
        }
        const cushion = (color, ...args) => fixture('cushion', material(color, {flatShading: false}), ...args);
        const slab = (...args) => fixture('block', ...args);
        const drum = (finish, x, y, z, size, h) => fixture('round', finish, x, y, z, size, h, size);
        function assembleOffice() {
            batches.forEach(({shape, surface, matrices}) => {
                const mesh = new THREE.InstancedMesh(shapes[shape], surface, matrices.length);
                matrices.forEach((matrix, i) => mesh.setMatrixAt(i, matrix));
                mesh.castShadow = !surface.transparent && surface !== light;
                mesh.receiveShadow = !surface.transparent;
                scene.add(mesh);
            });
            batches.clear();
        }

        // Stable grain across refreshes. The office uses no external textures.
        let grain = 17;
        function noise() {
            grain = (grain * 16807) % 2147483647;
            return grain / 2147483647;
        }
        // Contact shadows stay soft even on devices without screen-space effects.
        const shade = canvasTexture(128, (ctx) => {
            const soft = ctx.createRadialGradient(64, 64, 0, 64, 64, 64);
            soft.addColorStop(0, '#17203585');
            soft.addColorStop(0.52, '#17203540');
            soft.addColorStop(1, '#17203500');
            ctx.fillStyle = soft;
            ctx.fillRect(0, 0, 128, 128);
        }, 1, 1);
        shapes.shadow = new THREE.PlaneGeometry(1, 1).rotateX(-Math.PI / 2);
        const contact = new THREE.MeshBasicMaterial({map: shade, transparent: true, depthWrite: false});
        function shadow(x, z, width, depth, y = 0.125) {
            fixture('shadow', contact, x, y - 0.5, z, width, 1, depth);
        }
        const timber = canvasTexture(512, (ctx, size) => {
            for (let i = 0; i < 12; i++) {
                const x = size * i / 12;
                ctx.fillStyle = ['#cfa881', '#dabb97', '#d4af87', '#e0bf98'][i % 4];
                ctx.fillRect(x, 0, 44, size);
                ctx.fillStyle = '#79522e26';
                ctx.fillRect(x, 0, 1.8, size);
                ctx.fillRect(x, noise() * size, 42, 2);
                for (let n = 0; n < 60; n++) ctx.fillRect(x + noise() * 40, noise() * size, 0.55, noise() * 120);
            }
            // Daylight through the window mullions, soft falloff by the walls.
            const daylight = ctx.createLinearGradient(0, 0, 0, size);
            daylight.addColorStop(0, '#fff2cd8a');
            daylight.addColorStop(1, '#fff0cc00');
            ctx.fillStyle = daylight;
            for (let i = -1; i < 4; i++) {
                const x = i * 165;
                ctx.beginPath();
                ctx.moveTo(x, 0);
                ctx.lineTo(x + 150, 0);
                ctx.lineTo(x + 325, size);
                ctx.lineTo(x + 175, size);
                ctx.fill();
            }
            for (let edge = 0; edge < 4; edge++) {
                const fade = ctx.createLinearGradient(0, 0, 0, 86);
                fade.addColorStop(0, '#341f1696');
                fade.addColorStop(0.28, '#40261436');
                fade.addColorStop(1, '#301c1200');
                ctx.fillStyle = fade;
                ctx.fillRect(0, 0, size, 86);
                ctx.translate(size, 0);
                ctx.rotate(Math.PI / 2);
            }
        }, 1, 1);
        const stone = canvasTexture(256, (ctx, size) => {
            ctx.fillStyle = '#b6bfca';
            ctx.fillRect(0, 0, size, size);
            ctx.fillStyle = '#e5e8e9';
            ctx.fillRect(1, 1, 254, 254);
            ctx.fillStyle = '#78829230';
            for (let i = 0; i < 2400; i++) ctx.fillRect(noise() * size, noise() * size, 2, 1);
        }, 18, 12);
        const ground = new THREE.Mesh(new THREE.PlaneGeometry(120, 120), material('#dce5f4'));
        ground.rotation.x = -Math.PI / 2;
        ground.position.y = -0.75;
        ground.receiveShadow = true;
        scene.add(ground);
        slab(graphite, -0.75, -0.67, 0, 29.8, 0.56, 19.65);
        slab(light, -0.75, -0.23, 0, 29.83, 0.05, 19.68);
        slab(new THREE.MeshStandardMaterial({map: stone}), -0.75, -0.11, 0, 29.9, 0.18, 19.75);
        for (const z of [-2.46, 2.46]) {
            slab(graphite, -0.75, 0.07, z, 29.75, 0.012, 0.025);
            slab('#abb5c2', -0.75, 0.07, z * 0.95, 29.75, 0.012, 0.035);
        }

        // LED artwork in the atrium. A second composition runs across the short axis on phones.
        function graphic(w, h, x, y, z, draw, floor = false) {
            const map = canvasTexture(1024, draw, 1, 1, floor && w > 2 * h ? 256 : 1024);
            map.anisotropy = 8;
            const mesh = new THREE.Mesh(new THREE.PlaneGeometry(w, h), new THREE.MeshBasicMaterial({map}));
            mesh.position.set(x, y, z);
            if (floor) mesh.rotation.x = -Math.PI / 2;
            scene.add(mesh);
            return mesh;
        }
        function ribbon(ctx, w, h) {
            ctx.fillStyle = '#10152b';
            ctx.fillRect(0, 0, w, h);
            for (let i = 0; i < 95; i++) {
                const t = i / 95;
                ctx.lineWidth = 2.5;
                ctx.strokeStyle = 'hsl(' + (195 + 65 * t) + ' 98% ' + (68 - 28 * t) + '%)';
                ctx.beginPath();
                ctx.moveTo(-20, h * (0.25 + 0.8 * t));
                ctx.bezierCurveTo(w * 0.35, -h * t, w * 0.65, h * (2 - t), w + 20, h * (0.55 - 0.8 * t));
                ctx.stroke();
            }
        }
        const motto = graphic(10.3, 2.2, -4.65, 0.094, -0.55, (ctx) => {
            ribbon(ctx, 1024, 256);
            ctx.fillStyle = '#0b132c73';
            ctx.fillRect(0, 0, 1024, 256);
            ctx.font = '900 132px Arial, sans-serif';
            ctx.textAlign = 'center';
            ctx.fillStyle = '#ffffff';
            ctx.fillText('DELIVER WOW', 512, 172, 912);
        }, true);
        const portraitMotto = graphic(4.5, 4.3, -4.65, 0.094, 0, (ctx) => {
            ctx.translate(0, 1024);
            ctx.rotate(-Math.PI / 2);
            ribbon(ctx, 1024, 1024);
            ctx.fillStyle = '#0b132c66';
            ctx.fillRect(0, 0, 1024, 1024);
            ctx.textAlign = 'center';
            ctx.fillStyle = '#fff';
            ctx.font = '900 202px Arial, sans-serif';
            ctx.fillText('DELIVER', 512, 452, 900);
            ctx.font = '900 300px Arial, sans-serif';
            ctx.fillText('WOW', 512, 702, 910);
        }, true);

        function plant(x, z, size = 1, y = 0.12) {
            shadow(x, z, size * 1.35, size * 1.35, y + 0.006);
            drum('#f5f2e9', x, y, z, size * 0.68, size * 0.65);
            drum('#372b26', x, y + size * 0.65, z, size * 0.59, 0.025);
            for (let i = 0; i < 11; i++) {
                const angle = 2.4 * i;
                const r = (0.13 + i * 0.026) * size;
                fixture('leaf', ['#13604a', '#398553', '#65a552', '#1d7053'][i % 4],
                    x + Math.cos(angle) * r, y + 0.55 * size, z - Math.sin(angle) * r,
                    0.24 * size, (1.39 - i * 0.085) * size, 0.37 * size, -0.23 - i * 0.088, angle);
            }
        }
        function lounge(x, z, finish) {
            shadow(x, z, 3.9, 2.4);
            shadow(x, z + 1.23, 1.8, 1.4);
            cushion(finish, x, 0.15, z, 2.45, 0.28, 1.05);
            for (const offset of [-0.52, 0.52]) {
                cushion(finish, x + offset, 0.42, z + 0.06, 1.02, 0.21, 0.9);
            }
            cushion(finish, x, 0.39, z - 0.42, 2.45, 0.75, 0.28);
            for (const side of [-1, 1]) {
                cushion(finish, x + side * 1.12, 0.54, z, 0.21, 0.28, 1.05);
                cushion(side < 0 ? '#dda26e' : '#f2eee6', x + side * 0.8, 0.62, z - 0.15, 0.44, 0.42, 0.18, side * 0.25);
            }
            drum(graphite, x, 0.12, z + 1.23, 0.33, 0.47);
            drum(paper, x, 0.59, z + 1.23, 1.08, 0.09);
            slab(blue, x + 0.11, 0.68, z + 1.2, 0.34, 0.04, 0.45, 0, 0.25);
            drum(oak, x - 0.22, 0.68, z + 1.1, 0.17, 0.19);
        }
        // Panoramic arched glazing and a layered riverside skyline.
        function skyline(ctx, size) {
            const sky = ctx.createLinearGradient(0, 0, 0, size);
            sky.addColorStop(0, '#98c4f6');
            sky.addColorStop(0.53, '#edf6ff');
            sky.addColorStop(1, '#91beda');
            ctx.fillStyle = sky;
            ctx.fillRect(0, 0, size, size);
            for (let layer = 0; layer < 3; layer++) {
                for (let x = 0; x < size;) {
                    const w = 36 + noise() * 128;
                    const top = 170 + layer * 200 + noise() * 340;
                    ctx.fillStyle = ['#c5d8e8', '#95b3d2', '#6686a4'][layer];
                    ctx.fillRect(x, top, w, size);
                    ctx.fillStyle = '#ffffff65';
                    ctx.fillRect(x, top, w * 0.24, size);
                    for (let k = top + 20; k < size; k += 25) ctx.fillRect(x + 4, k, w - 9, 7);
                    x += w + 2;
                }
            }
        }
        function windowBay(x, z, width) {
            const radius = width / 2;
            slab(graphite, x - radius, 0.12, z, 0.09, 2.03, 0.17);
            slab(graphite, x, 0.12, z, 0.046, 2.03 + radius, 0.09);
            const arch = new THREE.Mesh(new THREE.TorusGeometry(radius, 0.065, 6, 24, Math.PI), material(graphite));
            arch.position.set(x, 2.15, z);
            scene.add(arch);
        }
        function buildRoom(room) {
            const left = room.x - room.w / 2;
            const right = room.x + room.w / 2;
            const floor = new THREE.Mesh(new THREE.BoxGeometry(room.w, 0.05, room.d),
                new THREE.MeshStandardMaterial({map: timber, roughness: 0.84}));
            floor.position.set(room.x, 0.095, room.z);
            floor.receiveShadow = true;
            scene.add(floor);
            if (room.top) {
                graphic(room.w, 3.25, room.x, 1.745, room.farZ - 0.11, skyline);
                for (let i = 0; i < 3; i++) windowBay(left + room.w * (i + 0.5) / 3, room.farZ, room.w / 3);
                slab(graphite, right, 0.12, room.farZ, 0.09, 2.03, 0.17);
                slab(graphite, room.x, 0.12, room.farZ, room.w, 0.21, 0.28);
                slab(graphite, room.x, 3.46, room.farZ, room.w, 0.12, 0.18);
                slab(light, room.x, 0.34, room.farZ + 0.13, room.w, 0.055, 0.06);
            } else {
                slab(graphite, room.x, 0.12, room.nearZ, room.w, 0.24, 0.18);
                slab(oak, room.x, 0.35, room.nearZ, room.w, 0.08, 0.23);
            }
            for (const x of [left, right]) {
                slab(graphite, x, 0.12, room.z, 0.1, 0.13, room.d);
                slab(glazing, x, 0.25, room.z, 0.045, 1.24, room.d);
                slab(graphite, x, 1.49, room.z, 0.07, 0.055, room.d);
                for (const z of [room.farZ, room.z, room.nearZ]) slab(graphite, x, 0.12, z, 0.07, 1.42, 0.07);
            }
            const wing = (room.w - 2.15) / 2;
            for (const x of [left + wing / 2, right - wing / 2]) {
                slab(graphite, x, 0.12, room.doorZ, wing, 0.15, 0.13);
                slab(glazing, x, 0.27, room.doorZ, wing, 0.72, 0.05);
                slab(graphite, x, 0.99, room.doorZ, wing, 0.05, 0.08);
                slab(light, x, 0.27, room.doorZ + 0.05, wing, 0.035, 0.035);
            }
            plant(left + 0.52, room.nearZ - 0.59, 0.83);
            plant(right - 0.55, room.farZ + 0.58, 1.12);
            if (!room.top) {
                // Storage with brass pulls, books and a trailing plant on the low side of the cutaway.
                const shelf = room.x;
                const z = room.nearZ - 0.37;
                shadow(shelf, z, 3.8, 1.3);
                slab(graphite, shelf, 0.12, z, 2.48, 0.58, 0.62);
                slab(oak, shelf, 0.7, z, 2.56, 0.075, 0.69);
                for (let n = -1; n <= 1; n++) {
                    slab('#b58962', shelf + n * 0.81, 0.18, z + 0.32, 0.77, 0.47, 0.04);
                    slab('#f5cb89', shelf + n * 0.81, 0.52, z + 0.35, 0.22, 0.035, 0.05);
                }
                plant(shelf + 0.86, z, 0.5, 0.78);
                [paper, blue, '#d77955'].forEach((color, i) => slab(color, shelf - 0.63, 0.78 + i * 0.07, z, 0.62, 0.07, 0.43, 0, i * 0.1));
            }
            const group = new THREE.Group();
            scene.add(group);
            buildRoomProps(group, room);
        }

        const weave = canvasTexture(128, (ctx, size) => {
            ctx.fillStyle = '#f9f9f9';
            ctx.fillRect(0, 0, size, size);
            for (let i = 0; i < 5200; i++) {
                ctx.fillStyle = i % 2 ? '#20202839' : '#ffffffa0';
                ctx.fillRect(noise() * size, noise() * size, 3, 1);
            }
        }, 3, 3);
        function buildRoomProps(group, room) {
            const left = room.x - room.w / 2;
            const right = room.x + room.w / 2;
            const midZ = room.z + 0.6;
            // Flat woven runners keep the middle of the work bays free for the walking routes.
            const rugs = {infrastructure: '#647e9c', internal: '#839e91', finance: '#aca28e'};
            if (rugs[room.id]) {
                const x = room.x + (room.id === 'internal' ? -0.5 : 0.5);
                const z = room.z + 0.63;
                slab(new THREE.MeshStandardMaterial({map: weave, color: rugs[room.id]}), x, 0.121, z, 3.54, 0.01, 2.86);
                for (const side of [-1, 1]) {
                    for (let i = 0; i < 3; i++) slab('#eff2e7', x + side * (1.58 - i * 0.09), 0.132, z, 0.033, 0.005, 2.86);
                }
            }
            if (room.id === 'hq') {
                const x = room.x + 1.28;
                const z = midZ + 0.34;
                drum('#60758d', x, 0.126, z, 2.92, 0.017);
                drum('#c7d6de', x, 0.144, z, 2.76, 0.012);
                drum(graphite, x, 0.16, z, 0.54, 0.58);
                drum(paper, x, 0.74, z, 1.58, 0.1);
                plant(x, z, 0.34, 0.84);
                for (const side of [-1, 1]) {
                    drum(blue, x + side * 0.91, 0.16, z + 0.64, 0.76, 0.48);
                    drum('#6382ed', x + side * 0.91, 0.64, z + 0.64, 0.78, 0.08);
                }
            } else if (room.id === 'sales') {
                cushion('#335b84', left + 0.44, 0.12, midZ, 0.67, 0.45, 1.93);
                cushion('#335b84', left + 0.21, 0.52, midZ, 0.18, 0.42, 1.93);
                box(group, 0.5, 1.5, 1.6, oak, right - 0.4, 0.12, midZ - 0.2);
            } else if (room.id === 'development') {
                slab(graphite, room.x, 1.31, room.farZ + 0.13, 4.65, 1.82, 0.12);
                graphic(4.46, 1.66, room.x, 2.22, room.farZ + 0.2, (ctx, size) => ribbon(ctx, size, size));
            } else if (room.id === 'design') {
                slab(oak, right - 0.8, 0.12, midZ, 0.08, 1.4, 0.08);
                box(group, 1.1, 0.8, 0.06, '#f2f0ea', right - 0.8, 0.75, midZ + 0.06);
                ['#e6a23c', '#556b94', '#d9708f', '#6fa8dc'].forEach((color, index) => {
                    box(group, 0.2, 0.2, 0.02, color, right - 1.1 + (index % 2) * 0.55, 0.85 + Math.floor(index / 2) * 0.3, midZ + 0.1);
                });
                drum(blue, left + 0.62, 0.12, midZ + 0.51, 0.86, 0.46);
                drum('#ffc460', left + 0.59, 0.12, midZ - 0.4, 0.68, 0.36);
            } else if (room.id === 'infrastructure') {
                [0, 1, 2].forEach((index) => {
                    const z = room.z - 0.4 + index * 0.75;
                    box(group, 0.6, 1.6, 0.6, '#1f2126', left + 0.55, 0.12, z);
                    [0, 1, 2, 3].forEach((row) => {
                        box(group, 0.04, 0.05, 0.4, '#6fd39a', left + 0.87, 0.4 + row * 0.32, z, {
                            emissive: '#3fbf7f', emissiveIntensity: 1.1,
                        }).castShadow = false;
                    });
                });
            } else if (room.id === 'internal') {
                [-0.9, 0.9].forEach((offset) => {
                    box(group, 0.5, 1.6, 1.3, oak, right - 0.4, 0.12, room.z + 0.4 + offset);
                    ['#e6a23c', '#556b94', '#8a6bb0', '#d9708f'].forEach((color, index) => {
                        box(group, 0.06, 0.28, 1.1, color, right - 0.68, 0.3 + index * 0.34, room.z + 0.4 + offset);
                    });
                });
            } else if (room.id === 'finance') {
                const safe = box(group, 0.9, 0.95, 0.8, '#4a4d55', left + 0.75, 0.12, midZ, {metalness: 0.45, roughness: 0.5});
                const dial = new THREE.Mesh(new THREE.CylinderGeometry(0.14, 0.14, 0.06, 12), material('#c9a45c', {metalness: 0.6, roughness: 0.4}));
                dial.rotation.x = Math.PI / 2;
                dial.position.set(left + 0.75, 0.62, midZ + 0.42);
                group.add(dial);
                safe.userData.campusSafe = true;
                // Owner-permission threshold: a restrained amber frame inside the room.
                const frame = material('#e6a23c', {emissive: '#e6a23c', emissiveIntensity: 0.35});
                const inset = 0.35;
                const fw = room.w - inset * 2;
                const fd = room.d - inset * 2;
                [[fw, 0.05, room.x, room.farZ + inset], [fw, 0.05, room.x, room.nearZ - inset]].forEach(([w, d, x, z]) => {
                    const strip = new THREE.Mesh(new THREE.BoxGeometry(w, 0.02, d), frame);
                    strip.position.set(x, 0.135, z);
                    group.add(strip);
                });
                [room.x - fw / 2, room.x + fw / 2].forEach((x) => {
                    const strip = new THREE.Mesh(new THREE.BoxGeometry(0.05, 0.02, fd), frame);
                    strip.position.set(x, 0.135, room.z);
                    group.add(strip);
                });
            }
        }

        Object.values(ROOMS).forEach(buildRoom);
        for (const x of [-4.75, 3.75]) {
            for (let i = -1; i <= 1; i++) slab(oak, x + i * 0.17, 0.09, -9.25, 0.13, 3.43, 0.21);
            plant(x, -8.67, 0.75);
        }

        // ── Shared waypoints ──
        Object.entries(WAYPOINTS).forEach(([id, waypoint]) => {
            const pad = new THREE.Mesh(new THREE.CylinderGeometry(1.25, 1.35, 0.1, 24), material('#e0e5f1'));
            pad.position.set(waypoint.x, 0.11, waypoint.z);
            pad.receiveShadow = true;
            scene.add(pad);
            const ring = new THREE.Mesh(
                new THREE.TorusGeometry(1.15, 0.045, 6, 40),
                material(waypoint.color, {emissive: waypoint.color, emissiveIntensity: 0.7}),
            );
            ring.rotation.x = Math.PI / 2;
            ring.position.set(waypoint.x, 0.18, waypoint.z);
            scene.add(ring);
            box(scene, 0.5, 0.75, 0.35, graphite, waypoint.x, 0.16, waypoint.z - 0.85);
            box(scene, 0.42, 0.26, 0.04, '#111', waypoint.x, 0.62, waypoint.z - 0.66, {
                emissive: waypoint.color, emissiveIntensity: 0.5,
            });
            waypoint.id = id;
        });

        // ── Desks and project folders (mirrors the 2D project buttons) ──
        const folderViews = [];
        const roomFolders = {};
        campus.querySelectorAll('[data-campus-project-folder]').forEach((el) => {
            const department = el.dataset.campusProjectDepartment;
            if (!ROOMS[department]) return;
            (roomFolders[department] ||= []).push(el);
        });

        function deskSlots(room, count) {
            const slots = [];
            const usable = room.w - 1.2;
            if (room.top) {
                for (let index = 0; index < count; index += 1) {
                    slots.push(room.x - usable / 2 + usable * (index + 0.5) / count);
                }
                return slots;
            }
            // Bottom rooms keep the boulevard doorway clear.
            if (count === 1) return [room.x + room.w * 0.22];
            for (let index = 0; index < count; index += 1) {
                const side = index % 2 === 0 ? -1 : 1;
                const rank = Math.floor(index / 2);
                slots.push(room.x + side * (room.w * 0.27 + rank * 1.4));
            }
            return slots.sort((a, b) => a - b);
        }

        function buildDesk(room, x, folderEl, index) {
            const group = new THREE.Group();
            scene.add(group);
            const isHq = room.id === 'hq';
            const deskZ = room.farZ + (isHq ? 1.75 : 1.35);
            const width = isHq ? 1.92 : 1.65;
            shadow(x, deskZ, width * 1.8, 1.6);
            box(group, width, 0.07, 0.72, paper, x, 0.8, deskZ);
            [[-1, -1], [1, -1], [-1, 1], [1, 1]].forEach(([sx, sz]) => {
                box(group, 0.07, 0.68, 0.07, graphite, x + sx * (width / 2 - 0.08), 0.12, deskZ + sz * 0.28);
            });
            const screenColor = room.id === 'infrastructure' ? '#3fbf7f' : room.id === 'design' ? '#d9708f' : '#6fa8dc';
            box(group, 0.11, 0.29, 0.09, graphite, x - 0.15, 0.87, deskZ - 0.18);
            box(group, 0.99, 0.62, 0.05, '#18181c', x - 0.15, 1.07, deskZ - 0.18);
            const screen = box(group, 0.91, 0.54, 0.01, '#111', x - 0.15, 1.11, deskZ - 0.15, {
                emissive: screenColor, emissiveIntensity: 0.45,
            });
            screen.castShadow = false;
            for (let n = 0; n < 4; n++) slab('#e9f8ff', x - 0.28 + n * 0.03, 1.2 + n * 0.09, deskZ - 0.14, 0.3 + n * 0.06, 0.025, 0.012);
            slab(graphite, x - 0.19, 0.87, deskZ + 0.18, 0.6, 0.038, 0.23);
            drum(paper, x + 0.61, 0.87, deskZ - 0.19, 0.16, 0.18);
            drum('#5b4034', x + 0.61, 1.05, deskZ - 0.19, 0.125, 0.01);
            const folder = box(group, 0.36, 0.05, 0.26, '#d9a85b', x + 0.38, 0.87, deskZ + 0.05);
            folder.material = folder.material.clone();
            box(group, 0.14, 0.02, 0.26, '#c48f43', x + 0.27, 0.92, deskZ + 0.05);
            // Chair pushed to the side: specialists stand at the desk while working.
            const chairX = x - width / 2 + 0.05;
            shadow(chairX, deskZ + 0.35, 1.3, 1.3);
            drum(graphite, chairX, 0.12, deskZ + 0.35, 0.44, 0.06);
            const fabric = room.id === 'design' || isHq ? '#3d586f' : '#28364b';
            cushion(fabric, chairX, 0.5, deskZ + 0.35, 0.69, 0.15, 0.68);
            cushion(fabric, chairX - 0.31, 0.6, deskZ + 0.35, 0.13, 0.75, 0.66, 0.09);
            for (const side of [-1, 1]) {
                slab(graphite, chairX, 0.78, deskZ + 0.35 + side * 0.35, 0.47, 0.07, 0.075);
                slab(graphite, chairX, 0.57, deskZ + 0.35 + side * 0.35, 0.06, 0.23, 0.06);
            }
            drum(graphite, chairX, 0.12, deskZ + 0.35, 0.085, 0.38);
            group.userData.pickTarget = folderEl;
            pickRoots.push(group);
            const workSpot = new THREE.Vector3(x, 0, deskZ + 0.62);
            const view = {
                el: folderEl,
                room,
                folder,
                workSpot,
                meetingSpot: new THREE.Vector3(x + 0.2, 0, deskZ + 2.1),
                // Crowded rooms stagger their wall signs so names stay readable.
                labelAnchor: new THREE.Vector3(x, (room.top ? 1.95 : 1.65) + (index % 2) * 0.95, room.farZ),
                label: null,
            };
            folderViews.push(view);
            return view;
        }

        Object.values(ROOMS).forEach((room) => {
            const folders = roomFolders[room.id] || [];
            deskSlots(room, folders.length).forEach((x, index) => buildDesk(room, x, folders[index], index));
        });
        // Quiet lounges occupy the two ends of the window gallery.
        for (const x of [-13.48, 12.52]) {
            slab('#899aa7', x, 0.075, -6.1, 3.18, 0.04, 5.85);
            for (let k = 0; k < 15; k++) slab(oak, x - 1.53 + 0.218 * k, 0.1, -9.19, 0.13, 3.38, 0.15);
            lounge(x, -7.76, x < 0 ? '#315080' : '#24685e');
            const lantern = new THREE.PointLight(0xffbf79, 3.8, 4.5, 1.6);
            lantern.position.set(x + 0.85, 2.02, -5.42);
            scene.add(lantern);
            plant(x - 0.62, -4.25, 1.42);
            plant(x + 0.5, -4.14, 0.82);
            drum(graphite, x + 0.85, 0.12, -5.42, 0.42, 0.06);
            drum(graphite, x + 0.85, 0.16, -5.42, 0.055, 1.8);
            fixture('leaf', light, x + 0.85, 1.86, -5.42, 0.51, 0.51, 0.51);
        }
        // Curved timber seats wrap the planted islands at the ends of the concourse.
        for (const x of [-13.52, 12.91]) {
            drum(graphite, x, 0.08, 0, 2.46, 0.39);
            drum(oak, x, 0.47, 0, 2.62, 0.12);
            drum('#f5f2e9', x, 0.59, 0, 1.55, 0.28);
            plant(x, 0, 1.54, 0.63);
        }
        // A folded light sculpture, suspended over a stone plinth.
        drum(graphite, 6.43, 0.08, 0, 1.84, 0.28);
        drum(paper, 6.43, 0.36, 0, 1.87, 0.07);
        const sculpture = new THREE.Mesh(new THREE.TorusKnotGeometry(0.55, 0.145, 96, 10),
            material(blue, {roughness: 0.24, metalness: 0.16, flatShading: false}));
        sculpture.position.set(6.43, 1.4, 0);
        sculpture.castShadow = true;
        scene.add(sculpture);

        function workstation(x, z, width) {
            shadow(x, z, width * 1.8, 1.7);
            slab(paper, x, 0.83, z, width, 0.09, 0.9);
            slab(oak, x, 0.78, z, width, 0.05, 0.9);
            for (const side of [-1, 1]) slab(graphite, x + side * (width / 2 - 0.12), 0.12, z, 0.09, 0.66, 0.68);
            slab(graphite, x, 0.92, z - 0.25, 0.08, 0.32, 0.09);
            slab(graphite, x, 1.11, z - 0.25, 1.08, 0.65, 0.09);
            slab('#4777ee', x, 1.16, z - 0.20, 0.99, 0.55, 0.02);
            for (let n = 0; n < 4; n++) slab('#93ddff', x - 0.18 + n * 0.03, 1.24 + 0.1 * n, z - 0.185, 0.36 + n * 0.08, 0.032, 0.01);
            slab(graphite, x - 0.08, 0.92, z + 0.19, 0.68, 0.035, 0.26);
            drum(paper, x - width * 0.36, 0.92, z - 0.05, 0.18, 0.2);
            drum('#5b4034', x - width * 0.36, 1.12, z - 0.05, 0.14, 0.01);
            const seat = x - 0.2;
            drum(graphite, seat, 0.12, z + 0.83, 0.48, 0.07);
            drum(graphite, seat, 0.19, z + 0.83, 0.09, 0.4);
            cushion('#36435c', seat, 0.59, z + 0.83, 0.77, 0.16, 0.72);
            cushion('#36435c', seat, 0.71, z + 1.15, 0.77, 0.68, 0.14);
        }
        for (const room of Object.values(ROOMS)) {
            const count = roomFolders[room.id]?.length || 0;
            if (count === 1 && !room.top) workstation(room.x - room.w * 0.255, room.farZ + 0.93, 1.7);
            if (count) continue;
            const offset = room.w * 0.255;
            for (const side of [-1, 1]) workstation(room.x + side * offset, room.farZ + 0.93, 1.88);
        }
        assembleOffice();
        const hqDesk = folderViews.find((view) => view.room.id === 'hq');

        // ── Overlay labels (visual mirror; the 2D map keeps the semantics) ──
        const labels = [];
        function addLabel(kind, anchor, target) {
            const el = document.createElement('span');
            el.className = `campus-3d-label is-${kind}`;
            // A name over the stage is a picture of what the map says; only the departments' buttons are for the keyboard
            // and a screen reader, so they alone are not hidden (#362 review).
            el.setAttribute('aria-hidden', 'true');
            labelsEl.append(el);
            const label = {el, anchor, visible: true};
            if (target) {
                el.dataset.clickable = 'true';
                el.addEventListener('click', () => target.click());
            }
            labels.push(label);
            return label;
        }
        // In a crowd the names may touch. A finger on readable letters opens that name; elsewhere on the plates
        // the click goes to the one whose middle is nearest to the finger, whichever of them lies on top.
        // A click is told in whole pixels and may be moved onto a name near the finger; the release of the finger
        // tells where it really left the glass, in parts of a pixel. Only one finger counts at a time: the gesture
        // begins when it touches, a release of another button ends it with nothing, and every click anywhere uses it up.
        // Each pointer has its own gesture: a mouse pressed elsewhere while a finger is down does not take the finger's place.
        // WebKit may give the click another pointer number than the finger had: then the latest release of the same kind
        // of pointer is the click's. The campus takes the pointer while it may turn, so the finger is heard on the window.
        const gestures = new Map();
        let finger = null;
        window.addEventListener('pointerdown', (event) => {
            if (event.isTrusted && event.isPrimary) gestures.set(event.pointerId, {kind: event.pointerType, up: null});
        }, true);
        window.addEventListener('pointerup', (event) => {
            const gesture = event.isTrusted && gestures.get(event.pointerId);
            if (!gesture) return;
            if (event.button === 0) gesture.up = {x: event.clientX, y: event.clientY, at: event.timeStamp};
            else gestures.delete(event.pointerId);
        }, true);
        window.addEventListener('pointercancel', (event) => gestures.delete(event.pointerId), true);
        // A click made by a script (a card closing itself, say) may come between the release and its own click: it is no finger's.
        window.addEventListener('click', (event) => {
            if (!event.isTrusted) return;
            let id = gestures.get(event.pointerId)?.up ? event.pointerId : null;
            if (id === null) {
                for (const [other, gesture] of gestures) {
                    if (!gesture.up || (event.pointerType && gesture.kind !== event.pointerType)) continue;
                    if (id === null || gesture.up.at > gestures.get(id).up.at) id = other;
                }
            }
            const up = id === null ? null : gestures.get(id).up;
            if (id !== null) gestures.delete(id);
            for (const [other, gesture] of gestures) if (gesture.up && event.timeStamp - gesture.up.at > 1000) gestures.delete(other);
            finger = event.detail > 0 && up && event.timeStamp - up.at < 1000 ? {event, x: up.x, y: up.y} : null;
        }, true);
        // Edges are half open, as the browser's own: a box from 100 to 164 holds 100 and 163.9, not 164.
        const holds = (box, x, y) => x >= box.left && x < box.right && y >= box.top && y < box.bottom;
        // Where a finger at x, y goes, the same for a click on a name and for a press begun on the stage and let go on a
        // name: 'own' (the name under it, as the browser has it), a name to open instead, a figure on the stage, or nothing.
        const grow = (box, by) => ({left: box.left - by, right: box.right + by, top: box.top - by, bottom: box.bottom + by});
        // The letters one can read of a name. A finger told in whole pixels (WebKit: 92.23 is 92) was somewhere in the pixel
        // after the one told, so the box of the letters gives a pixel on its left and top, never past its cut right and
        // bottom edges (#362 review).
        // Letters of a name other than the one the browser hit count only where they are seen: not under a name on top.
        const seen = (el, line, x, y) => {
            const px = Math.min(Math.max(x, line.left + 0.5), line.right - 0.5);
            const py = Math.min(Math.max(y, line.top + 0.5), line.bottom - 0.5);
            return document.elementFromPoint(px, py)?.closest('.campus-3d-label') === el;
        };
        function lettersUnder(el, x, y, own) {
            const range = document.createRange();
            const pen = (labelsEl.markPen ||= document.createElement('canvas').getContext('2d'));
            return [...el.querySelectorAll('strong, small')].some((part) => {
                const clip = part.getBoundingClientRect();
                // A finger told as x stood in [x, x + 1): it reaches the box only if x + 1 passes its left (top) edge.
                if (!clip.width || !(x > clip.left - 1 && x < clip.right && y > clip.top - 1 && y < clip.bottom)) return false;
                range.selectNodeContents(part);
                const style = getComputedStyle(part);
                const rtl = style.direction === 'rtl';
                // Only what is shown counts: letters cut off at the edge of their line are not there to read.
                const lines = [...range.getClientRects()].filter((line) => line.top < clip.bottom - 1 && line.bottom > clip.top + 1)
                    .map(({left, right, top, bottom}) => ({left, right, top, bottom}));
                // Text measured by the pen is in the page's own pixels; the boxes are on the screen, with any zoom.
                const scale = part.offsetWidth ? clip.width / part.offsetWidth : 1;
                pen.font = style.font || `${style.fontWeight} ${style.fontSize} ${style.fontFamily}`;
                // The «…» as the browser draws it: a pen may take another face of the font (Chromium: a fifth wider), so it
                // is set in the name itself, unseen, with the same font, spacing and zoom (#362 review 3).
                // A new span each time, dressed before it goes in: an observer still hears a span it saw leave, and a
                // change to it would read as a change outside the scene and redraw the campus (#362 review 4).
                const probe = document.createElement('span');
                probe.textContent = '…';
                probe.style.cssText = `position:absolute;left:0;top:0;visibility:hidden;white-space:pre;pointer-events:none;font:${style.font || `${style.fontWeight} ${style.fontSize} ${style.fontFamily}`};letter-spacing:${style.letterSpacing}`;
                el.append(probe);
                const dots = probe.getBoundingClientRect().width || pen.measureText('…').width * scale;
                probe.remove();
                // Each letter where the browser laid it out (spaces are no letters: a line wrapped after a word keeps its
                // space in the range, painted as nothing). Letters past a cut still have their place, unseen.
                const glyphs = [], order = [];
                for (const walker = document.createTreeWalker(part, NodeFilter.SHOW_TEXT), one = document.createRange(); walker.nextNode();) {
                    const text = walker.currentNode.data;
                    for (let i = 0; i < text.length;) {
                        const step = text.codePointAt(i) > 0xffff ? 2 : 1;
                        const char = text.slice(i, i + step);
                        one.setStart(walker.currentNode, i); one.setEnd(walker.currentNode, i + step);
                        const {left, right, top, bottom, width} = one.getBoundingClientRect();
                        const space = /\s/u.test(char);
                        if (width) glyphs.push({left, right, top, bottom, space, back: /[\u0590-\u08FF\uFB1D-\uFDFF\uFE70-\uFEFF]/u.test(char)});
                        // Marks and format signs (a soft hyphen, a direction mark, a vowel sign) have no width of their own.
                        order.push({left, right, top, bottom, width, letter: !space && !/[\p{M}\p{Cf}]/u.test(char)});
                        i += step;
                    }
                }
                // WebKit folds the letters behind a «…» into a point where the «…» begins: they are the run with no width
                // that ends the text, not a letter with no width of its own inside it (#362 review 5).
                let tail = order.length;
                while (tail > 0 && !order[tail - 1].width) tail -= 1;
                const folded = order.slice(tail).filter((b) => b.letter);
                const letters = glyphs.filter((b) => !b.space);
                const near = (line) => (b) => b.top < line.bottom - 1 && b.bottom > line.top + 1 && b.right > line.left - 1 && b.left < line.right + 1;
                const on = (line) => letters.filter(near(line));
                // Where the «…» ends on a cut line: where WebKit folded the hidden letters, or else (Chromium) after the last
                // letter or space that leaves it room, without a margin: Chromium drops a letter that would end the «…» a
                // tenth of a pixel past the edge.
                const cutEnd = (line) => {
                    const fold = folded.filter((b) => b.top < line.bottom - 1 && b.bottom > line.top + 1);
                    if (fold.length) return rtl ? Math.max(...fold.map((b) => b.right)) - dots : Math.min(...fold.map((b) => b.left)) + dots;
                    const fit = glyphs.filter((b) => b.top < line.bottom - 1 && b.bottom > line.top + 1
                        && (rtl ? b.left - dots >= clip.left - 0.01 : b.right + dots <= clip.right + 0.01));
                    return rtl ? (fit.length ? Math.min(...fit.map((b) => b.left)) : line.right) - dots
                        : (fit.length ? Math.max(...fit.map((b) => b.right)) : line.left) + dots;
                };
                // Chromium may give a cut line twice (the whole line and the part shown): all boxes of that line move together.
                const row = (line) => lines.filter((other) => other.top < line.bottom - 1 && other.bottom > line.top + 1);
                // A line reaches as far as its letters do, not its trailing space (#362 review 3).
                for (const line of lines) {
                    const mine = on(line);
                    if (!mine.length) continue;
                    line.left = Math.max(line.left, Math.min(...mine.map((b) => b.left)));
                    line.right = Math.min(line.right, Math.max(...mine.map((b) => b.right)));
                }
                // A line cut at its side (one line, «…» at the end) shows the letters that fit with the «…» and no more:
                // the rest runs on, unseen, and the gap after the «…» is empty (#362 review).
                const oneLine = style.whiteSpace === 'nowrap' || style.textWrapMode === 'nowrap';
                // A left-to-right title cut inside right-to-left words: the «…» goes on their far side and pushes the
                // shown words on by its own width, so they end a «…» past where their letters are told to be. It is told
                // by a right-to-left letter shown last by the edge; right-to-left words hidden whole behind an ordinary
                // «…» do not count (#362 review 6).
                // WebKit may give a hidden right-to-left letter a box from the «…» far past the edge: no letter is that wide.
                const wide = 1.5 * (parseFloat(style.fontSize) || 12) * scale;
                const backAtEdge = (line) => {
                    const shown = glyphs.filter((b) => !b.space && b.top < line.bottom - 1 && b.bottom > line.top + 1
                        && b.right > clip.left && b.left < clip.right && b.right - b.left <= wide);
                    const last = shown.length ? shown.reduce((a, b) => (b.right > a.right ? b : a)) : null;
                    return last?.back ? last : null;
                };
                const edge = (line) => {
                    const last = rtl ? null : backAtEdge(line);
                    return last ? Math.min(clip.right, last.right + dots) : cutEnd(line);
                };
                if (lines.length && oneLine && part.scrollWidth > part.clientWidth + 1) {
                    // The line ends where its «…» does: WebKit gives the letters behind it no width, so the letters
                    // alone stop short of the dots (#362 review 4).
                    const end = edge(lines[0]);
                    for (const line of lines) {
                        if (rtl) line.left = Math.max(clip.left, end); else line.right = Math.min(clip.right, end);
                        line.cut = true;
                    }
                }
                // The mark drawn before the title (✋) is no text to a range: it stands at the start of the first line,
                // on the left in a left-to-right title and on the right in a right-to-left one.
                const mark = getComputedStyle(part, '::before');
                const marked = mark.content && mark.content !== 'none' && mark.content !== 'normal';
                if (marked && lines.length) {
                    if (rtl) lines[0].right = clip.right; else lines[0].left = clip.left;
                }
                // Nor is the ellipsis of a title cut below its last shown line: it stands right after that line's
                // letters. A word too wide for its line needs nothing more, its line already reaches the edge.
                // Only letters left below the cut tell it was cut: a taller mark alone may make the box scroll (#362 review 3).
                // When the line and its «…» do not fit together, the browser drops letters until they do.
                if (lines.length && letters.some((b) => b.top >= clip.bottom - 1)) {
                    const last = lines[lines.length - 1], end = edge(last);
                    for (const line of row(last)) {
                        if (rtl) line.left = Math.max(clip.left, end); else line.right = Math.min(clip.right, end);
                        line.cut = true;
                    }
                }
                // A long first word may go down a line and leave the mark alone at the top: its own place is counted.
                if (marked) {
                    pen.font = mark.font || `${mark.fontWeight} ${mark.fontSize} ${mark.fontFamily}`;
                    const tall = (parseFloat(mark.lineHeight) || parseFloat(mark.fontSize) * 1.25) * scale;
                    const wide = pen.measureText(mark.content.replace(/^["']|["']$/g, '')).width * scale;
                    lines.push({left: rtl ? clip.right - wide : clip.left, right: rtl ? clip.right : clip.left + wide,
                        top: clip.top, bottom: clip.top + tall});
                }
                // The finger's pixel of room is not given past a «…»: the dots already carry their own margin (#362 review 4).
                const room = (line) => {
                    const box = grow(line, 1);
                    if (line.cut) { if (rtl) box.left = line.left; else box.right = line.right; }
                    return box;
                };
                return lines.some((line) => holds(room(line), x, y) && (own || seen(el, line, x, y)));
            });
        }
        function chooseAt(x, y, target) {
            // Only what the stage shows of a name counts: the part past its edge is cut away.
            const shownArea = labelsEl.getBoundingClientRect();
            const open = (label) => !label.el.hidden && label.el.dataset.clickable;
            const middle = ({el}) => { const box = el.getBoundingClientRect(); return Math.hypot(x - box.left - box.width / 2, y - box.top - box.height / 2); };
            if (holds(shownArea, x, y)) {
                // A finger on the letters one can read opens that name, whoever's middle is nearer, whichever name the
                // browser put the tap on.
                const read = labels.filter((label) => open(label) && lettersUnder(label.el, x, y, Boolean(target && label.el.contains(target))));
                if (read.length) {
                    if (target && read.some(({el}) => el.contains(target))) return 'own';
                    return read.sort((a, b) => middle(a) - middle(b))[0].el;
                }
            }
            // Only names under the finger count; of them, the one whose middle is nearest in plain distance.
            const reach = (label) => {
                if (!open(label)) return Infinity;
                const box = label.el.getBoundingClientRect();
                const cut = {left: Math.max(box.left, shownArea.left), right: Math.min(box.right, shownArea.right),
                    top: Math.max(box.top, shownArea.top), bottom: Math.min(box.bottom, shownArea.bottom)};
                return holds(cut, x, y) ? middle(label) : Infinity;
            };
            const nearest = labels.map((label) => ({label, reach: reach(label)})).sort((a, b) => a.reach - b.reach)[0];
            // The finger missed every name: the browser moved the whole tap onto one. What is under the finger opens:
            // a figure on the stage if there is one, else nothing.
            if (!nearest || nearest.reach === Infinity) {
                const board = renderer.domElement.getBoundingClientRect();
                return holds(shownArea, x, y) && holds(board, x, y) ? pickAt(x, y) : null;
            }
            if (target && nearest.label.el.contains(target)) return 'own';
            return nearest.label.el;
        }
        labelsEl.addEventListener('click', (event) => {
            // A key or a script clicks a name on purpose; only a finger or a mouse can miss.
            if (!event.isTrusted || event.detail === 0) return;
            const fingerX = finger?.event === event ? finger.x : event.clientX;
            const fingerY = finger?.event === event ? finger.y : event.clientY;
            finger = null;
            const choice = chooseAt(fingerX, fingerY, event.target);
            if (choice === 'own') return;
            // Another name opens instead (its own click, from a script, goes straight to it), or a figure, or nothing.
            if (!choice || !labelsEl.contains(choice)) event.preventDefault();
            event.stopPropagation();
            choice?.click();
        }, true);
        function setLabelText(label, title, detail) {
            const strong = document.createElement('strong');
            strong.textContent = title;
            if (detail) {
                const small = document.createElement('small');
                small.textContent = detail;
                label.el.replaceChildren(strong, small);
            } else {
                label.el.replaceChildren(strong);
            }
        }

        campus.querySelectorAll('.campus-zone').forEach((zone) => {
            const room = ROOMS[zone.dataset.departmentId];
            if (!room) return;
            const label = addLabel('department', new THREE.Vector3(room.x - room.w / 2 + 0.9, room.top ? 3.8 : 1.65, room.farZ));
            label.roomId = room.id;
            const boundary = zone.querySelector('.campus-owner-boundary');
            setLabelText(label, zone.querySelector('h3')?.textContent || room.id, boundary ? boundary.textContent.trim() : '');
            if (boundary) label.el.classList.add('has-boundary');
        });
        Object.values(WAYPOINTS).forEach((waypoint) => {
            const label = addLabel('waypoint', new THREE.Vector3(waypoint.x, 0.2, waypoint.z - 1.45));
            setLabelText(label, waypoint.label);
        });
        folderViews.forEach((view) => {
            view.label = addLabel('project', view.labelAnchor, view.el);
            // Mark 2026-10-23: «не хочу все эти папки видеть» — project signs stay off the scene;
            // a department name opens who is there and what each project is doing.
            view.label.visible = false;
        });

        // ── Department card: opened from a department name ──
        const deptCard = document.createElement('section');
        deptCard.className = 'campus-3d-dept';
        deptCard.hidden = true;
        deptCard.setAttribute('aria-live', 'polite');
        stage.append(deptCard);
        let deptOpen = null;
        let managerLine = '';
        let deptFocus = null;
        function archiveButton(route) {
            const button = document.createElement('button');
            button.type = 'button';
            button.dataset.campusDeptAction = `archive:${route}`;
            button.className = 'campus-3d-dept-archive';
            button.textContent = 'В архив';
            campus.drawArchiveButton?.(button, route, 'В архив');
            button.addEventListener('click', (event) => {
                // A button that is off loses the keyboard; the next list gives it back.
                deptFocus = event.detail === 0 ? button.dataset.campusDeptAction : null;
                campus.campusArchive?.(route, button).then((done) => {
                    if (!done && !button.isConnected) renderDeptCard();
                });
            });
            return button;
        }
        campus.redrawArchiveButtons = () => {
            deptCard.querySelectorAll('.campus-3d-dept-archive').forEach((button) => {
                campus.drawArchiveButton?.(button, button.dataset.campusDeptAction.slice('archive:'.length), 'В архив');
            });
        };
        function renderDeptCard() {
            if (!deptOpen) { deptFocus = null; deptCard.hidden = true; deptCard.replaceChildren(); return; }
            const room = ROOMS[deptOpen.id];
            const head = document.createElement('header');
            const title = document.createElement('h3');
            title.textContent = deptOpen.title;
            const close = document.createElement('button');
            close.type = 'button';
            close.textContent = '×';
            close.setAttribute('aria-label', 'Закрыть');
            close.addEventListener('click', () => { deptOpen = null; renderDeptCard(); });
            head.append(title, close);
            const people = document.createElement('ul');
            if (room.id === 'hq' && managerLine) {
                const li = document.createElement('li');
                const name = document.createElement('strong');
                name.textContent = coordinator.name;
                const state = document.createElement('small');
                state.textContent = managerLine;
                li.append(name, state);
                people.append(li);
            }
            actors.filter((actor) => (
                !actor.suspended && !actor.leaving
                && (actor.session ? actor.chatRoom === room.id : actor.routeId
                    ? actor.room === room.id
                    : (actor.homeRoom === room.id || actor.room === room.id))
            )).forEach((actor) => {
                const li = document.createElement('li');
                const name = document.createElement(actor.session ? 'button' : 'strong');
                if (actor.session) {
                    name.type = 'button';
                    name.dataset.campusDeptAction = `chat:${actor.routeId}`;
                    name.addEventListener('click', () => { deptOpen = null; renderDeptCard(); actor.button?.click(); });
                }
                name.textContent = actor.session ? actor.projectLabel : actor.projectLabel
                    ? `${actor.projectLabel} · ${actor.name}`
                    : actor.name;
                const state = document.createElement('small');
                state.textContent = actor.label?.el.querySelector('small')?.textContent?.replace(/^·\s*/, '') || 'ожидает задач';
                li.append(name, state);
                if (actor.routeId && actor.routeId !== 'main-manager' && !actor.session) {
                    li.append(archiveButton(actor.routeId));
                }
                people.append(li);
            });
            const projects = document.createElement('ul');
            folderViews.filter((view) => (
                view.room.id === room.id
                && view.el
                && !(view.el.dataset.campusProjectArchived === 'true'
                    && (view.el.dataset.campusProjectStatus || 'idle') === 'idle')
            )).forEach((view) => {
                const li = document.createElement('li');
                const status = view.el.dataset.campusProjectStatus || 'idle';
                li.className = status === 'idle' ? '' : 'is-live';
                const name = document.createElement('button');
                name.type = 'button';
                name.textContent = view.el.dataset.campusProjectLabel || '';
                name.dataset.campusDeptAction = `project:${view.el.dataset.campusProject}`;
                name.addEventListener('click', () => view.el.click());
                const state = document.createElement('small');
                state.textContent = view.el.querySelector('[data-campus-project-folder-status]')?.textContent || '';
                li.append(name, state);
                const route = view.el.dataset.campusProjectRoute;
                if (route) li.append(archiveButton(route));
                projects.append(li);
            });
            const parts = [head];
            if (people.childElementCount) {
                const h = document.createElement('h4'); h.textContent = 'Кто здесь';
                parts.push(h, people);
            }
            if (projects.childElementCount) {
                const h = document.createElement('h4'); h.textContent = 'Проекты';
                parts.push(h, projects);
            }
            // The list may have changed: the focus follows the same chat or project, never the same line,
            // or Enter on «В архив» would hit a neighbour. If it is gone, the focus goes to «Закрыть».
            const focused = deptCard.contains(document.activeElement)
                ? document.activeElement.dataset.campusDeptAction || 'close'
                : document.activeElement === document.body ? deptFocus : null;
            const find = () => Array.from(deptCard.querySelectorAll('button')).find((button) => button.dataset.campusDeptAction === focused);
            const before = focused && find()?.getBoundingClientRect().top;
            deptCard.replaceChildren(...parts);
            deptCard.hidden = false;
            if (!focused) return;
            const same = find();
            if (!same) {
                deptFocus = null;
                close.focus();
                return;
            }
            // The line with the keyboard stays where it was on the screen, whatever came or went above it.
            if (typeof before === 'number') deptCard.scrollTop += same.getBoundingClientRect().top - before;
            same.focus({preventScroll: true});
            if (document.activeElement === same) deptFocus = null;
        }
        labels.filter((label) => label.el.classList.contains('is-department')).forEach((label) => {
            label.el.dataset.clickable = 'true';
            label.el.removeAttribute('aria-hidden');
            label.el.setAttribute('role', 'button');
            label.el.tabIndex = 0;
            const open = () => {
                const id = label.roomId;
                campus.forgetArchiveRefusals?.();
                deptOpen = deptOpen?.id === id ? null : {id, title: label.el.querySelector('strong')?.textContent || id};
                renderDeptCard();
            };
            label.el.addEventListener('click', open);
            label.el.addEventListener('keydown', (event) => {
                if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); open(); }
            });
        });

        // ── Characters ──
        // Elliptical sections describe the silhouette of each garment and joint. Fuse all the
        // details that move together, so buttons, hair and shoe soles need no extra draw calls.
        const cloth = material('#ffffff', {flatShading: false, vertexColors: true, roughness: 0.79});
        function personPart(parent, x, y, z) {
            const pivot = new THREE.Group();
            pivot.position.set(x, y, z);
            parent.add(pivot);
            return pivot;
        }
        function tailor(parent, pieces) {
            const positions = [], colors = [], indices = [];
            const count = 12;
            for (const [color, x, z, sections] of pieces) {
                const tone = new THREE.Color(color);
                const start = positions.length / 3;
                sections.forEach(([y, w, d, offset = 0, side = 0], row) => {
                    for (let i = 0; i < count; i++) {
                        const angle = 2 * Math.PI * i / count;
                        positions.push(x + side + Math.sin(angle) * w, y, z + offset + Math.cos(angle) * d);
                        colors.push(tone.r, tone.g, tone.b);
                        if (!row) continue;
                        const a = start + (row - 1) * count + i;
                        const b = start + (row - 1) * count + (i + 1) % count;
                        indices.push(a, b, a + count, a + count, b, b + count);
                    }
                });
            }
            const geometry = new THREE.BufferGeometry();
            geometry.setAttribute('position', new THREE.Float32BufferAttribute(positions, 3));
            geometry.setAttribute('color', new THREE.Float32BufferAttribute(colors, 3));
            geometry.setIndex(indices);
            geometry.computeVertexNormals();
            const mesh = new THREE.Mesh(geometry, cloth);
            mesh.castShadow = true;
            mesh.receiveShadow = true;
            parent.add(mesh);
        }
        function oval(color, x, y, z, w, h, d) {
            return [color, x, z, [-1, -0.75, -0.32, 0.32, 0.75, 1].map((t) => {
                const r = Math.sqrt(1 - t * t);
                return [y + t * h, r * w, r * d];
            })];
        }
        function makePerson(look, variant) {
            const group = new THREE.Group();
            const body = personPart(group, 0, 0, 0);
            const {shirt, pants, skin, hair} = look;
            const ivory = '#f0f1ee';
            const sole = '#303542';
            const sides = [-1, 1];
            const knees = [], elbows = [], wrists = [];
            const legs = sides.map((side) => {
                const thigh = personPart(body, side * 0.1, 0.94, 0);
                const knee = personPart(thigh, 0, -0.4, 0.015);
                knees.push(knee);
                tailor(thigh, [[pants, 0, 0, [
                    [-0.46, 0, 0], [-0.41, 0.075, 0.076, 0.015], [-0.33, 0.078, 0.09],
                    [-0.11, 0.099, 0.119], [0.026, 0.101, 0.109], [0.08, 0, 0],
                ]]]);
                tailor(knee, [
                    [pants, 0, 0, [[-0.42, 0, 0], [-0.41, 0.068, 0.075], [-0.35, 0.064, 0.068],
                        [-0.17, 0.076, 0.088, -0.015], [0, 0.074, 0.078], [0.057, 0, 0]]],
                    oval(sole, 0, -0.458, 0.053, 0.083, 0.07, 0.154),
                    oval(ivory, 0, -0.498, 0.053, 0.087, 0.025, 0.16),
                ]);
                return thigh;
            });
            const jacket = [
                oval(pants, 0, 0.945, -0.01, 0.195, 0.138, 0.135),
                [shirt, 0, 0, [[0.92, 0, 0], [0.93, 0.201, 0.15], [1.01, 0.196, 0.142], [1.13, 0.17, 0.116],
                    [1.35, 0.215, 0.15], [1.45, 0.229, 0.126], [1.5, 0.18, 0.098], [1.54, 0, 0]]],
                [ivory, 0, 0, [[0.961, 0, 0, 0.152], [1, 0.043, 0.009, 0.145], [1.13, 0.028, 0.009, 0.117],
                    [1.35, 0.046, 0.012, 0.149], [1.47, 0.085, 0.02, 0.108], [1.514, 0.068, 0.02, 0.074]]],
                oval(skin, 0, 1.53, 0, 0.073, 0.115, 0.074),
                oval(ivory, -0.123, 1.346, 0.126, 0.034, 0.022, 0.012),
            ];
            for (const side of sides) {
                jacket.push([shirt, 0, 0, [[1.14, 0, 0, 0.12, side * 0.032], [1.37, 0.036, 0.018, 0.137, side * 0.077],
                    [1.46, 0.042, 0.016, 0.1, side * 0.109], [1.519, 0.022, 0.018, 0.06, side * 0.092]]]);
            }
            tailor(body, jacket);
            const arms = sides.map((side) => {
                const shoulder = personPart(body, side * 0.223, 1.431, 0);
                const elbow = personPart(shoulder, 0, -0.301, 0);
                elbows.push(elbow);
                tailor(shoulder, [[shirt, 0, 0, [[-0.346, 0, 0], [-0.3, 0.064, 0.069], [-0.115, 0.075, 0.088],
                    [0, 0.085, 0.091], [0.055, 0.057, 0.064], [0.067, 0, 0]]]]);
                tailor(elbow, [
                    [shirt, 0, 0, [[-0.266, 0, 0], [-0.26, 0.049, 0.055], [-0.08, 0.067, 0.074], [0, 0.063, 0.067], [0.05, 0, 0]]],
                    oval(ivory, 0, -0.268, 0, 0.05, 0.022, 0.053),
                ]);
                const wrist = personPart(elbow, 0, -0.275, 0);
                wrists.push(wrist);
                tailor(wrist, [
                    oval(skin, 0, -0.053, 0, 0.041, 0.078, 0.046),
                    oval(skin, -side * 0.03, -0.041, 0.035, 0.02, 0.042, 0.021),
                ]);
                return shoulder;
            });
            const head = personPart(body, 0, 1.687, 0.025);
            const face = [
                [skin, 0, 0, [[-0.162, 0, 0, 0.067], [-0.145, 0.06, 0.07, 0.054], [-0.09, 0.101, 0.105, 0.027],
                    [-0.01, 0.121, 0.128, 0.012], [0.076, 0.118, 0.124], [0.146, 0.083, 0.089], [0.164, 0, 0]]],
                oval(skin, 0, -0.036, 0.137, 0.021, 0.037, 0.026),
                oval(hair, 0, 0.032, -0.059, 0.131, 0.143, 0.11),
                [hair, 0, 0, [[0.056, 0.118, 0.124], [0.073, 0.136, 0.144], [0.132, 0.134, 0.15, 0, -0.012],
                    [0.171, 0.1, 0.11, 0.015, -0.017], [0.196, 0, 0, 0.016, -0.031]]],
                oval(hair, -0.064, 0.097, 0.076, 0.084, 0.065, 0.077),
            ];
            if (variant % 3 === 1) {
                face.push(oval(hair, 0, 0.128, -0.14, 0.095, 0.086, 0.091));
            } else if (variant % 3 === 2) {
                face.push(oval(hair, 0, -0.04, -0.107, 0.141, 0.228, 0.078));
            }
            const eyes = sides.map((side) => {
                face.push(oval(hair, side * 0.107, 0.037, -0.001, 0.028, 0.064, 0.081),
                    oval(skin, side * 0.121, -0.022, 0, 0.024, 0.039, 0.024),
                    oval(hair, side * 0.05, 0.024, 0.131, 0.031, 0.007, 0.008));
                const eye = personPart(head, side * 0.049, -0.002, 0.13);
                tailor(eye, [oval('#382c29', 0, 0, 0, 0.015, 0.011, 0.008)]);
                return eye;
            });
            tailor(head, face);
            const mouth = personPart(head, 0, -0.09, 0.133);
            tailor(mouth, [oval('#98594c', 0, 0, 0, 0.032, 0.006, 0.008)]);
            const ring = new THREE.Mesh(
                new THREE.RingGeometry(0.422, 0.444, 40),
                new THREE.MeshBasicMaterial({color: 0xe6a23c, side: THREE.DoubleSide}),
            );
            ring.rotation.x = -Math.PI / 2;
            ring.position.y = 0.048;
            ring.visible = false;
            group.add(ring);
            const footShade = new THREE.Mesh(new THREE.PlaneGeometry(1.13, 0.83), contact);
            footShade.rotation.x = -Math.PI / 2;
            footShade.position.y = 0.031;
            group.add(footShade);
            group.scale.setScalar(1.19);
            scene.add(group);
            return {group, body, legs, knees, arms, elbows, wrists, head, ring, eyes, mouth, laptop: null};
        }

        // A working session types on a laptop of its own between two walks.
        function giveLaptop(actor) {
            const laptop = new THREE.Group();
            box(laptop, 0.4, 0.03, 0.26, '#3a3d45', 0, 0, 0);
            const lid = new THREE.Group();
            lid.position.set(0, 0.02, 0.13);
            lid.rotation.x = 0.35;
            box(lid, 0.4, 0.27, 0.025, '#3a3d45', 0, 0, 0);
            const glow = actor.agentId === 'CODEX' ? '#8fb4ff' : '#ffc9a8';
            box(lid, 0.35, 0.22, 0.01, '#111', 0, 0.025, -0.018, {emissive: glow, emissiveIntensity: 0.9}).castShadow = false;
            laptop.add(lid);
            laptop.position.set(0, 1.073, 0.36);
            laptop.scale.set(1.23, 1.1, 1.13);
            laptop.visible = false;
            actor.person.body.add(laptop);
            actor.person.laptop = laptop;
        }

        // A short burst of confetti for a session that has just finished.
        const CONFETTI = ['#e6a23c', '#5fae74', '#4b83e8', '#d97757', '#d9708f'];
        function cheer(actor) {
            stopCheering(actor);
            actor.cheer = CHEER_SECONDS;
            actor.confetti = new THREE.Group();
            for (let index = 0; index < 18; index += 1) {
                const piece = box(actor.confetti, 0.1, 0.1, 0.02, CONFETTI[index % CONFETTI.length], 0, 0, 0);
                piece.castShadow = false;
                const angle = (index / 18) * Math.PI * 2 + Math.random() * 0.3;
                piece.userData.fly = {x: Math.cos(angle) * (0.35 + Math.random() * 0.5), z: Math.sin(angle) * (0.35 + Math.random() * 0.5), up: 2 + Math.random() * 1.2, spin: 4 + Math.random() * 6};
            }
            actor.person.group.add(actor.confetti);
        }
        function stopCheering(actor) {
            actor.cheer = 0;
            if (!actor.confetti) return;
            actor.confetti.children.forEach((piece) => piece.geometry.dispose());
            actor.confetti.removeFromParent();
            actor.confetti = null;
        }

        function residentInfo(agentId) {
            const resident = campus.querySelector(`[data-campus-roster-agent="${agentId}"]`);
            if (!resident) return null;
            const name = agentId === 'COORDINATOR'
                ? campus.querySelector('[data-campus-manager-name]')?.textContent
                : resident.querySelector('.campus-resident-caption strong')?.textContent;
            return {department: resident.dataset.campusResidentDepartment, name: (name || agentId).trim()};
        }

        // Figures come and go with the sessions, so each one gives its GPU memory back. The colours made by
        // material() are shared by the whole scene and stay.
        function disposePerson(person) {
            const shared = new Set(materials.values());
            shared.add(contact);
            person.group.traverse((node) => {
                node.geometry?.dispose();
                if (node.material && !shared.has(node.material)) node.material.dispose();
            });
        }

        let narrowStage = false;
        let smallStage = false;
        const actors = [];
        const residents = new Map();
        const liveActors = new Map();

        function createActor(agentId, info) {
            const person = makePerson(LOOKS[agentId] || LOOKS.BUILDER, actors.length);
            const actor = {
                agentId,
                name: info?.name || agentId,
                home: null,
                homeRoom: info?.department || null,
                homeFacing: 0,
                room: info?.department || null,
                person,
                position: new THREE.Vector3(),
                facing: 0,
                steps: [],
                mode: 'idle',
                phase: Math.random() * Math.PI * 2,
                // Two sessions of the same tool must not blink and breathe in step.
                seed: agentId.length * 1.7 + Math.random() * 6,
                status: null,
                destinationKey: null,
                taskId: null,
                routeId: null,
                projectLabel: null,
                suspended: false,
                button: null,
                label: null,
                bubble: null,
            };
            // A session keeps its name above its own spot, so the names stay readable while the figures walk.
            actor.label = addLabel('agent', {
                copy: (out) => out.copy(actor.spot || actor.position).setY(actor.spot && (narrowStage || actor.label.front) ? 0 : 2.45),
            }, null);
            actor.bubble = addLabel('bubble', {
                copy: (out) => out.copy(actor.spot || actor.position).setY(actor.spot ? 2.45 : 3.1),
            }, null);
            actor.bubble.visible = false;
            actor.label.actor = actor;
            actor.bubble.actor = actor;
            actor.label.el.addEventListener('click', () => {
                if (actor.button?.isConnected) actor.button.click();
            });
            person.group.userData.pickActor = actor;
            pickRoots.push(person.group);
            actors.push(actor);
            return actor;
        }

        function placeActor(actor, point, facing) {
            actor.position.copy(point);
            actor.facing = facing;
            actor.steps = [];
        }

        // One resident per known roster agent, standing in their own room.
        ['COORDINATOR', 'RESEARCHER', 'BUILDER', 'DESIGNER', 'INFRASTRUCTURE', 'VAULT', 'ANALYST'].forEach((agentId) => {
            const info = residentInfo(agentId);
            if (!info || !ROOMS[info.department]) return;
            const actor = createActor(agentId, info);
            const room = ROOMS[info.department];
            if (agentId === 'COORDINATOR' && hqDesk) {
                actor.home = hqDesk.workSpot.clone();
                actor.homeFacing = Math.PI;
            } else {
                actor.home = new THREE.Vector3(room.x - room.w * 0.2, 0, room.z + room.d * 0.18);
                actor.homeFacing = 0.35;
            }
            placeActor(actor, actor.home, actor.homeFacing);
            residents.set(agentId, actor);
        });
        const coordinator = residents.get('COORDINATOR') || null;

        function roomPath(fromRoom, toRoom) {
            const points = [];
            if (fromRoom === toRoom) return points;
            if (fromRoom && ROOMS[fromRoom]) {
                points.push(ROOMS[fromRoom].doorInner.clone(), ROOMS[fromRoom].doorOuter.clone());
            }
            if (toRoom && ROOMS[toRoom]) {
                points.push(ROOMS[toRoom].doorOuter.clone(), ROOMS[toRoom].doorInner.clone());
                points.push(new THREE.Vector3(ROOMS[toRoom].x, 0, ROOMS[toRoom].aisleZ));
            }
            return points;
        }

        // A new session comes in through the door, a moved one walks over, a closed one walks out.
        function walkSession(actor, destination, delay = 0) {
            const path = roomPath(actor.room, destination.room);
            actor.steps = [
                ...(delay ? [{wait: delay}] : []),
                ...path.map((point) => ({to: point})),
                {to: destination.point.clone(), room: destination.room, facing: destination.facing},
            ];
            // Animate the figure only. The destination owns the label and tap target from the first frame.
            actor.travelling = path.length > 0 || actor.position.distanceTo(destination.point) > 1;
            actor.mode = 'walk';
        }
        function detachSession(actor) {
            for (const label of [actor.label, actor.bubble]) {
                label.el.remove();
                const index = labels.indexOf(label);
                if (index >= 0) labels.splice(index, 1);
            }
            const root = pickRoots.indexOf(actor.person.group);
            if (root >= 0) pickRoots.splice(root, 1);
        }
        function removeActor(actor) {
            stopCheering(actor);
            scene.remove(actor.person.group);
            disposePerson(actor.person);
            if (!actor.leaving) detachSession(actor);
            actors.splice(actors.indexOf(actor), 1);
        }
        function moveSession(actor, destination, status, old, arrivals) {
            const arriving = actor.destinationKey === null;
            const moved = actor.destinationKey !== destination.key;
            actor.chatRoom = destination.room;
            if (old || !lively()) {
                // An old picture stands still, and everyone in it is on the right spot.
                stopCheering(actor);
                if (moved || actor.travelling || actor.steps.length) placeActor(actor, destination.point, destination.facing);
                actor.travelling = false;
                actor.room = destination.room;
                actor.mode = 'arrived';
                return false;
            }
            if (arriving) {
                // Sessions open at the first look come in one after another, not in one heap.
                const room = ROOMS[destination.room];
                placeActor(actor, room.doorOuter, room.top ? Math.PI : 0);
                actor.room = null;
                walkSession(actor, destination, Math.min(arrivals * 0.2, 1.6));
                actor.steps.splice(arrivals ? 1 : 0, 1);
            } else if (moved) {
                walkSession(actor, destination);
            } else if (actor.status !== status && !actor.travelling) {
                walkSession(actor, destination);
            }
            if (status !== 'running') actor.typing = 0;
            if (status === 'idle' && actor.status && actor.status !== 'idle') cheer(actor);
            else if (status !== 'idle') stopCheering(actor);
            return arriving;
        }
        function leaveRoom(actor) {
            const room = ROOMS[actor.room];
            stopCheering(actor);
            actor.leaving = true;
            actor.asks = false;
            actor.session = false;
            actor.travelling = false;
            // The chat is closed: its name and its card go at once, only the figure walks away.
            actor.label.visible = false;
            setLabelText(actor.label, '');
            actor.bubble.visible = false;
            actor.button = null;
            actor.routeId = null;
            actor.projectLabel = null;
            actor.person.ring.visible = false;
            detachSession(actor);
            actor.steps = [{to: new THREE.Vector3(room.x, 0, room.aisleZ)}, {to: room.doorInner.clone()}, {to: room.doorOuter.clone()}];
            actor.mode = 'walk';
        }

        // Sessions stand in two columns in front of the desks, each on a spot of its own.
        function sessionSpot(roomId, index, total) {
            const room = ROOMS[roomId];
            if (!room) return null;
            const column = index % 2;
            const row = Math.floor(index / 2);
            return {
                key: `session:${roomId}:${index}:${total > 4}`,
                row,
                // The front row carries its names under the feet, so they do not hide the row behind.
                front: row > 0 && row === Math.floor((total - 1) / 2),
                point: new THREE.Vector3(
                    room.x + (column - 0.5) * room.w * 0.54,
                    0,
                    room.farZ + 2.7 + row * (total > 4 ? 1.55 : 2.4),
                ),
                room: roomId,
                facing: 0,
            };
        }

        function destinationFor(button, slotIndex) {
            const status = button.dataset.campusStatus;
            const agentId = button.dataset.campusAgentId;
            if (button.dataset.campusSession) {
                const department = button.dataset.campusDepartmentId;
                const total = campus.querySelectorAll(`[data-campus-session][data-campus-department-id="${department}"]`).length;
                return sessionSpot(department, slotIndex, total);
            }
            if (agentId === 'COORDINATOR' && coordinator) {
                return {key: 'hq-desk', point: coordinator.home.clone(), room: 'hq', facing: Math.PI};
            }
            const waypointId = button.getAttribute('data-campus-destination');
            const waypoint = WAYPOINTS[waypointId];
            if (waypoint) {
                const offsets = [[-0.5, 0.35], [0.5, 0.35], [0, -0.3], [-0.6, -0.4], [0.6, -0.4]];
                const [dx, dz] = offsets[slotIndex % offsets.length];
                return {
                    key: `${waypointId}:${slotIndex}`,
                    point: new THREE.Vector3(waypoint.x + dx, 0.06, waypoint.z + dz),
                    room: null,
                    facing: 0,
                };
            }
            const desk = folderViews.find((view) => (
                view.el?.dataset.campusProject === button.dataset.campusProject
                && view.el?.dataset.campusProjectDepartment === button.dataset.campusDepartmentId
            ));
            if (desk) {
                return {key: `desk:${desk.el.dataset.campusProject}`, point: desk.workSpot.clone(), room: desk.room.id, facing: Math.PI, status};
            }
            const room = ROOMS[button.dataset.campusDepartmentId];
            return room
                ? {key: `room:${room.id}`, point: new THREE.Vector3(room.x, 0, room.z), room: room.id, facing: 0}
                : null;
        }

        function startJourney(actor, destination, taskId) {
            const steps = [];
            const pushPoints = (points, room) => points.forEach((point, index) => {
                steps.push({to: point, room: index === points.length - 1 ? room : undefined});
            });
            // Handoff with MAIN MANAGER first: the verified event came from HQ.
            if (coordinator && actor !== coordinator && hqDesk) {
                const meeting = hqDesk.meetingSpot.clone();
                const toHq = roomPath(actor.room, 'hq');
                toHq.forEach((point) => steps.push({to: point}));
                steps.push({to: meeting, room: 'hq'});
                steps.push({pause: MEETING_SECONDS, taskId});
                pushPoints(roomPath('hq', destination.room), destination.room);
            } else {
                pushPoints(roomPath(actor.room, destination.room), destination.room);
            }
            steps.push({to: destination.point, room: destination.room, facing: destination.facing});
            actor.steps = steps;
            actor.mode = 'walk';
        }

        // ── Task routes: amber footprints along up to three verified journeys ──
        const routeGroup = new THREE.Group();
        scene.add(routeGroup);
        const routeDot = new THREE.CircleGeometry(0.075, 8);
        const routeMaterial = new THREE.MeshBasicMaterial({color: 0xe6a23c});
        function renderRoutes(primaryByTask) {
            routeGroup.children.forEach((child) => child.dispose?.());
            routeGroup.clear();
            primaryByTask.forEach(({destination}) => {
                if (!destination || !hqDesk) return;
                const points = [hqDesk.meetingSpot.clone()];
                points.push(...roomPath('hq', destination.room), destination.point.clone());
                const dots = [];
                for (let index = 1; index < points.length; index += 1) {
                    const from = points[index - 1];
                    const to = points[index];
                    const length = from.distanceTo(to);
                    for (let travelled = 0; travelled < length; travelled += 0.42) {
                        dots.push(from.clone().lerp(to, travelled / length));
                    }
                }
                if (!dots.length) return;
                const mesh = new THREE.InstancedMesh(routeDot, routeMaterial, dots.length);
                const matrix = new THREE.Matrix4();
                const rotation = new THREE.Quaternion().setFromEuler(new THREE.Euler(-Math.PI / 2, 0, 0));
                const scale = new THREE.Vector3(1, 1, 1);
                dots.forEach((point, index) => {
                    matrix.compose(point.clone().setY(0.16), rotation, scale);
                    mesh.setMatrixAt(index, matrix);
                });
                routeGroup.add(mesh);
            });
        }

        // ── Sync from the rendered 2D campus ──
        function describeStatus(status, text) {
            return `${STATUS_GLYPHS[status] || '·'} ${text}`;
        }

        // Nobody walks while nobody looks: without frames a journey would wait for its end for ever.
        function lively() {
            return active && !document.hidden && !reducedMotion.matches;
        }

        function sync() {
            const state = campus.dataset.campusState || 'loading';
            const nativeRosterValue = campus.dataset.campusNativeRoster;
            const nativeRosterDeclared = typeof nativeRosterValue === 'string';
            const sessionsDeclared = campus.dataset.campusSessions === 'true';
            if (state === 'loading' && nativeRosterDeclared) {
                actors.forEach((actor) => {
                    actor.suspended = true;
                    actor.steps = [];
                    actor.person.group.visible = false;
                    actor.person.ring.visible = false;
                    actor.label.visible = false;
                    actor.bubble.visible = false;
                });
                deptCard.hidden = true;
                requestRender();
            }
            if (state === 'loading') return;
            if (typeof renderDeptCard === 'function' && deptOpen) setTimeout(renderDeptCard, 0);
            stage.setAttribute('data-campus-3d-live', state);

            let nativeRoster = [];
            if (nativeRosterDeclared) {
                try {
                    const parsed = JSON.parse(nativeRosterValue);
                    if (Array.isArray(parsed)) nativeRoster = parsed;
                } catch (_error) {
                    // A malformed declared roster stays declared but empty: fail closed.
                }
            }
            const nativeRoutes = new Map(nativeRoster.flatMap((agent) => (
                agent
                && typeof agent.routeId === 'string'
                && typeof agent.project === 'string'
                    ? [[agent.routeId, agent.project]]
                    : []
            )));
            residents.forEach((actor) => {
                actor.suspended = nativeRosterDeclared;
                actor.person.group.visible = !nativeRosterDeclared;
                actor.label.visible = !nativeRosterDeclared;
                actor.bubble.visible = false;
                if (nativeRosterDeclared) {
                    actor.steps = [];
                    actor.mode = 'idle';
                    actor.person.ring.visible = false;
                }
            });

            folderViews.forEach((view) => {
                const status = view.el?.dataset.campusProjectStatus || 'idle';
                const live = status !== 'idle';
                const statusText = view.el?.querySelector('[data-campus-project-folder-status]')?.textContent || '';
                view.folder.material.emissive.set(live ? 0xe6a23c : 0x000000);
                view.folder.material.emissiveIntensity = live ? 0.9 : 0;
                setLabelText(view.label, view.el?.dataset.campusProjectLabel || '', live ? describeStatus(status, statusText) : statusText);
                view.label.el.classList.toggle('is-live', live);
            });

            const buttons = Array.from(campus.querySelectorAll('[data-campus-live-agent]'))
                .filter((button) => button.dataset.campusAgentId && button.dataset.campusTaskId);
            const wanted = new Map();
            buttons.forEach((button) => {
                const routeId = button.dataset.campusRouteId;
                if (nativeRosterDeclared) {
                    if (
                        !routeId
                        || !nativeRoutes.has(routeId)
                        || nativeRoutes.get(routeId) !== button.dataset.campusProject
                    ) return;
                    wanted.set(`route:${routeId}`, button);
                    return;
                }
                wanted.set(`${button.dataset.campusTaskId}|${button.dataset.campusAgentId}`, button);
            });

            // Beyond four sessions per room on average, reserve more space between tap targets.
            labelsEl.classList.toggle('is-crowded', sessionsDeclared && wanted.size > 4 * Object.keys(ROOMS).length);
            if (!sessionsDeclared || campus.dataset.campusSessionsStale === 'true') {
                actors.filter((actor) => actor.leaving).forEach(removeActor);
            }
            liveActors.forEach((actor, key) => {
                if (wanted.has(key)) return;
                liveActors.delete(key);
                if (residents.get(actor.agentId) === actor) {
                    // Stale, empty or finished: the resident is simply back at their desk.
                    actor.status = null;
                    actor.destinationKey = null;
                    actor.taskId = null;
                    actor.routeId = null;
                    actor.projectLabel = null;
                    actor.button = null;
                    actor.room = actor.homeRoom;
                    actor.mode = 'idle';
                    placeActor(actor, actor.home, actor.homeFacing);
                } else {
                    // Only a chat that closed in front of Max walks out. After a sign-out nothing stays behind.
                    const calm = sessionsDeclared && campus.dataset.campusSessionsStale !== 'true';
                    if (actor.session && calm && lively() && ROOMS[actor.room]) leaveRoom(actor);
                    else removeActor(actor);
                }
            });

            let arrivals = 0;
            const slotCounters = {};
            const primaryByTask = new Map();
            wanted.forEach((button, key) => {
                const agentId = button.dataset.campusAgentId;
                const status = button.dataset.campusStatus;
                let actor = liveActors.get(key);
                if (!actor) {
                    const resident = residents.get(agentId);
                    const residentBusy = Array.from(liveActors.values()).includes(resident);
                    actor = resident && !residentBusy ? resident : createActor(agentId, residentInfo(agentId));
                    if (actor !== resident) {
                        actor.room = actor.homeRoom;
                        actor.home = resident ? resident.home.clone() : new THREE.Vector3();
                        placeActor(actor, resident ? resident.position : actor.home, 0);
                    }
                    liveActors.set(key, actor);
                }
                const isSession = Boolean(button.dataset.campusSession);
                const slotKey = isSession
                    ? `session:${button.dataset.campusDepartmentId}`
                    : button.getAttribute('data-campus-destination');
                slotCounters[slotKey] = (slotCounters[slotKey] || 0) + 1;
                const destination = destinationFor(button, slotCounters[slotKey] - 1);
                actor.button = button;
                actor.taskId = button.dataset.campusTaskId;
                actor.routeId = button.dataset.campusRouteId || null;
                actor.projectLabel = nativeRosterDeclared
                    ? nativeRoutes.get(actor.routeId) || null
                    : null;
                actor.suspended = false;
                actor.person.group.visible = true;
                actor.label.visible = true;
                const role = button.querySelector('strong')?.textContent || actor.name;
                const statusText = button.querySelector('.campus-agent-status')?.textContent || '';
                const actorLabel = actor.projectLabel ? `${actor.projectLabel} · ${role}` : role;
                actor.session = isSession;
                // An old picture asks for nothing: the question may be answered by now.
                const old = isSession && campus.dataset.campusSessionsStale === 'true';
                actor.asks = isSession && status === 'waiting' && !old;
                if (isSession) {
                    setLabelText(actor.label, role, statusText);
                    actor.label.el.classList.add('is-session', `is-${agentId.toLowerCase()}`);
                    setLabelText(actor.bubble, 'Нужен твой ответ');
                    actor.bubble.el.classList.add('is-ask');
                    // On a small stage the name itself says it waits: a bubble would hide the name behind.
                    actor.bubble.spares = true;
                    actor.label.el.classList.toggle('is-waiting', actor.asks);
                } else {
                    setLabelText(actor.label, actorLabel, describeStatus(status, statusText));
                }
                actor.label.el.dataset.clickable = 'true';
                actor.label.el.classList.add('is-live');
                const verifiedActivity = !nativeRosterDeclared || status === 'running';
                actor.person.ring.visible = (verifiedActivity && !old) || actor.asks;
                if (actor.asks) {
                    actor.person.ring.material.color.setHex(0xe6a23c);
                } else if (isSession) {
                    actor.person.ring.material.color.setHex(0x5fae74);
                } else if (verifiedActivity) {
                    actor.person.ring.material.color.setHex(STATUS_COLORS[status] || 0xe6a23c);
                }
                if (!destination) return;
                if (isSession) {
                    actor.spot = destination.point.clone();
                    actor.chatRoom = destination.room;
                    actor.label.row = destination.row;
                    actor.label.front = destination.front;
                    actor.bubble.el.classList.toggle('is-front', destination.front);
                    if (!actor.person.laptop) giveLaptop(actor);
                    if (moveSession(actor, destination, status, old, arrivals)) arrivals += 1;
                    actor.status = status;
                    actor.destinationKey = destination.key;
                    return;
                }
                const changed = actor.destinationKey !== destination.key || actor.status !== status;
                const moving = button.dataset.campusMoving === 'true' && !reducedMotion.matches;
                if (changed && moving && actor !== coordinator) {
                    startJourney(actor, destination, actor.taskId);
                } else if (changed) {
                    placeActor(actor, destination.point, destination.facing);
                    actor.room = destination.room;
                }
                if (!actor.steps.length) actor.mode = 'arrived';
                actor.status = status;
                actor.destinationKey = destination.key;

                const taskId = actor.taskId;
                const current = primaryByTask.get(taskId);
                const rank = ROUTE_PRECEDENCE.indexOf(status);
                // Cap new tasks at three lanes, but let a known task take a higher-precedence event.
                if (
                    verifiedActivity
                    && !isSession
                    && agentId !== 'COORDINATOR'
                    && (current ? rank < current.rank : primaryByTask.size < 3)
                ) {
                    primaryByTask.set(taskId, {rank, destination});
                }
            });

            residents.forEach((actor) => {
                if (Array.from(liveActors.values()).includes(actor)) return;
                // Among live sessions the residents only keep the empty rooms, and they stand still.
                const emptyRoom = sessionsDeclared && !Array.from(wanted.values())
                    .some((button) => button.dataset.campusDepartmentId === actor.homeRoom);
                if (nativeRosterDeclared && !emptyRoom) {
                    actor.suspended = true;
                    actor.person.group.visible = false;
                    actor.label.visible = false;
                    actor.bubble.visible = false;
                    actor.steps = [];
                    actor.button = null;
                    actor.routeId = null;
                    actor.projectLabel = null;
                    return;
                }
                actor.suspended = false;
                actor.person.group.visible = true;
                actor.label.visible = true;
                const managerStatus = actor === coordinator
                    ? campus.querySelector('[data-campus-manager-status]')?.textContent
                    : null;
                setLabelText(actor.label, actor.name, sessionsDeclared && !managerStatus ? (campus.dataset.campusRoomCaption || 'нет данных о чатах') : `· ${(managerStatus || 'ожидает задач').trim()}`);
                if (emptyRoom) placeActor(actor, actor.home, actor.homeFacing);
                actor.label.el.classList.remove('is-live');
                delete actor.label.el.dataset.clickable;
                actor.person.ring.visible = false;
            });

            // Chats take the coordinator's place, not its status: the sign of the room and its card keep it.
            managerLine = sessionsDeclared && coordinator?.suspended
                ? (campus.querySelector('[data-campus-manager-status]')?.textContent || '').trim()
                : '';
            const hqSign = labels.find((label) => label.roomId === 'hq');
            if (hqSign) setLabelText(hqSign, hqSign.el.querySelector('strong')?.textContent || 'hq', managerLine && `координатор: ${managerLine}`);

            renderRoutes(primaryByTask);
            stage.setAttribute('data-campus-3d-agents', String(liveActors.size));
            requestRender();
        }

        // ── Motion (only verified active/testing work moves) ──
        const scratch = new THREE.Vector3();
        // A working session walks to and fro by its own spot and types on its laptop in between.
        const PACE = 0.55;
        function pace(actor, time) {
            const spot = actor.spot;
            if (!spot) return;
            actor.paceAt ??= time + Math.random() * 1.5;
            if (time < actor.paceAt) return;
            if (!actor.typing && Math.random() < 0.6) {
                actor.typing = 2.5 + Math.random() * 3.5;
                actor.facing = 0;
                actor.paceAt = time + actor.typing;
                return;
            }
            actor.typing = 0;
            actor.paceSide = actor.paceSide === 1 ? -1 : 1;
            actor.steps = [{
                to: spot.clone().add(new THREE.Vector3(actor.paceSide * PACE * (0.6 + Math.random() * 0.4), 0, (Math.random() - 0.5) * 0.4)),
                stroll: true,
                facing: 0,
            }];
            actor.paceAt = time + 1.4 + Math.random() * 1.2;
        }
        function advanceActors(dt, time) {
            let animating = false;
            actors.forEach((actor) => {
                actor.bubble.visible = false;
            });
            actors.forEach((actor) => {
                if (actor.suspended) {
                    actor.steps = [];
                    actor.bubble.visible = false;
                    return;
                }
                // Mark 2026-10-23: people at rest stroll a little inside their own room now and then.
                // Their label still says they wait for tasks; only verified events send them elsewhere.
                // Among live sessions nobody strolls for nothing: there walking means working.
                const stale = campus.dataset.campusSessionsStale === 'true';
                if (actor.asks) actor.bubble.visible = true;
                if (actor.session && stale) actor.steps = [];
                if (actor.session && actor.status === 'running' && !stale && !actor.steps.length) pace(actor, time);
                if (campus.dataset.campusSessions !== 'true' && actor.mode === 'idle' && !actor.meeting && actor !== coordinator && !actor.steps.length && actor.room === actor.homeRoom && actor.home && ROOMS[actor.homeRoom]) {
                    actor.strollAt = actor.strollAt || time + 4 + Math.random() * 10;
                    if (time >= actor.strollAt) {
                        const room = ROOMS[actor.homeRoom];
                        const away = actor.position.distanceTo(actor.home) > 0.2;
                        const point = away ? actor.home.clone() : new THREE.Vector3(
                            THREE.MathUtils.clamp(actor.home.x + (Math.random() - 0.5) * room.w * 0.45, room.x - room.w * 0.36, room.x + room.w * 0.36),
                            0,
                            THREE.MathUtils.clamp(actor.home.z + (Math.random() - 0.5) * room.d * 0.3, room.z - room.d * 0.3, room.z + room.d * 0.3));
                        actor.steps = [{to: point, stroll: true, facing: away ? actor.homeFacing : undefined}];
                        actor.strollAt = time + 7 + Math.random() * 12;
                    }
                }
                const step = actor.steps[0];
                if (step && step.wait !== undefined) {
                    animating = true;
                    step.wait -= dt;
                    if (step.wait <= 0) actor.steps.shift();
                } else if (step && step.pause !== undefined) {
                    animating = true;
                    actor.mode = 'meet';
                    step.pause -= dt;
                    if (coordinator) {
                        actor.facing = Math.atan2(coordinator.position.x - actor.position.x, coordinator.position.z - actor.position.z);
                        coordinator.facing = actor.facing + Math.PI;
                        coordinator.meeting = true;
                        coordinator.bubble.visible = true;
                        setLabelText(coordinator.bubble, `⇄ ${step.taskId || ''}`);
                    }
                    actor.bubble.visible = true;
                    setLabelText(actor.bubble, `⇄ ${step.taskId || ''}`);
                    if (step.pause <= 0) {
                        actor.steps.shift();
                        if (coordinator) {
                            coordinator.meeting = false;
                            coordinator.facing = coordinator.homeFacing;
                        }
                    }
                } else if (step) {
                    animating = true;
                    actor.mode = step.stroll ? 'stroll' : 'walk';
                    scratch.copy(step.to).sub(actor.position).setY(0);
                    const distance = scratch.length();
                    const travel = WALK_SPEED * (step.stroll ? 0.28 : 1) * dt;
                    if (distance > 0.001) {
                        actor.facing = Math.atan2(scratch.x, scratch.z);
                    }
                    if (distance <= travel) {
                        actor.position.copy(step.to);
                        if (step.room !== undefined) actor.room = step.room;
                        if (step.facing !== undefined) actor.facing = step.facing;
                        actor.steps.shift();
                    } else {
                        actor.position.addScaledVector(scratch.normalize(), travel);
                    }
                    actor.phase += dt * (step.stroll ? 6 : 11);
                }
                if (!actor.steps.length) actor.travelling = false;
                if (!actor.steps.length && actor.mode === 'stroll') actor.mode = 'idle';
                if (actor.cheer && !actor.steps.length) {
                    actor.cheer = Math.max(0, actor.cheer - dt);
                    if (!actor.cheer) stopCheering(actor);
                }
                if (!actor.steps.length && actor.mode !== 'idle') {
                    actor.mode = 'arrived';
                }
                // Breathing, blinking and looking around keep the room alive.
                if (actor.mode === 'idle' || actor.mode === 'arrived' || actor.mode === 'meet') animating = true;
                const working = actor.mode === 'arrived' && !actor.session
                    && (actor.status === 'active' || actor.status === 'testing' || actor.status === 'running');
                if (working) {
                    animating = true;
                    actor.phase += dt * 10;
                }
                poseActor(actor, working, time, dt);
            });
            return animating;
        }

        function poseActor(actor, working, time, dt = 0) {
            const {group, body, legs, arms, head, laptop} = actor.person;
            group.position.copy(actor.position);
            group.position.y += 0.105;
            // People turn, they do not flip: the shortest way round, in about a third of a second.
            const turn = Math.atan2(Math.sin(actor.facing - group.rotation.y), Math.cos(actor.facing - group.rotation.y));
            group.rotation.y = dt ? group.rotation.y + turn * Math.min(1, dt * 9) : actor.facing;
            const waitsAtDoor = actor.steps[0]?.wait !== undefined;
            const walking = (actor.mode === 'walk' || actor.mode === 'stroll') && !waitsAtDoor && !reducedMotion.matches;
            group.visible = !waitsAtDoor && !actor.suspended;
            const swing = walking ? Math.sin(actor.phase) * (actor.mode === 'stroll' ? 0.27 : 0.47) : 0;
            // A bent trailing knee lifts the shoe during its return. Both feet plant at rest.
            actor.person.knees.forEach((knee, i) => {
                const lift = Math.max(0, Math.cos(actor.phase) * (i ? 1 : -1));
                knee.rotation.x = walking ? 0.09 + lift * (actor.mode === 'stroll' ? 0.41 : 0.76) : 0;
            });
            legs[0].rotation.x = swing - actor.person.knees[0].rotation.x * 0.46;
            legs[1].rotation.x = -swing - actor.person.knees[1].rotation.x * 0.46;
            arms[0].rotation.x = -swing * 0.8;
            arms[1].rotation.x = swing * 0.8;
            body.position.y = walking ? -0.084 * Math.sin(actor.phase) ** 2 : 0;
            // The weight goes from foot to foot.
            body.rotation.z = walking ? Math.sin(actor.phase) * 0.05 : 0;
            arms[0].rotation.z = -0.12;
            head.rotation.y = 0;
            head.rotation.x = 0;
            const calm = !reducedMotion.matches;
            const typing = calm && !walking && actor.typing > 0 && actor.session && actor.status === 'running'
                && campus.dataset.campusSessionsStale !== 'true';
            if (laptop) laptop.visible = typing;
            actor.person.wrists.forEach((wrist, i) => {
                wrist.rotation.x = typing ? 0.26 + Math.sin(time * 16 + i * 2.3) * 0.14 : 0;
            });
            for (const elbow of actor.person.elbows) elbow.rotation.x = walking ? -0.43 : -0.16;
            const {seed} = actor;
            body.scale.y = calm && !walking ? 1 + Math.sin(time * 2.1 + seed) * 0.012 : 1;
            const blink = calm && ((time + seed) % 3.6) < 0.12;
            (actor.person.eyes || []).forEach((eye) => { eye.scale.y = blink ? 0.12 : 1; });
            const talking = actor.mode === 'meet' || actor.meeting;
            if (calm && !walking && !talking) head.rotation.y = Math.sin(time * 0.45 + seed) * 0.4;
            if (calm && talking) {
                // Talking: a nod and a hand that explains.
                head.rotation.x = Math.sin(time * 5 + seed) * 0.08;
                arms[1].rotation.x = -0.9 + Math.sin(time * 6 + seed) * 0.35;
                arms[1].rotation.z = 0.35;
                if (actor.person.mouth) actor.person.mouth.scale.y = 1 + Math.abs(Math.sin(time * 12)) * 0.8;
            } else {
                arms[1].rotation.z = 0.12;
                if (actor.person.mouth) actor.person.mouth.scale.y = 1;
            }
            if (working && !reducedMotion.matches) {
                arms[0].rotation.x = -1.05 + Math.sin(actor.phase * 1.3) * 0.14;
                arms[1].rotation.x = -1.05 + Math.sin(actor.phase * 1.3 + 1.8) * 0.14;
                head.rotation.y = Math.sin(time * 0.9) * 0.18;
            } else if (typing) {
                arms[0].rotation.x = arms[1].rotation.x = -0.19;
                actor.person.elbows[0].rotation.x = -1.32 + Math.sin(time * 13 + seed) * 0.055;
                actor.person.elbows[1].rotation.x = -1.32 + Math.sin(time * 11 + seed + 1.8) * 0.055;
                arms[0].rotation.z = 0.18;
                arms[1].rotation.z = -0.18;
                head.rotation.x = 0.22 + Math.sin(time * 1.3 + seed) * 0.05;
                head.rotation.y = Math.sin(time * 1.1 + seed) * 0.12;
            } else if (actor.cheer && !walking) {
                // Finished: both hands up and three hops.
                const passed = CHEER_SECONDS - actor.cheer;
                body.position.y = Math.abs(Math.sin(passed * Math.PI * 1.5)) * 0.22;
                arms[0].rotation.x = arms[1].rotation.x = -2.8 + Math.sin(passed * 14) * 0.15;
                arms[0].rotation.z = -0.35;
                arms[1].rotation.z = 0.35;
                head.rotation.y = 0;
            } else if (actor.asks && calm && !walking) {
                // A raised hand that waves: this one waits for Max. Now and then on tiptoe.
                arms[1].rotation.x = -2.33;
                actor.person.elbows[1].rotation.x = -0.76;
                arms[1].rotation.z = 0.15 + Math.sin(time * 5 + seed) * 0.32;
                body.position.y = Math.max(0, Math.sin(time * 1.6 + seed) - 0.6) * 0.16;
                head.rotation.y = Math.sin(time * 0.8 + seed) * 0.15;
            } else if (actor.mode === 'arrived' && actor.status && actor.status !== 'done' && !actor.session) {
                arms[0].rotation.x = -0.35;
                arms[1].rotation.x = -0.35;
            }
            if (actor.confetti) actor.confetti.visible = !walking;
            if (actor.confetti?.visible) {
                const passed = CHEER_SECONDS - actor.cheer;
                actor.confetti.children.forEach((piece) => {
                    const {x, z, up, spin} = piece.userData.fly;
                    piece.position.set(x * passed * 1.4, Math.max(0.16, 1.7 + up * passed - 2.6 * passed * passed), z * passed * 1.4);
                    piece.rotation.set(passed * spin, passed * spin * 0.7, 0);
                });
            }
        }

        // ── Camera, picking and frame scheduling ──
        function updateCamera() {
            const width = stage.clientWidth || 1;
            const height = stage.clientHeight || 1;
            const aspect = width / height;
            // Portrait stages turn the campus a quarter so the long boulevard
            // runs down the screen instead of shrinking to fit the width.
            const narrow = aspect < 1.1;
            narrowStage = narrow;
            motto.visible = !narrow;
            portraitMotto.visible = narrow;
            const azimuth = view.azimuth + (narrow ? Math.PI / 2 - defaultView.azimuth : 0);
            const elevation = narrow ? Math.max(view.elevation, 1.12) : view.elevation;
            const halfFov = THREE.MathUtils.degToRad(camera.fov / 2);
            let distance = narrow
                ? Math.max(23 / (2 * Math.tan(halfFov) * aspect), 31.5 / (2 * Math.tan(halfFov)))
                : 38.6 * Math.pow(Math.max(1, 1.78 / aspect), 0.95);
            // Fit the occupied floor as the camera turns. A desk behind the near edge otherwise
            // loses its tap target between pointer-down and pointer-up when its occupant arrives.
            const sin = Math.sin(azimuth);
            const cos = Math.cos(azimuth);
            const rise = Math.sin(elevation);
            const run = Math.cos(elevation);
            const slope = Math.tan(halfFov);
            for (const room of Object.values(ROOMS)) {
                for (const side of [-1, 1]) {
                    const x = room.x + side * room.w / 2 - lookTarget.x;
                    for (const z of [room.farZ, room.nearZ]) {
                        const along = x * sin + z * cos;
                        const across = x * cos - z * sin;
                        const depth = along * run + 1.2 * rise;
                        const vertical = 1.2 * run - along * rise;
                        distance = Math.max(distance, depth + Math.max(Math.abs(across) / aspect, Math.abs(vertical)) / slope);
                    }
                }
            }
            // The camera backs away on a narrow screen. Keep the haze beyond the desks.
            scene.fog.near = Math.max(46, distance + 8);
            scene.fog.far = scene.fog.near + 44;
            camera.aspect = aspect;
            const planar = Math.cos(elevation) * distance;
            camera.position.set(
                lookTarget.x + Math.sin(azimuth) * planar,
                Math.sin(elevation) * distance,
                lookTarget.z + Math.cos(azimuth) * planar,
            );
            camera.lookAt(lookTarget);
            camera.updateProjectionMatrix();
            smallStage = narrow || width < 1000;
            labelsEl.classList.toggle('is-compact', width < 720);
            labelsEl.classList.toggle('is-small', smallStage);
        }

        const projected = new THREE.Vector3();
        let focusAnchor = null;
        // Who stays and who steps aside when names meet.
        function labelRank({el}) {
            const order = ['is-waiting', 'is-session', 'is-bubble', 'is-department', 'is-live', 'is-waypoint'];
            const rank = order.findIndex((name) => el.classList.contains(name));
            return rank < 0 ? order.length : rank;
        }
        // The shifts to try, the cheapest first. A name stays close to its figure; the sign of a room goes
        // further aside, to the boulevard, or down into its room.
        function labelShifts(reach, up, down, step, aside) {
            const shifts = [];
            for (let dx = -reach; dx <= reach; dx += 8) {
                for (let dy = -up; dy <= down; dy += step) shifts.push({dx, dy, cost: Math.abs(dx) * aside + Math.abs(dy)});
            }
            return shifts.sort((a, b) => a.cost - b.cost);
        }
        const NAME_SHIFTS = labelShifts(48, 32, 32, 4, 0.8);
        // Further out, for a name that would otherwise cover another one.
        const NAME_FAR_SHIFTS = labelShifts(96, 64, 64, 8, 0.8).filter(({dx, dy}) => Math.abs(dx) > 48 || Math.abs(dy) > 32);
        const SIGN_SHIFTS = labelShifts(96, 3, 30, 3, 0.35);
        // Further out, for a sign that would otherwise lie under names: still by its own room, the rest of the price sees to that.
        const SIGN_FAR_SHIFTS = labelShifts(144, 48, 96, 6, 0.35).filter(({dx, dy}) => Math.abs(dx) > 96 || dy < -3 || dy > 30);
        // Both are asked thousands of times a frame while the campus turns, so they make no arrays.
        function insideRoom(corners, x, y) {
            let turn = 0;
            for (let index = 0; index < corners.length; index += 1) {
                const [ax, ay] = corners[index];
                const [bx, by] = corners[(index + 1) % corners.length];
                const side = (bx - ax) * (y - ay) - (by - ay) * (x - ax);
                if (side === 0 || (turn && (side > 0) !== (turn > 0))) return false;
                turn = side;
            }
            return true;
        }
        function awayFromRoom(corners, x, y) {
            if (insideRoom(corners, x, y)) return 0;
            let least = Infinity;
            for (let index = 0; index < corners.length; index += 1) {
                const [ax, ay] = corners[index];
                const [bx, by] = corners[(index + 1) % corners.length];
                const along = ((x - ax) * (bx - ax) + (y - ay) * (by - ay)) / ((bx - ax) ** 2 + (by - ay) ** 2 || 1);
                const part = Math.min(1, Math.max(0, along));
                least = Math.min(least, Math.hypot(x - ax - (bx - ax) * part, y - ay - (by - ay) * part));
            }
            return least;
        }
        function homeOf(actor) {
            return actor.chatRoom || actor.homeRoom;
        }
        function placesInside([farLeft, farRight, nearRight, nearLeft], w, h) {
            const between = (a, b, part) => a + (b - a) * part;
            return [0.1, 0.3, 0.5, 0.7, 0.9].flatMap((down) => [0.3, 0.5, 0.7].map((across) => [0, 1].map((axis) => between(
                between(farLeft[axis], farRight[axis], across), between(nearLeft[axis], nearRight[axis], across), down,
            )))).map(([x, y]) => [x - w / 2, y - h / 2]);
        }
        // Each place has a price: names that meet, a name on somebody else's figure, a sign in another room.
        // So a name in a crowd, or in a turned campus, takes the least bad place and never tells a lie for a free one.
        function tidyLabels(placed, width, height, people, rooms, moving = false) {
            placed.forEach((item) => {
                item.left = item.x - item.w / 2;
                if (item.away) return;
                // Whoever stays is seen whole.
                item.left = Math.min(Math.max(item.left, 2), Math.max(2, width - item.w - 2));
                item.top = Math.min(Math.max(item.top, 2), Math.max(2, height - item.h - 2));
                item.home = {left: item.left, top: item.top};
            });
            const order = placed.filter((item) => !item.away)
                .map((item) => ({item, rank: labelRank(item.label)})).sort((a, b) => a.rank - b.rank)
                .map(({item}) => item);
            // Where each room lies on the stage, to skip the rooms a place cannot reach.
            rooms.forEach((room) => {
                const xs = room.corners.map(([x]) => x);
                const ys = room.corners.map(([, y]) => y);
                room.box = {left: Math.min(...xs), right: Math.max(...xs), top: Math.min(...ys), bottom: Math.max(...ys)};
            });
            // How much of a box lies under the others together: the exact area, cut on their edges.
            const under = (box, all) => {
                const right = box.left + box.w;
                const bottom = box.top + box.h;
                const cover = [];
                for (const one of all) {
                    if (one === box) continue;
                    const l = Math.max(box.left, one.left);
                    const r = Math.min(right, one.left + one.w);
                    const t = Math.max(box.top, one.top);
                    const b = Math.min(bottom, one.top + one.h);
                    if (r > l && b > t) cover.push([l, r, t, b]);
                }
                if (!cover.length) return 0;
                // Together they cannot hide more than they cover one by one: a little is told without counting.
                const most = cover.reduce((sum, [l, r, t, b]) => sum + (r - l) * (b - t), 0) / (box.w * box.h);
                if (most <= 0.4 || cover.length === 1) return Math.min(1, most);
                const xs = [...new Set(cover.flatMap(([l, r]) => [l, r]))].sort((a, b) => a - b);
                const ys = [...new Set(cover.flatMap(([, , t, b]) => [t, b]))].sort((a, b) => a - b);
                let area = 0;
                for (let i = 1; i < xs.length; i += 1) {
                    const mx = (xs[i - 1] + xs[i]) / 2;
                    for (let j = 1; j < ys.length; j += 1) {
                        const my = (ys[j - 1] + ys[j]) / 2;
                        if (cover.some(([l, r, t, b]) => mx > l && mx < r && my > t && my < b)) {
                            area += (xs[i] - xs[i - 1]) * (ys[j] - ys[j - 1]);
                        }
                    }
                }
                return area / (box.w * box.h);
            };
            const touching = (list, left, right, top, bottom) => list.filter((one) => one.left < right && one.left + one.w > left
                && one.top < bottom && one.top + one.h > top);
            const settle = (item, others, from) => {
                const {w, h, label, home} = item;
                const sign = Boolean(label.roomId);
                const aside = sign ? 0.35 : 0.8;
                const own = sign && rooms.find((room) => room.id === label.roomId);
                const otherRooms = sign ? rooms.filter((room) => room.id !== label.roomId) : [];
                const inside = own ? placesInside(own.corners, w, h) : [];
                // A chat name stays over its own department: a room it does not already hang over is no place for it.
                const mine = !sign && label.actor ? homeOf(label.actor) : null;
                const ownRoom = mine && rooms.find((room) => room.id === mine);
                const foreign = ownRoom ? rooms.filter((room) => room.id !== mine) : [];
                // Under the feet of a figure at the front of its room may already be the next one: there it goes no deeper.
                const homeAway = ownRoom ? awayFromRoom(ownRoom.corners, home.left + w / 2, home.top + h / 2) : 0;
                const homeIn = foreign.filter((room) => insideRoom(room.corners, home.left + w / 2, home.top + h / 2));
                // Where it stood a moment ago is tried first: the search ends sooner, and a turning campus does not shuffle.
                const start = from ? {dx: item.left - home.left, dy: item.top - home.top, inside: item.inside} : label.last;
                let near = [];
                let strangers = [];
                // Only those who may meet one of its places are counted.
                const look = (reach, up, down) => {
                    let left = home.left - reach;
                    let right = home.left + w + reach;
                    let top = home.top - up;
                    let bottom = home.top + h + down;
                    const take = (x, y) => {
                        left = Math.min(left, x);
                        right = Math.max(right, x + w);
                        top = Math.min(top, y);
                        bottom = Math.max(bottom, y + h);
                    };
                    inside.forEach(([x, y]) => take(x, y));
                    if (start) take(home.left + start.dx, home.top + start.dy);
                    near = touching(others, left - 1, right + 1, top - 1, bottom + 1);
                    strangers = !sign && !label.actor ? [] : people.filter((one) => (sign || one.actor !== label.actor)
                        && one.x > left - 2 && one.x < right + 2 && one.y > top - 2 && one.y < bottom + 2);
                };
                // Counting stops as soon as the place is worse than the best one so far.
                const price = (x, y, limit) => {
                    let sum = 0;
                    let coverSum = 0;
                    let pressed = null;
                    for (const one of near) {
                        const across = Math.min(x + w, one.left + one.w) - Math.max(x, one.left) + 1;
                        const along = Math.min(y + h, one.top + one.h) - Math.max(y, one.top) + 1;
                        if (across <= 0 || along <= 0) continue;
                        sum += 120 + across * along * 0.2;
                        coverSum += across * along / (w * h);
                        if (across * along / (one.w * one.h) > 0.2) (pressed ||= []).push(one);
                        // A name mostly under another one says nothing: whoever covers it pays for every hidden letter.
                        const covered = across * along / Math.min(w * h, one.w * one.h);
                        if (covered > 0.5) sum += (covered - 0.5) * 4000;
                        // The middle of a name is where a finger goes: neither may take it from the other.
                        const apart = Math.abs(x + w / 2 - one.left - one.w / 2);
                        const below = Math.abs(y + h / 2 - one.top - one.h / 2);
                        if (apart < 4 && below < 4) sum += 1000000;
                        else if (apart < Math.max(w, one.w) / 2 + 2 && below < Math.max(h, one.h) / 2 + 2) sum += 700;
                        if (sum >= limit) return sum;
                    }
                    // Two names may each cover a little of a third and together most of it: counted on its whole area.
                    if (coverSum > 0.4) sum += Math.max(0, under({left: x, top: y, w, h}, near) - 0.4) * 4000;
                    if (!sign && pressed) {
                        const here = {left: x, top: y, w, h};
                        pressed.forEach((one) => { sum += Math.max(0, under(one, [...near, here]) - 0.4) * 4000; });
                    }
                    if (sum >= limit) return sum;
                    for (const one of strangers) {
                        if (one.x > x - 2 && one.x < x + w + 2 && one.y > y - 2 && one.y < y + h + 2) {
                            // A name on somebody in another room is worse: it moves the chat to another department.
                            sum += (sign ? 100 : one.room === homeOf(label.actor) ? 250 : 500) * (one.share ?? 1);
                            if (one.core && !sign && one.room !== homeOf(label.actor)) sum += 2000;
                        }
                    }
                    if (sum >= limit) return sum;
                    const middleX = x + w / 2;
                    const middleY = y + h / 2;
                    for (const room of foreign) {
                        const {box} = room;
                        if (x + w < box.left || x > box.right || y + h < box.top || y > box.bottom) continue;
                        const there = insideRoom(room.corners, middleX, middleY);
                        if (homeIn.includes(room)) {
                            if (there) sum += Math.max(0, awayFromRoom(ownRoom.corners, middleX, middleY) - homeAway) * 20;
                            continue;
                        }
                        if (there) sum += 3000;
                        for (const [across, down] of [[0.1, 0.5], [0.9, 0.5]]) {
                            if (insideRoom(room.corners, x + w * across, y + h * down)) sum += 300;
                        }
                    }
                    if (sum >= limit) return sum;
                    const afar = own ? awayFromRoom(own.corners, middleX, middleY) : 0;
                    for (const room of otherRooms) {
                        const {box} = room;
                        // However crowded it is, a sign never stands in another room, nor by it: its own one is nearer.
                        // A room whose box is already further than its own one needs no exact count.
                        const gap = Math.hypot(Math.max(box.left - middleX, 0, middleX - box.right),
                            Math.max(box.top - middleY, 0, middleY - box.bottom));
                        const close = own && !afar ? 1 : gap > 0 && gap > afar - 6 ? gap : awayFromRoom(room.corners, middleX, middleY);
                        if (!close) sum += 1000000;
                        else if (afar > close + 6) sum += 100000;
                        if (sum >= limit) return sum;
                        if (x + w < box.left || x > box.right || y + h < box.top || y > box.bottom) continue;
                        for (const [across, down] of [[0.1, 0.5], [0.5, 0.2], [0.5, 0.8], [0.9, 0.5]]) {
                            if (insideRoom(room.corners, x + w * across, y + h * down)) sum += 400;
                        }
                    }
                    return sum;
                };
                const fits = (x, y) => x >= 2 && y >= 2 && x + w <= width - 2 && y + h <= height - 2;
                // A place is plainly wrong when it covers another name, takes its middle, or stands on somebody
                // of another department: no slack for that.
                const hides = (x, y) => near.some((one) => {
                    const across = Math.min(x + w, one.left + one.w) - Math.max(x, one.left) + 1;
                    const along = Math.min(y + h, one.top + one.h) - Math.max(y, one.top) + 1;
                    return across > 0 && along > 0 && (across * along / Math.min(w * h, one.w * one.h) > 0.5
                        || (Math.abs(x + w / 2 - one.left - one.w / 2) < Math.max(w, one.w) / 2 + 2
                            && Math.abs(y + h / 2 - one.top - one.h / 2) < Math.max(h, one.h) / 2 + 2));
                });
                const buries = (x, y) => {
                    const here = {left: x, top: y, w, h};
                    return near.some((one) => {
                        const across = Math.min(x + w, one.left + one.w) - Math.max(x, one.left);
                        const along = Math.min(y + h, one.top + one.h) - Math.max(y, one.top);
                        return across > 0 && along > 0 && across * along / (one.w * one.h) > 0.2
                            && under(one, [...near, here]) > 0.4;
                    });
                };
                // Whoever stood still was there first: it does not move for a name that came over it, nor for a
                // middle that came near its own; only more than half hidden by what is drawn over it moves it.
                const over = () => near.filter((one) => +one.depth > +item.depth);
                const serious = (x, y) => (from === 'stay'
                    ? under({left: x, top: y, w, h}, over()) > 0.5
                    : hides(x, y) || under({left: x, top: y, w, h}, near) > 0.4 || buries(x, y))
                    || (!sign && strangers.some((one) => one.core && one.room !== homeOf(label.actor)
                        && one.x > x - 2 && one.x < x + w + 2 && one.y > y - 2 && one.y < y + h + 2));
                let best;
                const tryPlace = (x, y, cost, within) => {
                    if (cost >= best.total || !fits(x, y)) return;
                    const total = cost + price(x, y, best.total - cost);
                    if (total < best.total) best = {left: x, top: y, total, inside: within};
                };
                const walk = (list) => {
                    for (const {dx, dy, cost} of list) {
                        if (cost >= best.total) break;
                        tryPlace(home.left + dx, home.top + dy, cost, false);
                    }
                };
                // The last check needs only who meets the place it already has.
                if (from === 'fix' || from === 'stay') {
                    near = touching(others, item.left - 1, item.left + w + 1, item.top - 1, item.top + h + 1);
                    strangers = sign || !label.actor ? [] : people.filter((one) => one.actor !== label.actor && one.core
                        && one.x > item.left - 2 && one.x < item.left + w + 2 && one.y > item.top - 2 && one.y < item.top + h + 2);
                    if (fits(item.left, item.top) && !serious(item.left, item.top)) return false;
                }
                look(sign ? 96 : 48, sign ? 3 : 32, sign ? 30 : 32);
                best = {left: home.left, top: home.top, total: price(home.left, home.top, Infinity), inside: false};
                if (start) {
                    const cost = start.inside ? 90 + Math.hypot(start.dx, start.dy) * 0.3 : Math.abs(start.dx) * aside + Math.abs(start.dy);
                    if (from && fits(item.left, item.top)) {
                        // Nobody came into its way since it chose: the place it has is still the best one.
                        // Riding along with a turning campus, it puts up with a little worse before it looks again.
                        const total = cost + price(item.left, item.top, Infinity);
                        if (from === 'ride' && total <= item.base + 100 && !serious(item.left, item.top)) {
                            item.total = total;
                            return false;
                        }
                        if (from === 'here' && total <= item.total + 0.01) return false;
                    }
                    tryPlace(home.left + start.dx, home.top + start.dy, cost, Boolean(start.inside));
                }
                walk(sign ? SIGN_SHIFTS : NAME_SHIFTS);
                // In a turned campus the whole strip above a room may belong to another one: then the sign goes inside.
                inside.forEach(([x, y]) => tryPlace(x, y, 90 + Math.hypot(x - home.left, y - home.top) * 0.3, true));
                // A name with no good place near its figure looks a little further before it covers another one.
                if (serious(best.left, best.top)) {
                    look(sign ? 144 : 96, sign ? 48 : 64, sign ? 96 : 64);
                    walk(sign ? SIGN_FAR_SHIFTS : NAME_FAR_SHIFTS);
                }

                const moved = best.left !== item.left || best.top !== item.top;
                Object.assign(item, best);
                // What it cost when it last looked: riding along, it may get this much worse and some more.
                item.base = best.total;
                return moved;
            };
            // Whoever stood still last time keeps the place: a name that comes or goes at the edge moves nobody.
            // A name whose figure got another place, or another size, looks for a place again.
            const fixed = [];
            order.forEach((item) => {
                const {kept} = item.label;
                if (!kept || kept.w !== item.w || kept.h !== item.h
                    || Math.abs(kept.left - item.home.left) > 0.5 || Math.abs(kept.top - item.home.top) > 0.5) return;
                item.left = item.home.left + kept.dx;
                item.top = item.home.top + kept.dy;
                item.inside = kept.inside;
                item.total = kept.total;
                item.base = kept.base;
                // Two middles in one place would give one click to two names: the second one moves.
                // Middles that are only near each other stay: the finger goes to the nearer one.
                const clash = fixed.some((one) => Math.abs(item.left + item.w / 2 - one.left - one.w / 2) < 4
                    && Math.abs(item.top + item.h / 2 - one.top - one.h / 2) < 4);
                if (!clash) fixed.push(item);
            });
            // A name whose figure moved a little, or whose campus turned a little, rides along at the same shift
            // and looks again only when its place went bad: looking again at every frame would make the names
            // jump about. After a leap the whole picture is new, and so is the search.
            const riding = order.filter((item) => !fixed.includes(item) && item.label.last
                && Math.hypot(item.home.left - item.label.last.homeLeft, item.home.top - item.label.last.homeTop) <= 40);
            riding.forEach((item) => {
                const {last} = item.label;
                item.left = item.home.left + last.dx;
                item.top = item.home.top + last.dy;
                item.inside = last.inside;
                item.total = last.total;
                item.base = last.base ?? last.total;
            });
            const there = new Set([...fixed, ...riding]);
            // Whoever took a new place this frame: only those next to them need to look once more.
            const changed = new Set();
            riding.forEach((item) => {
                if (settle(item, order.filter((one) => one !== item && there.has(one)), 'ride')) changed.add(item);
            });
            const fresh = order.filter((item) => !fixed.includes(item) && !riding.includes(item));
            // Who has left the stage is hidden and takes no room.
            const shown = order;
            const taken = [...fixed, ...riding];
            fresh.forEach((item) => {
                settle(item, taken);
                taken.push(item);
                changed.add(item);
            });
            // The first ones chose without knowing who comes next: whoever is in somebody's way looks once more.
            // While turning, a name that rode along may find somebody on it: it looks once more too.
            const looking = moving ? [...riding, ...fresh] : fresh;
            for (let round = 0; round < 2; round += 1) {
                const touches = (item, one) => one !== item && one.left < item.left + item.w + 1 && one.left + one.w + 1 > item.left
                    && one.top < item.top + item.h + 1 && one.top + one.h + 1 > item.top;
                const moved = looking.filter((item) => {
                    if (!changed.has(item) && ![...changed].some((one) => touches(item, one))) return false;
                    const others = shown.filter((one) => one !== item);
                    return others.some((one) => touches(item, one)) && settle(item, others, 'here');
                });
                if (!moved.length) break;
                moved.forEach((item) => changed.add(item));
            }
            // Last, nobody is left plainly wrong: under other names, or on somebody of another department.
            // Newcomers give way first; whoever stood still moves only if it is still wrong after them.
            if (moving || changed.size) {
                // Signs come last: a name that moved this round may have landed on one.
                const audit = [...order.filter((item) => !fixed.includes(item)), ...fixed];
                [...audit.filter((item) => !item.label.roomId), ...audit.filter((item) => item.label.roomId)]
                    .forEach((item) => settle(item, order.filter((one) => one !== item), fixed.includes(item) ? 'stay' : 'fix'));
            }
        }
        function onStage(x, y, z, width, height) {
            projected.set(x, y, z).project(camera);
            return [(projected.x * 0.5 + 0.5) * width, (-projected.y * 0.5 + 0.5) * height];
        }
        let lastLook = '';
        // Some browsers tell a finger only in whole pixels (WebKit: 244.9 is 244). The names stand on whole pixels of the
        // window too, and so do the left and top edges of their letters: a whole-pixel finger is then on one side of an edge
        // or the other. A page drawn larger or smaller (zoom) has its own pixels, so the grid is counted in the window's.
        function placeLabels() {
            const width = stage.clientWidth;
            const height = stage.clientHeight;
            const origin = labelsEl.getBoundingClientRect();
            const zoom = labelsEl.offsetWidth ? origin.width / labelsEl.offsetWidth : 1;
            const onGrid = (start, at) => (Math.round(start + at * zoom) - start) / zoom;
            // Where the letters begin inside a name: with the page zoomed, its padding is no longer whole pixels,
            // so the letters are put on the grid, not the frame around them.
            const inset = (el) => {
                const first = el.firstElementChild;
                return first ? [el.clientLeft + first.offsetLeft, el.clientTop + first.offsetTop] : [0, 0];
            };
            // A name is moved from where the page laid it out (lift: its margin); left and top are where it should stand.
            const put = (el, left, top, [ix, iy], lift) => {
                const x = onGrid(origin.left, left + ix) - ix;
                const y = onGrid(origin.top, top + iy) - iy - lift;
                // Written in full: the layer itself may stand a 2048th of a pixel off, and a rounded number would keep it there.
                el.style.transform = `translate(${x}px, ${y}px)`;
            };
            const free = [];
            const placed = [];
            // When the campus turns, everyone looks for a place again.
            const look = `${camera.matrixWorld.elements.join()} ${camera.projectionMatrix.elements.join()} ${width}x${height}`;
            const moving = look !== lastLook;
            if (moving) labels.forEach((label) => { label.kept = null; });
            lastLook = look;
            // On a wide stage without sessions the names follow their people, as before.
            const tidy = smallStage || actors.some((actor) => actor.session && !actor.suspended);
            labels.forEach((label) => {
                if (!label.visible || (smallStage && label.spares)) {
                    if (!label.el.hidden) label.el.hidden = true;
                    label.kept = null;
                    return;
                }
                if (typeof label.anchor.copy === 'function' && !label.anchor.isVector3) {
                    label.anchor.copy(projected);
                } else {
                    projected.copy(label.anchor);
                }
                projected.project(camera);
                // A sign far past the edge may still name a room in sight: its room decides below.
                const offscreen = projected.z > 1
                    || (!(tidy && (label.roomId || label.actor?.session)) && (Math.abs(projected.x) > 1.2 || Math.abs(projected.y) > 1.2));
                // Only what changed is written: a write before the sizes are read would lay the page out twice.
                if (label.el.hidden !== offscreen) label.el.hidden = offscreen;
                if (offscreen || !tidy) label.kept = null;
                if (offscreen) return;
                const x = (projected.x * 0.5 + 0.5) * width;
                const y = (-projected.y * 0.5 + 0.5) * height;
                // On a phone the name of a session goes under its feet: above it is the name of the room.
                const session = label.el.classList.contains('is-session');
                const under = session && (narrowStage || label.front);
                // The name of a chat opens it, so nothing else may lie on top of it.
                const depth = String(Math.round((1 - projected.z) * 100000) + (tidy && session ? 100000 : 0));
                if (tidy) {
                    // Whoever is off the stage takes the name along: pulled back in, it would name somebody else.
                    placed.push({label, x, y, under, depth, away: x < 0 || x > width || y < 0 || y > height});
                    return;
                }
                if (label.el.style.zIndex !== depth) label.el.style.zIndex = depth;
                free.push({label, x, y, under});
            });
            // A name hangs centred over its figure. Its size is read for all of them first, so the page is laid out once;
            // the middle is counted here, not by the browser, so that the edges, too, stand on whole pixels.
            free.forEach((item) => {
                item.w = item.label.el.offsetWidth;
                item.h = item.label.el.offsetHeight;
                item.lift = item.label.el.offsetTop;
                item.inset = inset(item.label.el);
            });
            free.forEach(({label, x, y, under, w, h, lift, inset: at}) => {
                put(label.el, x - w / 2, lift + (under ? y + 4 : y - h), at, lift);
            });
            if (placed.length) {
                // All sizes are read before anything is moved, so the page is laid out once.
                placed.forEach((item) => {
                    item.w = item.label.el.offsetWidth;
                    item.h = item.label.el.offsetHeight;
                    item.lift = item.label.el.offsetTop;
                    item.inset = inset(item.label.el);
                    item.top = item.under ? item.y + 4 + (narrowStage ? (item.label.row || 0) * 17 : 0) : item.y - item.h;
                    item.top += item.lift;
                });
                placed.forEach(({label, depth}) => {
                    if (label.el.style.zIndex !== depth) label.el.style.zIndex = depth;
                });
                const people = actors.filter((actor) => !actor.leaving && !actor.suspended && (actor.session || actor.person.group.visible)).flatMap((actor) => {
                    // A chat paces around its place. Counted by its steps, the names would jump with every one,
                    // so it takes its place and both ends of its walk at once.
                    const at = actor.spot || actor.position;
                    const walk = actor.spot && actor.status === 'running' ? [0, -PACE, PACE] : [0];
                    return walk.map((dx) => {
                        const [x, y] = onStage(at.x + dx, 1.2, at.z, width, height);
                        // Where it stands is the figure itself: a name of another department never covers it.
                        return {actor, x, y, room: homeOf(actor), share: 1 / walk.length, core: dx === 0};
                    });
                });
                const rooms = Object.values(ROOMS).map((room) => ({
                    id: room.id,
                    corners: [[-1, room.farZ], [1, room.farZ], [1, room.nearZ], [-1, room.nearZ]]
                        .map(([side, z]) => onStage(room.x + side * room.w / 2, 0, z, width, height)),
                }));
                const seen = ([x, y]) => x > 0 && x < width && y > 0 && y < height;
                placed.forEach((item) => {
                    // A room in sight keeps its sign, wherever the corner it hangs on went.
                    const room = item.label.roomId && rooms.find((one) => one.id === item.label.roomId);
                    if (room) item.away = !room.corners.some(seen) && !seen([item.x, item.y]);
                    // A figure in sight keeps its name whole, even when its feet or its head are past the edge.
                    // While a chat arrives, either the figure or its reserved desk can be on screen.
                    const actor = item.label.actor;
                    if (actor && people.some((one) => one.actor === actor)) {
                        const visible = seen(onStage(actor.position.x, 1.2, actor.position.z, width, height));
                        const deskVisible = actor.session && actor.spot && seen(onStage(actor.spot.x, 1.2, actor.spot.z, width, height));
                        item.away = !visible && !deskVisible;
                    }
                    // A bubble above the edge stays there: pulled down, it would lie on the names.
                    if (item.label.spares && item.top < 0) item.away = true;
                });
                tidyLabels(placed, width, height, people, rooms, moving);
                placed.forEach((item) => {
                    // Whoever has left the stage takes the name along: half a name at the edge says nothing.
                    if (item.label.el.hidden !== Boolean(item.away)) item.label.el.hidden = Boolean(item.away);
                    const shift = item.away ? null : {
                        dx: item.left - item.home.left, dy: item.top - item.home.top, inside: Boolean(item.inside),
                        total: item.total, base: item.base ?? item.total, homeLeft: item.home.left, homeTop: item.home.top,
                    };
                    // Kept while turning too: when the campus stops, the next frame sees the same stage and keeps it.
                    item.label.kept = shift && {...shift, w: item.w, h: item.h, ...item.home};
                    // Even when the campus turns, the name rides on from here.
                    item.label.last = shift;
                    put(item.label.el, item.left, item.top, item.inset, item.lift);
                });
            }
            if (focusAnchor) {
                projected.copy(typeof focusAnchor === 'function' ? focusAnchor() : focusAnchor).project(camera);
                focusEl.hidden = projected.z > 1;
                focusEl.style.transform = `translate(${((projected.x * 0.5 + 0.5) * width).toFixed(1)}px, ${((-projected.y * 0.5 + 0.5) * height).toFixed(1)}px) translate(-50%, -50%)`;
            } else {
                focusEl.hidden = true;
            }
        }

        let frame = 0;
        let lastFrame = 0;
        function requestRender() {
            if (!active || frame) return;
            frame = window.requestAnimationFrame(renderFrame);
        }
        function renderFrame(now) {
            frame = 0;
            const dt = lastFrame ? Math.min(0.05, (now - lastFrame) / 1000) : 1 / 60;
            let animating = false;
            actors.filter((actor) => actor.leaving && (!actor.steps.length || reducedMotion.matches)).forEach(removeActor);
            const visibleActors = actors.filter((actor) => !actor.suspended);
            if (reducedMotion.matches) {
                visibleActors.forEach((actor) => {
                    const last = actor.steps.findLast((step) => step.to);
                    if (last) {
                        placeActor(actor, last.to, last.facing ?? actor.facing);
                        actor.travelling = false;
                        if (last.room !== undefined) actor.room = last.room;
                    }
                    if (actor.cheer) stopCheering(actor);
                    actor.bubble.visible = Boolean(actor.asks);
                    if (actor.mode === 'walk' || actor.mode === 'meet') actor.mode = 'arrived';
                    poseActor(actor, false, now / 1000);
                });
            } else {
                animating = advanceActors(dt, now / 1000);
            }
            renderer.render(scene, camera);
            placeLabels();
            stage.setAttribute('data-campus-3d-animating', String(animating));
            if (animating && active && !document.hidden) {
                lastFrame = now;
                frame = window.requestAnimationFrame(renderFrame);
            } else {
                lastFrame = 0;
            }
        }

        const raycaster = new THREE.Raycaster();
        const pointer = new THREE.Vector2();
        function pickAt(clientX, clientY) {
            const rect = renderer.domElement.getBoundingClientRect();
            pointer.set(((clientX - rect.left) / rect.width) * 2 - 1, -((clientY - rect.top) / rect.height) * 2 + 1);
            raycaster.setFromCamera(pointer, camera);
            const hits = raycaster.intersectObjects(pickRoots, true);
            for (const hit of hits) {
                let node = hit.object;
                while (node) {
                    if (node.userData.pickActor) {
                        const actor = node.userData.pickActor;
                        const button = actor.button;
                        if (
                            !actor.suspended
                            && actor.person?.group?.visible !== false
                            && button?.isConnected
                        ) return button;
                        break;
                    }
                    if (node.userData.pickTarget) return node.userData.pickTarget;
                    node = node.parent;
                }
            }
            return null;
        }

        const drag = {id: null, x: 0, y: 0, moved: 0};
        const canvas = renderer.domElement;
        canvas.addEventListener('pointerdown', (event) => {
            drag.id = event.pointerId;
            drag.x = event.clientX;
            drag.y = event.clientY;
            drag.moved = 0;
        });
        canvas.addEventListener('pointermove', (event) => {
            // A mouse whose release was not heard here moves with no button down: the turn is over (#362 review).
            if (drag.id === event.pointerId && event.pointerType === 'mouse' && !(event.buttons & 1)) {
                drag.id = null;
                canvas.style.cursor = 'grab';
            }
            if (drag.id !== event.pointerId) {
                canvas.style.cursor = pickAt(event.clientX, event.clientY) ? 'pointer' : 'grab';
                return;
            }
            const dx = event.clientX - drag.x;
            const dy = event.clientY - drag.y;
            drag.moved += Math.abs(dx) + Math.abs(dy);
            drag.x = event.clientX;
            drag.y = event.clientY;
            if (drag.moved < 6) return;
            if (!canvas.hasPointerCapture(event.pointerId)) canvas.setPointerCapture(event.pointerId);
            canvas.style.cursor = 'grabbing';
            view.azimuth = Math.max(-0.75, Math.min(0.75, view.azimuth - dx * 0.006));
            if (event.pointerType === 'mouse') {
                view.elevation = Math.max(0.55, Math.min(1.25, view.elevation + dy * 0.004));
            }
            updateCamera();
            requestRender();
        });
        function endDrag(event) {
            if (drag.id !== event.pointerId) return;
            const click = drag.moved < 6;
            drag.id = null;
            canvas.style.cursor = 'grab';
            if (click && event.type === 'pointerup') {
                const target = pickAt(event.clientX, event.clientY);
                if (target) target.click();
            }
        }
        canvas.addEventListener('pointerup', endDrag);
        canvas.addEventListener('pointercancel', endDrag);
        // A press begun on the stage and let go elsewhere (on a name, say) ends here: the browser clicks neither, so the
        // place it was let go decides once, as a tap there would (#362 review).
        const endAway = (event) => {
            if (drag.id !== event.pointerId || event.target === canvas) return;
            const click = drag.moved + Math.abs(event.clientX - drag.x) + Math.abs(event.clientY - drag.y) < 6;
            drag.id = null;
            canvas.style.cursor = 'grab';
            if (!click || event.type !== 'pointerup' || !labelsEl.contains(event.target)) return;
            const choice = chooseAt(event.clientX, event.clientY, null);
            choice?.click();
        };
        window.addEventListener('pointerup', endAway, true);
        window.addEventListener('pointercancel', endAway, true);
        canvas.addEventListener('dblclick', () => {
            Object.assign(view, defaultView);
            updateCamera();
            requestRender();
        });

        // Keyboard focus stays on the semantic 2D controls; mirror it in 3D.
        function mirrorFocus(target) {
            if (!active || !map.contains(target)) return;
            const folder = folderViews.find((view) => view.el === target);
            const actor = actors.find((candidate) => candidate.button === target);
            focusAnchor = folder
                ? folder.labelAnchor.clone().setY(0.9)
                : actor
                    ? () => scratch.copy(actor.position).setY(0.9)
                    : null;
            requestRender();
        }
        campus.addEventListener('focusin', (event) => mirrorFocus(event.target));
        campus.addEventListener('focusout', () => {
            focusAnchor = null;
            requestRender();
        });

        let syncQueued = false;
        const observer = new MutationObserver((records) => {
            // Ignore the scene's own label updates; only the 2D campus drives sync.
            if (records.every((record) => stage.contains(record.target))) return;
            // A hidden scene waits for its turn, except to forget the sessions once they are not for this viewer.
            const forget = campus.dataset.campusSessions !== 'true' && actors.some((actor) => actor.session || actor.leaving);
            if (syncQueued || (!active && !forget)) return;
            syncQueued = true;
            window.queueMicrotask(() => {
                syncQueued = false;
                sync();
                // A redraw makes new buttons; the focused one gets its mark back.
                mirrorFocus(document.activeElement);
            });
        });
        observer.observe(campus, {
            subtree: true,
            childList: true,
            attributes: true,
            attributeFilter: [
                'data-campus-state',
                'data-campus-project-status',
                'data-campus-manager-state',
                'data-campus-native-roster',
                'data-campus-sessions-stale',
            ],
        });
        reducedMotion.addEventListener?.('change', requestRender);
        document.addEventListener('visibilitychange', () => {
            if (!document.hidden) requestRender();
        });

        function resize() {
            const width = stage.clientWidth;
            const height = stage.clientHeight;
            if (!width || !height) return;
            renderer.setSize(width, height, false);
            updateCamera();
            requestRender();
        }
        if (typeof ResizeObserver === 'function') {
            new ResizeObserver(() => resize()).observe(stage);
        } else {
            window.addEventListener('resize', resize);
        }

        updateCamera();
        return {resize, sync};
    }
})();
// ── End Campus 3D Scene ──

const GH_REPO = 'pirajoke/agent-dashboard';
const GH_MODE_PATH = 'mode-request.json';
const LOCAL_API = window.location.hostname === 'localhost' || window.location.hostname === '127.0.0.1'
    ? 'http://localhost:7777'
    : window.location.origin;

// ══════════════════════════════════════════════════════════════
// ── Systems Command Center: Mac Mini + MacBook Air/Pro + agent flow ──
// ══════════════════════════════════════════════════════════════
(function initSystemsCommandCenter() {
    const root = document.getElementById('command-center');
    if (!root) return;

    const state = {
        machines: {},
        tasks: [],
    };
    const AGENT_LABELS = {
        ROUTER: 'Router',
        PLANNER: 'Planner',
        BUILDER: 'Builder',
        TESTER: 'Tester',
        DEPLOYER: 'Deployer',
        VAULT: 'Vault',
        GITHUB: 'GitHub',
        SUPERVISOR: 'Supervisor',
    };

    const esc = (value) => String(value ?? '').replace(/[&<>"']/g, (ch) => ({
        '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
    }[ch]));

    function commandText(value) {
        if (value == null) return '';
        if (typeof value === 'string') return value;
        try { return JSON.stringify(value); } catch (_) { return String(value); }
    }

    function compact(value, limit = 130) {
        const text = commandText(value).replace(/\s+/g, ' ').trim();
        return text.length > limit ? text.slice(0, limit - 3).trim() + '...' : text;
    }

    function shortTime(raw) {
        if (!raw) return '-';
        const d = new Date(raw);
        if (Number.isNaN(d.getTime())) return String(raw).slice(0, 16);
        return d.toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'});
    }

    async function fetchJson(path, timeoutMs = 4500) {
        const controller = new AbortController();
        const timer = setTimeout(() => controller.abort(), timeoutMs);
        try {
            const res = await fetch(path, {cache: 'no-store', signal: controller.signal});
            if (!res.ok) throw new Error(`HTTP ${res.status}`);
            return await res.json();
        } finally {
            clearTimeout(timer);
        }
    }

    function readMetadata(item) {
        const raw = item?.metadata ?? item?.meta ?? null;
        if (!raw) return {};
        if (typeof raw === 'object') return raw;
        try {
            const parsed = JSON.parse(raw);
            return parsed && typeof parsed === 'object' ? parsed : {};
        } catch (_) {
            return {};
        }
    }

    function taskText(task) {
        const messages = (task.messages || []).map((m) => [m.sender, m.receiver, m.type, m.body, commandText(readMetadata(m))].join(' ')).join(' ');
        return `${task.description || ''} ${task.agent_role || ''} ${task.error || ''} ${commandText(task.result)} ${commandText(readMetadata(task))} ${messages}`.toLowerCase();
    }

    function normalizedTaskState(task) {
        const raw = String(task?.status || task?.state || '').toLowerCase();
        const outcome = `${task?.error || ''} ${commandText(task?.result)}`.toLowerCase();
        if (outcome.match(/\b(authentication_error|permission denied|fatal:|traceback|exception|failed|error: 4\d\d|error: 5\d\d|mmap failed|resource deadlock)\b/)) return 'failed';
        if (['done', 'complete', 'completed', 'success', 'succeeded'].includes(raw)) return 'done';
        if (['failed', 'error'].includes(raw)) return 'failed';
        if (['blocked', 'waiting', 'needs_input'].includes(raw)) return 'blocked';
        if (['running', 'in_progress', 'working', 'active'].includes(raw)) return 'running';
        return 'pending';
    }

    function deriveAgent(task) {
        const role = String(task?.agent_role || '').toUpperCase().replace(/[^A-Z_]/g, '');
        if (AGENT_LABELS[role]) return role;
        const text = taskText(task);
        if (text.match(/\b(pytest|test|selftest|smoke|compileall|validation)\b/)) return 'TESTER';
        if (text.match(/\b(deploy|launchd|restart|rollout|mac mini|macmini|service|runtime)\b/)) return 'DEPLOYER';
        if (text.match(/\b(obsidian|vault|memory\.md|todo\.md|status\.md|changelog\.md|source-aware)\b/)) return 'VAULT';
        if (text.match(/\b(github|git push|commit|pull request|linear|issue)\b/)) return 'GITHUB';
        if (text.match(/\b(plan|scope|breakdown|handoff|acceptance)\b/)) return 'PLANNER';
        if (text.match(/\b(route|router|telegram intake|intent)\b/)) return 'ROUTER';
        return 'BUILDER';
    }

    function failureReason(task) {
        const meta = readMetadata(task);
        if (meta.blocked_reason || meta.failure_reason) return compact(meta.blocked_reason || meta.failure_reason, 180);
        const candidates = [task?.error, task?.result, ...(task?.messages || []).map((m) => m.body)]
            .map(commandText)
            .filter(Boolean);
        const found = candidates
            .flatMap((text) => text.split(/\n+/))
            .map((line) => line.trim())
            .find((line) => /(authentication_error|permission denied|fatal:|traceback|exception|failed|error:|exit code [1-9]|mmap failed|resource deadlock|blocked)/i.test(line));
        return found ? compact(found, 180) : '';
    }

    function taskTitle(task) {
        return compact(task?.description || task?.title || 'No recent task', 118);
    }

    function serviceRows(data) {
        if (!data || typeof data !== 'object') return [];
        const rows = [];
        const sources = [
            ...(Array.isArray(data.services) ? data.services : []),
            ...(Array.isArray(data.services_detailed) ? data.services_detailed : []),
            ...(Array.isArray(data.items) ? data.items : []),
        ];
        sources.forEach((item) => {
            const name = item.name || item.label || item.service || 'service';
            const running = item.running === true || String(item.status || '').toLowerCase() === 'running' || item.port_ok === true;
            rows.push({
                name,
                status: item.status || (running ? 'running' : 'unknown'),
                running,
                detail: item.detail || item.label || (item.port ? `port ${item.port}` : ''),
            });
        });
        return rows;
    }

    function dedupeServices(groups) {
        const seen = new Set();
        const rows = [];
        groups.flat().forEach((svc) => {
            const key = String(svc.name || '').toLowerCase();
            if (!key || seen.has(key)) return;
            seen.add(key);
            rows.push(svc);
        });
        return rows;
    }

    function renderServices(el, services) {
        if (!el) return;
        if (!services.length) {
            el.innerHTML = '<div class="command-empty">No service data yet.</div>';
            return;
        }
        const important = services
            .slice()
            .sort((a, b) => Number(a.running) - Number(b.running))
            .slice(0, 9);
        el.innerHTML = important.map((svc) => `
            <div class="command-service ${svc.running ? 'is-running' : 'is-stopped'}">
                <span></span>
                <strong>${esc(svc.name)}</strong>
                <em>${esc(compact(svc.detail || svc.status, 48))}</em>
            </div>
        `).join('');
    }

    function authLabel(health) {
        const auth = health?.agent_auth || health?.runtime_auth || health?.claude_auth || null;
        if (!auth) return 'n/a';
        if (auth.status === 'ok' || auth.logged_in === true) return 'ready';
        if (auth.available === false) return 'missing';
        return 'blocked';
    }

    function machineTone(error, health, coreServices) {
        if (error) return 'offline';
        const status = String(health?.status || '').toLowerCase();
        const auth = authLabel(health);
        const criticalDown = coreServices.some((svc) => !svc.running);
        if (status && status !== 'ok') return 'warn';
        if (auth === 'blocked' || auth === 'missing') return 'warn';
        if (criticalDown) return 'warn';
        return 'online';
    }

    function renderMachine(id, label, health, serviceData, error) {
        const card = document.getElementById(`command-system-${id}`);
        if (!card) return;
        const statusEl = document.getElementById(`command-${id}-status`);
        const summaryEl = document.getElementById(`command-${id}-summary`);
        const countEl = document.getElementById(`command-${id}-services-count`);
        const authEl = document.getElementById(`command-${id}-auth`);
        const updatedEl = document.getElementById(`command-${id}-updated`);
        const servicesEl = document.getElementById(`command-${id}-services`);

        const coreServices = serviceRows(health);
        const extraServices = serviceRows(serviceData);
        const allServices = dedupeServices([coreServices, extraServices]);
        const running = allServices.filter((svc) => svc.running).length;
        const total = allServices.length;
        const tone = machineTone(error, health, coreServices);
        const auth = authLabel(health);

        card.classList.remove('is-online', 'is-warn', 'is-offline');
        card.classList.add(`is-${tone}`);
        if (statusEl) statusEl.textContent = error ? 'offline' : tone;
        if (countEl) countEl.textContent = total ? `${running}/${total}` : '-';
        if (authEl) authEl.textContent = auth;
        if (updatedEl) updatedEl.textContent = shortTime(health?.timestamp || health?.updated_at || serviceData?.updated_at);
        if (summaryEl) {
            if (error) {
                summaryEl.textContent = `${label} health unavailable: ${compact(error.message || error, 110)}`;
            } else {
                const down = allServices.filter((svc) => !svc.running).slice(0, 3).map((svc) => svc.name);
                summaryEl.textContent = down.length
                    ? `${running}/${total || 0} services running. Check: ${down.join(', ')}.`
                    : `${label} is reachable. Core services and auth look usable.`;
            }
        }
        renderServices(servicesEl, allServices);
        state.machines[id] = {tone, running, total, auth, error: error ? String(error.message || error) : ''};
    }

    function flowRoute(task) {
        if (!task) return [];
        const text = taskText(task);
        const route = ['USER', 'JARVIS', 'SUPERVISOR', 'BRIDGE', 'AGENT'];
        if (text.match(/\b(mac mini|macmini|macbook|air|launchd|deploy|runtime|service|health os|health api)\b/)) route.push('SYSTEM');
        if (text.match(/\b(obsidian|vault|memory\.md|todo\.md|status\.md|changelog\.md|claude\.md)\b/)) route.push('VAULT');
        if (text.match(/\b(github|git push|commit|pull request|pr\b|issue|linear)\b/)) route.push('GITHUB');
        if (!route.includes('SYSTEM')) route.push('SYSTEM');
        return route;
    }

    function renderFlow(tasks) {
        const flowTaskEl = document.getElementById('command-flow-task');
        const routeEl = document.getElementById('command-flow-route');
        const stateEl = document.getElementById('command-flow-state');
        const blockerEl = document.getElementById('command-flow-blocker');
        const logEl = document.getElementById('command-live-log');
        const task = tasks[0] || null;

        document.querySelectorAll('[data-command-flow-node]').forEach((node) => {
            node.classList.remove('is-active', 'is-blocked', 'is-done', 'is-running', 'is-pending', 'is-failed');
        });

        if (!task) {
            if (flowTaskEl) flowTaskEl.textContent = 'Waiting for Bridge';
            if (routeEl) routeEl.textContent = '-';
            if (stateEl) stateEl.textContent = '-';
            if (blockerEl) blockerEl.textContent = '-';
            if (logEl) logEl.innerHTML = '<div class="command-empty">No live flow events yet.</div>';
            return;
        }

        const agent = deriveAgent(task);
        const agentLabel = AGENT_LABELS[agent] || agent;
        const taskState = normalizedTaskState(task);
        const route = flowRoute(task);
        const blocker = failureReason(task);
        const systemNode = document.querySelector('[data-command-flow-node="SYSTEM"] span');
        const agentNodeTitle = document.querySelector('[data-command-flow-node="AGENT"] strong');
        const agentNodeDetail = document.querySelector('[data-command-flow-node="AGENT"] span');
        if (agentNodeTitle) agentNodeTitle.textContent = agentLabel;
        if (agentNodeDetail) agentNodeDetail.textContent = `${taskState} execution`;
        if (systemNode) {
            const text = taskText(task);
            if (text.includes('macbook pro') || text.includes('100.74.94.2')) {
                systemNode.textContent = 'MacBook Pro';
            } else if (text.includes('macbook air') || text.includes('100.118.34.14')) {
                systemNode.textContent = 'MacBook Air';
            } else {
                systemNode.textContent = 'Mac Mini / runtime';
            }
        }

        route.forEach((nodeId) => {
            const node = document.querySelector(`[data-command-flow-node="${nodeId}"]`);
            if (node) node.classList.add('is-active', `is-${taskState}`);
        });
        if (taskState === 'failed' || taskState === 'blocked') {
            route.slice(-2).forEach((nodeId) => {
                document.querySelector(`[data-command-flow-node="${nodeId}"]`)?.classList.add('is-blocked');
            });
        }

        if (flowTaskEl) flowTaskEl.textContent = taskTitle(task);
        if (routeEl) routeEl.textContent = route.map((nodeId) => nodeId === 'AGENT' ? agentLabel : nodeId).join(' -> ');
        if (stateEl) stateEl.textContent = taskState;
        if (blockerEl) blockerEl.textContent = blocker || 'none';
        if (logEl) {
            const events = [
                {time: task.created_at, actor: 'Bridge', body: `Task created: ${taskTitle(task)}`},
                ...(task.messages || []).slice(-5).map((m) => ({
                    time: m.created_at,
                    actor: `${m.sender || '?'} -> ${m.receiver || '?'}`,
                    body: compact(m.body || readMetadata(m).event || m.type, 150),
                })),
            ].filter((event) => event.time || event.body);
            logEl.innerHTML = events.map((event) => `
                <div class="command-log-row">
                    <span>${esc(shortTime(event.time))}</span>
                    <strong>${esc(event.actor)}</strong>
                    <em>${esc(event.body)}</em>
                </div>
            `).join('');
        }
    }

    function renderOverallStatus() {
        const statusEl = document.getElementById('command-status');
        if (!statusEl) return;
        const machines = Object.values(state.machines);
        const offline = machines.filter((machine) => machine.tone === 'offline').length;
        const warn = machines.filter((machine) => machine.tone === 'warn').length;
        const activeTasks = state.tasks.filter((task) => ['running', 'pending'].includes(normalizedTaskState(task))).length;
        if (offline) statusEl.textContent = `${offline} system offline`;
        else if (warn) statusEl.textContent = `${warn} system warning`;
        else statusEl.textContent = `green - ${activeTasks} queued`;
    }

    // A machine that answers neither endpoint is skipped for a while, so an
    // offline laptop doesn't hold every 7s refresh for its full timeout.
    const MACHINE_BACKOFF_MIN_MS = 60000;
    const MACHINE_BACKOFF_MAX_MS = 600000;
    const machineBackoff = {};

    async function refreshMachines(force = false) {
        const configs = [
            {id: 'mini', label: 'Mac Mini', health: '/api/health', services: '/api/local-services'},
            {id: 'air', label: 'MacBook Air', health: '/api/air/health', services: '/api/air/services/detailed'},
            {id: 'pro', label: 'MacBook Pro', health: '/api/pro/health', services: '/api/pro/services/detailed'},
        ];
        await Promise.all(configs.map(async (cfg) => {
            const backoff = machineBackoff[cfg.id];
            if (!force && backoff && Date.now() < backoff.until) return;
            const [healthResult, servicesResult] = await Promise.allSettled([
                fetchJson(cfg.health, cfg.id === 'air' ? 5500 : 4500),
                fetchJson(cfg.services, cfg.id === 'air' ? 5500 : 4500),
            ]);
            const health = healthResult.status === 'fulfilled' ? healthResult.value : null;
            const serviceData = servicesResult.status === 'fulfilled' ? servicesResult.value : null;
            const error = healthResult.status === 'rejected'
                ? healthResult.reason
                : (servicesResult.status === 'rejected' && !health ? servicesResult.reason : null);
            if (!health && !serviceData) {
                const delay = Math.min(backoff ? backoff.delay * 2 : MACHINE_BACKOFF_MIN_MS, MACHINE_BACKOFF_MAX_MS);
                machineBackoff[cfg.id] = {until: Date.now() + delay, delay};
            } else {
                delete machineBackoff[cfg.id];
            }
            renderMachine(cfg.id, cfg.label, health, serviceData, error);
        }));
    }

    async function refreshFlow() {
        try {
            const data = await fetchJson('/api/bridge/tasks?limit=18&include_messages=1', 4500);
            state.tasks = data.tasks || [];
            state.tasks.sort((a, b) => new Date(b.updated_at || b.created_at || 0) - new Date(a.updated_at || a.created_at || 0));
            renderFlow(state.tasks);
        } catch (err) {
            state.tasks = [];
            renderFlow([]);
            const blockerEl = document.getElementById('command-flow-blocker');
            if (blockerEl) blockerEl.textContent = `Bridge unavailable: ${compact(err.message || err, 120)}`;
        }
    }

    let refreshInFlight = null;
    let forcedRefreshQueued = false;

    function refreshCommandCenter(force = false) {
        if (refreshInFlight) {
            if (force === true && !forcedRefreshQueued) {
                forcedRefreshQueued = true;
                refreshInFlight.then(() => {
                    forcedRefreshQueued = false;
                    refreshCommandCenter(true);
                });
            }
            return refreshInFlight;
        }
        const statusEl = document.getElementById('command-status');
        if (statusEl) statusEl.textContent = 'refreshing';
        refreshInFlight = Promise.all([refreshMachines(force === true), refreshFlow()])
            .then(renderOverallStatus)
            .finally(() => { refreshInFlight = null; });
        return refreshInFlight;
    }

    document.getElementById('command-refresh')?.addEventListener('click', () => refreshCommandCenter(true));
    window.SystemsCommandCenterRefresh = refreshCommandCenter;
    refreshCommandCenter();
    setInterval(refreshCommandCenter, 7000);
})();

// ══════════════════════════════════════════════════════════════
// ── Phase 1: Staleness Banner ──
// ══════════════════════════════════════════════════════════════
(function initStaleness() {
    const tsEl = document.querySelector('.topbar-meta .tm-item:last-child');
    if (!tsEl) return;
    const tsText = tsEl.textContent.trim();
    // Parse "2026-04-20 14:30:00 ICT" format
    const match = tsText.match(/(\d{4}-\d{2}-\d{2}) (\d{2}:\d{2}:\d{2})/);
    if (!match) return;
    const buildTime = new Date(`${match[1]}T${match[2]}+07:00`); // ICT = UTC+7
    const now = new Date();
    const ageMin = Math.floor((now - buildTime) / 60000);

    if (ageMin > 30) {
        const banner = document.createElement('div');
        banner.className = 'staleness-banner';
        const ageLabel = ageMin > 1440 ? `${Math.floor(ageMin/1440)}d ago` :
                         ageMin > 60 ? `${Math.floor(ageMin/60)}h ago` : `${ageMin}m ago`;
        banner.innerHTML = `<span class="stale-icon">⚠</span> Dashboard data is stale (built ${ageLabel}). <span class="stale-action" onclick="location.reload()">Refresh</span>`;
        document.querySelector('.main').prepend(banner);
    }
})();

// ══════════════════════════════════════════════════════════════
// ── Phase 1: "Since Last Visit" Block ──
// ══════════════════════════════════════════════════════════════
(function initSinceLastVisit() {
    const STORAGE_KEY = 'cc_last_visit';
    const SNAPSHOT_KEY = 'cc_snapshot';
    const now = Date.now();
    const lastVisit = localStorage.getItem(STORAGE_KEY);
    const prevSnapshot = localStorage.getItem(SNAPSHOT_KEY);

    // Collect current state snapshot
    const currentSnapshot = {
        agents: [],
        projects: [],
        openTasks: 0,
        closedTasks: 0,
    };

    // Parse agents
    document.querySelectorAll('.ag').forEach(el => {
        const id = el.querySelector('.ag-id')?.textContent?.trim() || '';
        const health = el.classList.contains('ag-active') ? 'active' :
                       el.classList.contains('ag-blocked') ? 'blocked' : 'idle';
        const tasks = parseInt(el.querySelector('.ag-tasks')?.textContent) || 0;
        currentSnapshot.agents.push({id, health, tasks});
    });

    // Parse projects from table
    document.querySelectorAll('#projects tbody tr').forEach(tr => {
        const name = tr.querySelector('.proj-name')?.textContent?.trim() || '';
        const status = tr.querySelector('.status-pill')?.textContent?.trim() || '';
        const open = parseInt(tr.children[2]?.textContent) || 0;
        currentSnapshot.projects.push({name, status, open});
        currentSnapshot.openTasks += open;
    });

    // Parse stats
    const statVals = document.querySelectorAll('.stat-val');
    if (statVals.length >= 4) {
        currentSnapshot.openTasks = parseInt(statVals[2]?.textContent) || 0;
        currentSnapshot.closedTasks = parseInt(statVals[3]?.textContent) || 0;
    }

    // Save current visit
    localStorage.setItem(STORAGE_KEY, now.toString());
    localStorage.setItem(SNAPSHOT_KEY, JSON.stringify(currentSnapshot));

    // If no previous visit, skip
    if (!lastVisit || !prevSnapshot) return;

    let prev;
    try { prev = JSON.parse(prevSnapshot); } catch(e) { return; }

    // Compute diff
    const changes = [];
    const lastTime = parseInt(lastVisit);
    const agoMin = Math.floor((now - lastTime) / 60000);
    const agoLabel = agoMin > 1440 ? `${Math.floor(agoMin/1440)}d` :
                     agoMin > 60 ? `${Math.floor(agoMin/60)}h` : `${agoMin}m`;

    // Task delta
    const taskDelta = currentSnapshot.openTasks - (prev.openTasks || 0);
    const closedDelta = currentSnapshot.closedTasks - (prev.closedTasks || 0);
    if (closedDelta > 0) changes.push(`<span class="slv-good">+${closedDelta} tasks completed</span>`);
    if (taskDelta > 0) changes.push(`<span class="slv-warn">+${taskDelta} new open tasks</span>`);
    if (taskDelta < 0 && closedDelta <= 0) changes.push(`<span class="slv-good">${Math.abs(taskDelta)} tasks resolved</span>`);

    // Agent health changes
    const prevAgentMap = {};
    (prev.agents || []).forEach(a => prevAgentMap[a.id] = a);
    currentSnapshot.agents.forEach(a => {
        const pa = prevAgentMap[a.id];
        if (pa && pa.health !== a.health) {
            const icon = a.health === 'blocked' ? '🔴' : a.health === 'active' ? '🟢' : '🟡';
            changes.push(`${icon} <strong>${a.id}</strong> ${pa.health} → ${a.health}`);
        }
    });

    // Project changes
    const prevProjMap = {};
    (prev.projects || []).forEach(p => prevProjMap[p.name] = p);
    currentSnapshot.projects.forEach(p => {
        const pp = prevProjMap[p.name];
        if (!pp) {
            changes.push(`<span class="slv-new">New project: ${p.name}</span>`);
        } else if (pp.status !== p.status) {
            changes.push(`<strong>${p.name}</strong> status: ${pp.status} → ${p.status}`);
        }
    });

    if (changes.length === 0) changes.push('<span class="slv-calm">No changes since your last visit</span>');

    // Render block
    const block = document.createElement('div');
    block.className = 'since-last-visit';
    block.innerHTML = `
        <div class="slv-header">
            <span class="slv-title">Since last visit</span>
            <span class="slv-ago">${agoLabel} ago</span>
        </div>
        <div class="slv-items">${changes.map(c => `<div class="slv-item">${c}</div>`).join('')}</div>
    `;

    // Insert after stats
    const stats = document.querySelector('.stats');
    if (stats) stats.after(block);
})();

// ══════════════════════════════════════════════════════════════
// ── Phase 1: Exception-based Agent Display ──
// ══════════════════════════════════════════════════════════════
(function initExceptionView() {
    const agentsContainer = document.querySelector('.agents');
    if (!agentsContainer) return;
    const agents = agentsContainer.querySelectorAll('.ag');
    const healthy = [];
    const problematic = [];
    agents.forEach(el => {
        if (el.classList.contains('ag-active')) healthy.push(el);
        else problematic.push(el);
    });
    // If all healthy or all problematic, don't rearrange
    if (problematic.length === 0 || healthy.length === 0) return;
    // Move problematic first
    problematic.forEach(el => agentsContainer.prepend(el));
    // Collapse healthy agents
    if (healthy.length > 2) {
        const toggle = document.createElement('div');
        toggle.className = 'agents-collapse-toggle';
        toggle.innerHTML = `<span class="act-text">Show ${healthy.length} healthy agents</span>`;
        toggle.style.cursor = 'pointer';
        let collapsed = true;
        healthy.forEach(el => el.classList.add('ag-collapsed'));
        toggle.addEventListener('click', () => {
            collapsed = !collapsed;
            healthy.forEach(el => el.classList.toggle('ag-collapsed', collapsed));
            toggle.querySelector('.act-text').textContent = collapsed
                ? `Show ${healthy.length} healthy agents`
                : `Hide healthy agents`;
        });
        // Insert toggle after last problematic
        const lastProb = problematic[problematic.length - 1];
        lastProb.after(toggle);
    }
})();

// ══════════════════════════════════════════════════════════════
// ── Builder Dialogue ──
// ══════════════════════════════════════════════════════════════
(function initBuilderDialogue() {
    const feed = document.getElementById('builder-feed');
    const form = document.getElementById('builder-form');
    const statusEl = document.getElementById('builder-status');
    if (!feed) return;

    const esc = (value) => String(value || '').replace(/[&<>"']/g, (ch) => ({
        '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
    }[ch]));

    function shortTime(raw) {
        if (!raw) return '';
        const d = new Date(raw);
        if (Number.isNaN(d.getTime())) return raw.slice(0, 16);
        return d.toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'});
    }

    function renderTask(task) {
        const messages = (task.messages || []).slice(-5).map((m) => `
            <div class="builder-msg" data-sender="${esc(m.sender)}">
                <div class="builder-msg-meta">${esc(shortTime(m.created_at))} · ${esc(m.sender)} → ${esc(m.receiver)} · ${esc(m.type)}</div>
                <div class="builder-msg-body">${esc(m.body).slice(0, 1200)}</div>
            </div>
        `).join('');
        return `
            <div class="builder-task">
                <div class="builder-task-head">
                    <code class="builder-task-id">${esc(task.id)}</code>
                    <span class="builder-task-role">${esc(task.agent_role || 'AUTO')}</span>
                    <span class="builder-task-state ${esc(task.status)}">${esc(task.status)}</span>
                </div>
                <div class="builder-task-desc">${esc(task.description)}</div>
                <div class="builder-messages">${messages || '<div class="builder-empty">No dialogue yet</div>'}</div>
            </div>
        `;
    }

    async function refreshBuilder() {
        try {
            const res = await fetch('/api/bridge/tasks?limit=12&include_messages=1', {cache: 'no-store'});
            if (!res.ok) throw new Error(`HTTP ${res.status}`);
            const data = await res.json();
            const tasks = data.tasks || [];
            const builderTasks = tasks.filter((t) => !t.agent_role || String(t.agent_role).toUpperCase() === 'BUILDER');
            if (statusEl) statusEl.textContent = `${builderTasks.length} recent`;
            feed.innerHTML = builderTasks.length
                ? builderTasks.map(renderTask).join('')
                : '<div class="builder-empty">No Builder tasks yet</div>';
        } catch (err) {
            if (statusEl) statusEl.textContent = 'offline';
            feed.innerHTML = `<div class="builder-empty">Bridge unavailable: ${esc(err.message)}</div>`;
        }
    }

    if (form) {
        form.addEventListener('submit', async (e) => {
            e.preventDefault();
            const input = form.querySelector('[name="description"]');
            const description = input.value.trim();
            if (!description) return;
            form.querySelector('button').disabled = true;
            try {
                await fetch('/api/bridge/dispatch', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({description, agent_role: 'BUILDER'})
                });
                input.value = '';
                await refreshBuilder();
            } finally {
                form.querySelector('button').disabled = false;
            }
        });
    }

    refreshBuilder();
    setInterval(refreshBuilder, 5000);
})();

// ══════════════════════════════════════════════════════════════
// ── Agent Workshop ──
// ══════════════════════════════════════════════════════════════
(function initAgentWorkshop() {
    const board = document.getElementById('workshop-board');
    const markersEl = document.getElementById('workshop-markers');
    const taskList = document.getElementById('workshop-task-list');
    const statusEl = document.getElementById('workshop-status');
    const refreshBtn = document.getElementById('workshop-refresh');
    const drawer = document.getElementById('workshop-drawer');
    const drawerContent = document.getElementById('workshop-drawer-content');
    const drawerClose = document.getElementById('workshop-drawer-close');
    const selectedTaskEl = document.getElementById('workshop-selected-task');
    const causalSummaryEl = document.getElementById('workshop-causal-summary');
    const causalGraphEl = document.getElementById('workshop-causal-graph');
    const causalReasonsEl = document.getElementById('workshop-causal-reasons');
    const causalTimelineEl = document.getElementById('workshop-causal-timeline');
    if (!board || !markersEl || !taskList) return;

    const AGENT_POSITIONS = {
        ROUTER: {x: 15, y: 22},
        PLANNER: {x: 38, y: 18},
        BUILDER: {x: 63, y: 21},
        TESTER: {x: 84, y: 34},
        DEPLOYER: {x: 74, y: 68},
        VAULT: {x: 45, y: 72},
        GITHUB: {x: 20, y: 68},
    };
    const AGENT_LABELS = {
        ROUTER: 'Router',
        PLANNER: 'Planner',
        BUILDER: 'Builder',
        TESTER: 'Tester',
        DEPLOYER: 'Deployer',
        VAULT: 'Vault',
        GITHUB: 'GitHub',
    };
    let latestTasks = [];
    let selectedTaskId = null;

    const esc = (value) => String(value ?? '').replace(/[&<>"']/g, (ch) => ({
        '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
    }[ch]));

    function shortTime(raw) {
        if (!raw) return '';
        const d = new Date(raw);
        if (Number.isNaN(d.getTime())) return String(raw).slice(0, 16);
        return d.toLocaleString([], {month: 'short', day: '2-digit', hour: '2-digit', minute: '2-digit'});
    }

    function asText(value) {
        if (value == null) return '';
        if (typeof value === 'string') return value;
        try {
            return JSON.stringify(value);
        } catch (_) {
            return String(value);
        }
    }

    function compact(value, limit = 160) {
        const text = asText(value).replace(/\s+/g, ' ').trim();
        if (!text) return '';
        return text.length > limit ? text.slice(0, limit - 3).trim() + '...' : text;
    }

    function taskId(task) {
        return String(task?.id ?? '');
    }

    function readMetadata(item) {
        const raw = item?.metadata ?? item?.meta ?? null;
        if (!raw) return {};
        if (typeof raw === 'object') return raw;
        try {
            const parsed = JSON.parse(raw);
            return parsed && typeof parsed === 'object' ? parsed : {};
        } catch (_) {
            return {};
        }
    }

    function messageMetadata(task) {
        return (task.messages || []).map(readMetadata).filter((meta) => Object.keys(meta).length);
    }

    function firstMetadataValue(task, keys) {
        const metas = [readMetadata(task), ...messageMetadata(task)];
        for (const meta of metas) {
            for (const key of keys) {
                if (meta[key] != null && meta[key] !== '') return meta[key];
            }
        }
        return '';
    }

    const TOOL_DETAILS = {
        telegram: {label: 'Telegram', detail: 'user message and bot reply'},
        obsidian: {label: 'Obsidian', detail: 'memory, status, project notes'},
        github: {label: 'GitHub', detail: 'commits, push, issues, source control'},
        repo: {label: 'Repo', detail: 'local code checkout'},
        tests: {label: 'Tests', detail: 'unit tests, smoke checks, compile'},
        macmini: {label: 'Mac Mini', detail: 'production runtime and launchd'},
        linear: {label: 'Linear', detail: 'project/task tracking'},
        bridge: {label: 'Bridge', detail: 'task queue and agent messages'},
        claude: {label: 'Claude', detail: 'worker execution model'},
    };

    function normalizeToolName(value) {
        return String(value || '').trim().toLowerCase().replace(/[^a-z0-9_-]/g, '');
    }

    function structuredTools(task) {
        const names = [];
        const metas = [readMetadata(task), ...messageMetadata(task)];
        metas.forEach((meta) => {
            [...(Array.isArray(meta.tools) ? meta.tools : []), ...(Array.isArray(meta.tool_hints) ? meta.tool_hints : [])]
                .forEach((tool) => names.push(normalizeToolName(tool)));
            (Array.isArray(meta.calls) ? meta.calls : []).forEach((call) => {
                const callName = normalizeToolName(call);
                if (callName.includes('claude')) names.push('claude');
                if (callName.includes('bridge')) names.push('bridge');
                if (callName.includes('test')) names.push('tests');
            });
        });
        return [...new Set(names)]
            .filter(Boolean)
            .map((name) => TOOL_DETAILS[name] || {label: name, detail: 'structured Bridge metadata'});
    }

    function normalizedState(task) {
        const raw = String(task.status || task.state || '').toLowerCase();
        const outcome = `${task.error || ''} ${asText(task.result)}`.toLowerCase();
        if (outcome.match(/\b(authentication_error|failed|traceback|exception|exit code [1-9]|error: 4\d\d|error: 5\d\d)\b/)) {
            return 'failed';
        }
        if (['done', 'complete', 'completed', 'success', 'succeeded'].includes(raw)) return 'done';
        if (['failed', 'error'].includes(raw)) return 'failed';
        if (['blocked', 'waiting', 'needs_input'].includes(raw)) return 'blocked';
        if (['cancelled', 'canceled'].includes(raw)) return 'cancelled';
        if (['running', 'in_progress', 'working', 'active'].includes(raw)) return 'running';
        return 'pending';
    }

    function taskText(task) {
        const msgText = (task.messages || []).map((m) => [m.sender, m.receiver, m.type, m.body].join(' ')).join(' ');
        const metaText = [readMetadata(task), ...messageMetadata(task)].map(asText).join(' ');
        return `${task.description || ''} ${task.agent_role || ''} ${task.error || ''} ${asText(task.result)} ${msgText} ${metaText}`.toLowerCase();
    }

    function deriveAgent(task) {
        const text = taskText(task);
        const role = String(task.agent_role || '').toUpperCase().replace(/[^A-Z_]/g, '');
        if (['ROUTER', 'PLANNER', 'BUILDER', 'TESTER', 'DEPLOYER', 'VAULT', 'GITHUB'].includes(role)) return role;
        if (text.match(/\b(pytest|test|selftest|smoke|compileall|validation)\b/)) return 'TESTER';
        if (text.match(/\b(deploy|launchd|restart|rollout|mac mini|macmini|service)\b/)) return 'DEPLOYER';
        if (text.match(/\b(obsidian|vault|memory\.md|todo\.md|status\.md|changelog\.md|source-aware)\b/)) return 'VAULT';
        if (text.match(/\b(github|git push|commit|pull request|linear|issue)\b/)) return 'GITHUB';
        if (text.match(/\b(plan|scope|breakdown|handoff|acceptance)\b/)) return 'PLANNER';
        if (text.match(/\b(route|router|telegram intake|intent)\b/)) return 'ROUTER';
        return 'BUILDER';
    }

    function taskTitle(task) {
        const raw = String(task.description || task.title || 'Untitled task').replace(/\s+/g, ' ').trim();
        return raw.length > 110 ? raw.slice(0, 107).trim() + '...' : raw;
    }

    function agentReason(task, agent) {
        const text = taskText(task);
        const role = String(task.agent_role || '').toUpperCase().replace(/[^A-Z_]/g, '');
        const structuredReason = firstMetadataValue(task, ['route_reason', 'reason']);
        const routeSource = firstMetadataValue(task, ['route_source', 'entrypoint']);
        if (structuredReason) {
            const suffix = routeSource ? ` (${routeSource})` : '';
            return `${AGENT_LABELS[agent] || agent} selected from structured Bridge event${suffix}: ${structuredReason}.`;
        }
        if (agent === 'TESTER' && text.match(/\b(pytest|test|selftest|smoke|compileall|validation)\b/)) {
            return 'TESTER selected because the task mentions validation, smoke tests, compile checks, or pytest.';
        }
        if (agent === 'DEPLOYER' && text.match(/\b(deploy|launchd|restart|rollout|mac mini|macmini|service)\b/)) {
            return 'DEPLOYER selected because the task touches rollout, launchd, service restart, or Mac Mini runtime.';
        }
        if (agent === 'VAULT' && text.match(/\b(obsidian|vault|memory\.md|todo\.md|status\.md|changelog\.md|source-aware)\b/)) {
            return 'VAULT selected because the task needs Obsidian memory, status files, or source-aware notes.';
        }
        if (agent === 'GITHUB' && text.match(/\b(github|git push|commit|pull request|linear|issue)\b/)) {
            return 'GITHUB selected because the task mentions commits, GitHub, pull requests, Linear, or issues.';
        }
        if (agent === 'PLANNER' && text.match(/\b(plan|scope|breakdown|handoff|acceptance)\b/)) {
            return 'PLANNER selected because the task asks for planning, scope, breakdown, handoff, or acceptance criteria.';
        }
        if (agent === 'ROUTER' && text.match(/\b(route|router|telegram intake|intent)\b/)) {
            return 'ROUTER selected because the task is about Telegram intake, routing, or intent detection.';
        }
        if (role && AGENT_LABELS[role]) {
            return `${AGENT_LABELS[role]} selected from explicit Bridge role ${role}.`;
        }
        return `${AGENT_LABELS[agent] || agent} selected as the default code/problem-solving agent.`;
    }

    function inferTools(task) {
        const structured = structuredTools(task);
        if (structured.length) return structured;
        const text = taskText(task);
        const rules = [
            {id: 'telegram', label: 'Telegram', detail: 'user message and bot reply', re: /\b(telegram|bot|intake|reply|message)\b/},
            {id: 'obsidian', label: 'Obsidian', detail: 'memory, status, project notes', re: /\b(obsidian|vault|memory\.md|todo\.md|status\.md|changelog\.md|claude\.md)\b/},
            {id: 'github', label: 'GitHub', detail: 'commits, push, issues, source control', re: /\b(github|git push|commit|pull request|pr\b|issue)\b/},
            {id: 'repo', label: 'Repo', detail: 'local code checkout', re: /\b(repo|code|fix|patch|script|python|javascript|css|html)\b/},
            {id: 'tests', label: 'Tests', detail: 'unit tests, smoke checks, compile', re: /\b(pytest|unittest|test|smoke|compileall|validation|node --check)\b/},
            {id: 'macmini', label: 'Mac Mini', detail: 'production runtime and launchd', re: /\b(mac mini|macmini|launchd|deploy|restart|service|runtime)\b/},
            {id: 'linear', label: 'Linear', detail: 'project/task tracking', re: /\b(linear|issue|dashboard)\b/},
        ];
        const tools = rules.filter((rule) => rule.re.test(text));
        if (tools.length) return tools;
        return [{id: 'bridge', label: 'Bridge', detail: 'task queue and agent messages'}];
    }

    function failureReason(task) {
        const structuredReason = firstMetadataValue(task, ['blocked_reason', 'failure_reason']);
        if (structuredReason) return compact(structuredReason, 260);
        const candidates = [
            task.error,
            task.result,
            ...(task.messages || []).map((message) => message.body),
        ].map(asText).filter(Boolean);
        const important = /(authentication_error|permission denied|fatal:|traceback|exception|failed|error:|exit code [1-9]|mmap failed|resource deadlock|blocked)/i;
        const found = candidates
            .flatMap((text) => text.split(/\n+/))
            .map((line) => line.trim())
            .find((line) => important.test(line));
        if (!found) return '';
        if (/authentication_error/i.test(found)) return 'authentication_error: credentials are invalid, expired, or unavailable.';
        if (/permission denied/i.test(found)) return 'Permission denied: the agent could not access the required GitHub/repo resource.';
        if (/mmap failed|resource deadlock/i.test(found)) return 'Git operation hit a resource/deadlock problem; retry or serialize git sync.';
        return compact(found, 260);
    }

    function buildCausalModel(task) {
        const agent = deriveAgent(task);
        const state = normalizedState(task);
        const tools = inferTools(task);
        const failure = failureReason(task);
        const meta = readMetadata(task);
        const trigger = firstMetadataValue(task, ['triggered_by']) || 'User';
        const entrypoint = firstMetadataValue(task, ['entrypoint']) || 'parses request and decides whether to route, remember, answer, or code';
        const nodes = [
            {label: trigger === 'telegram' ? 'User / Telegram' : compact(trigger, 42), detail: compact(taskTitle(task), 84), tone: 'user'},
            {label: 'JARVIS', detail: compact(entrypoint, 96), tone: 'core'},
            {label: 'Bridge queue', detail: compact(task.id || 'task dispatch', 84), tone: 'bridge'},
            {label: AGENT_LABELS[agent] || agent, detail: compact(agentReason(task, agent), 96), tone: 'agent'},
            {label: tools.map((tool) => tool.label).join(' + '), detail: tools.map((tool) => tool.detail).join(' / '), tone: 'tool'},
            {label: state === 'failed' ? 'Failed' : state === 'blocked' ? 'Blocked' : state === 'done' ? 'Done' : state === 'running' ? 'Running' : 'Pending', detail: failure || compact(task.result || task.error || 'waiting for next event', 96), tone: state},
        ];
        return {agent, state, tools, failure, nodes, meta};
    }

    function timelineEvents(task) {
        const events = [];
        if (task.created_at) {
            events.push({
                time: task.created_at,
                actor: 'Bridge',
                title: 'Task created',
                body: taskTitle(task),
            });
        }
        (task.messages || []).slice(-10).forEach((message) => {
            const meta = readMetadata(message);
            const detail = meta.blocked_reason || meta.route_reason || meta.status || meta.event || message.body || '';
            events.push({
                time: message.created_at,
                actor: `${message.sender || '?'} -> ${message.receiver || '?'}`,
                title: meta.event || message.type || 'message',
                body: compact(detail === meta.event ? message.body || '' : detail, 280),
            });
        });
        const failure = failureReason(task);
        if (failure || task.result || task.error) {
            events.push({
                time: task.updated_at || task.created_at,
                actor: 'Result',
                title: normalizedState(task),
                body: failure || compact(task.result || task.error, 280),
            });
        } else if (task.updated_at && task.updated_at !== task.created_at) {
            events.push({
                time: task.updated_at,
                actor: 'Bridge',
                title: 'Last update',
                body: normalizedState(task),
            });
        }
        return events;
    }

    function renderCausalView(task) {
        if (!selectedTaskEl || !causalSummaryEl || !causalGraphEl || !causalReasonsEl || !causalTimelineEl) return;
        if (!task) {
            selectedTaskEl.textContent = 'No task selected';
            causalSummaryEl.textContent = 'Waiting for Bridge data';
            causalGraphEl.innerHTML = '<div class="workshop-empty">No recent Bridge tasks.</div>';
            causalReasonsEl.innerHTML = '<div class="workshop-empty">No decision data yet.</div>';
            causalTimelineEl.innerHTML = '<div class="workshop-empty">No messages yet.</div>';
            return;
        }

        const model = buildCausalModel(task);
        const messageCount = (task.messages || []).length;
        selectedTaskEl.textContent = taskTitle(task);
        causalSummaryEl.textContent = `${model.state} · ${AGENT_LABELS[model.agent] || model.agent} · ${messageCount} messages · ${shortTime(task.updated_at || task.created_at)}`;
        causalGraphEl.innerHTML = model.nodes.map((node, idx) => `
            <div class="workshop-flow-step workshop-flow-${esc(node.tone)}">
                <div class="workshop-flow-node">
                    <strong>${esc(node.label)}</strong>
                    <span>${esc(node.detail)}</span>
                </div>
                ${idx < model.nodes.length - 1 ? '<div class="workshop-flow-edge"><span>triggers</span></div>' : ''}
            </div>
        `).join('');

        const reasons = [
            agentReason(task, model.agent),
            `Tools inferred: ${model.tools.map((tool) => `${tool.label} (${tool.detail})`).join(', ')}.`,
            `State normalized from Bridge status/result as ${model.state}.`,
        ];
        if (model.meta.entrypoint) reasons.unshift(`Entrypoint: ${model.meta.entrypoint}.`);
        if (Array.isArray(model.meta.calls) && model.meta.calls.length) {
            reasons.push(`Calls planned: ${model.meta.calls.join(' -> ')}.`);
        }
        if (model.failure) reasons.push(`Blocker: ${model.failure}`);
        causalReasonsEl.innerHTML = reasons.map((reason) => `<div class="workshop-reason">${esc(reason)}</div>`).join('');

        const events = timelineEvents(task);
        causalTimelineEl.innerHTML = events.length ? events.map((event) => `
            <div class="workshop-time-event">
                <div class="workshop-time-meta">
                    <span>${esc(shortTime(event.time))}</span>
                    <strong>${esc(event.actor)}</strong>
                    <em>${esc(event.title)}</em>
                </div>
                <p>${esc(event.body || '-')}</p>
            </div>
        `).join('') : '<div class="workshop-empty">No messages yet.</div>';
    }

    function markSelectedTask() {
        document.querySelectorAll('[data-task-id]').forEach((el) => {
            el.classList.toggle('is-selected', String(el.dataset.taskId) === String(selectedTaskId));
        });
    }

    function updateCounters(tasks) {
        const counts = {running: 0, pending: 0, blocked: 0, done: 0};
        tasks.forEach((task) => {
            const state = normalizedState(task);
            if (state === 'failed' || state === 'blocked') counts.blocked += 1;
            else if (state === 'done') counts.done += 1;
            else if (state === 'running') counts.running += 1;
            else if (state === 'pending') counts.pending += 1;
        });
        Object.entries(counts).forEach(([key, value]) => {
            const el = document.getElementById(`workshop-count-${key}`);
            if (el) el.textContent = value;
        });
    }

    function updateAgents(tasks) {
        const byAgent = {};
        document.querySelectorAll('[data-workshop-agent]').forEach((el) => {
            const id = el.dataset.workshopAgent;
            byAgent[id] = {el, states: [], count: 0};
            el.classList.remove('is-running', 'is-pending', 'is-done', 'is-blocked', 'is-failed', 'is-active');
        });

        tasks.forEach((task) => {
            const agent = deriveAgent(task);
            if (!byAgent[agent]) return;
            byAgent[agent].states.push(normalizedState(task));
            byAgent[agent].count += 1;
        });

        Object.entries(byAgent).forEach(([agent, entry]) => {
            const stateEl = entry.el.querySelector('.workshop-agent-state');
            if (!entry.count) {
                if (stateEl) stateEl.textContent = 'idle';
                return;
            }
            const states = entry.states;
            let state = 'pending';
            if (states.some((s) => s === 'running')) state = 'running';
            else if (states.some((s) => s === 'blocked' || s === 'failed')) state = 'blocked';
            else if (states.some((s) => s === 'pending')) state = 'pending';
            else if (states.every((s) => s === 'done' || s === 'cancelled')) state = 'done';
            entry.el.classList.add('is-active', `is-${state}`);
            if (stateEl) stateEl.textContent = `${state} · ${entry.count}`;
        });
    }

    function renderMarkers(tasks) {
        const visible = tasks.slice(0, 18);
        markersEl.innerHTML = visible.map((task, idx) => {
            const agent = deriveAgent(task);
            const pos = AGENT_POSITIONS[agent] || AGENT_POSITIONS.BUILDER;
            const state = normalizedState(task);
            const selected = String(taskId(task)) === String(selectedTaskId) ? ' is-selected' : '';
            const dx = ((idx % 3) - 1) * 3.2;
            const dy = (Math.floor(idx / 3) % 3) * 5.5;
            return `
                <button class="workshop-marker workshop-marker-${state}${selected}" data-task-id="${esc(task.id)}"
                    style="left:${pos.x + dx}%;top:${pos.y + 12 + dy}%"
                    title="${esc(taskTitle(task))}">
                    <span>${esc(agent.slice(0, 2))}</span>
                </button>`;
        }).join('');
    }

    function renderTaskList(tasks) {
        if (!tasks.length) {
            taskList.innerHTML = '<div class="workshop-empty">No recent Bridge tasks.</div>';
            return;
        }
        taskList.innerHTML = tasks.slice(0, 12).map((task) => {
            const state = normalizedState(task);
            const agent = deriveAgent(task);
            const messageCount = (task.messages || []).length;
            const selected = String(taskId(task)) === String(selectedTaskId) ? ' is-selected' : '';
            return `
                <button class="workshop-task workshop-task-${state}${selected}" data-task-id="${esc(task.id)}">
                    <span class="workshop-task-top">
                        <code>${esc(String(task.id || '').slice(0, 12))}</code>
                        <em>${esc(AGENT_LABELS[agent] || agent)}</em>
                        <strong>${esc(state)}</strong>
                    </span>
                    <span class="workshop-task-title">${esc(taskTitle(task))}</span>
                    <span class="workshop-task-meta">${esc(shortTime(task.updated_at || task.created_at))} · ${messageCount} messages</span>
                </button>`;
        }).join('');
    }

    function messageTimeline(task) {
        const messages = (task.messages || []).slice(-12);
        if (!messages.length) return '<div class="workshop-empty">No Bridge messages yet.</div>';
        return messages.map((message) => `
            <div class="workshop-trace-msg">
                <div class="workshop-trace-meta">
                    <span>${esc(shortTime(message.created_at))}</span>
                    <strong>${esc(message.sender || '?')} -> ${esc(message.receiver || '?')}</strong>
                    <em>${esc(message.type || 'message')}</em>
                </div>
                <div class="workshop-trace-body">${esc(message.body || '').slice(0, 2000)}</div>
            </div>
        `).join('');
    }

    function openTask(taskId) {
        const task = latestTasks.find((item) => String(item.id) === String(taskId));
        if (!task || !drawer || !drawerContent) return;
        selectedTaskId = String(task.id || '');
        renderCausalView(task);
        markSelectedTask();
        const state = normalizedState(task);
        const agent = deriveAgent(task);
        drawerContent.innerHTML = `
            <div class="workshop-drawer-head">
                <div>
                    <span class="workshop-side-kicker">${esc(AGENT_LABELS[agent] || agent)} trace</span>
                    <h3>${esc(taskTitle(task))}</h3>
                </div>
                <span class="workshop-drawer-state workshop-task-${state}">${esc(state)}</span>
            </div>
            <div class="workshop-drawer-grid">
                <div><span>Task</span><strong>${esc(task.id || '-')}</strong></div>
                <div><span>Role</span><strong>${esc(task.agent_role || 'AUTO')}</strong></div>
                <div><span>Created</span><strong>${esc(shortTime(task.created_at))}</strong></div>
                <div><span>Updated</span><strong>${esc(shortTime(task.updated_at))}</strong></div>
            </div>
            <div class="workshop-trace">${messageTimeline(task)}</div>
        `;
        drawer.classList.remove('hidden');
    }

    function bindTaskClicks() {
        document.querySelectorAll('[data-task-id]').forEach((el) => {
            el.addEventListener('click', () => openTask(el.dataset.taskId));
        });
    }

    async function refreshWorkshop() {
        if (statusEl) statusEl.textContent = 'loading';
        try {
            const res = await fetch('/api/bridge/tasks?limit=40&include_messages=1', {cache: 'no-store'});
            if (!res.ok) throw new Error(`HTTP ${res.status}`);
            const data = await res.json();
            latestTasks = data.tasks || [];
            if (!latestTasks.some((task) => String(task.id || '') === String(selectedTaskId))) {
                selectedTaskId = latestTasks.length ? String(latestTasks[0].id || '') : null;
            }
            updateCounters(latestTasks);
            updateAgents(latestTasks);
            renderMarkers(latestTasks);
            renderTaskList(latestTasks);
            bindTaskClicks();
            renderCausalView(latestTasks.find((task) => String(task.id || '') === String(selectedTaskId)));
            markSelectedTask();
            if (statusEl) statusEl.textContent = `${latestTasks.length} tasks`;
        } catch (err) {
            latestTasks = [];
            selectedTaskId = null;
            updateCounters([]);
            updateAgents([]);
            markersEl.innerHTML = '';
            taskList.innerHTML = `<div class="workshop-empty">Bridge unavailable: ${esc(err.message)}</div>`;
            renderCausalView(null);
            if (statusEl) statusEl.textContent = 'offline';
        }
    }

    document.querySelectorAll('[data-workshop-agent]').forEach((el) => {
        el.addEventListener('click', () => {
            const agent = el.dataset.workshopAgent;
            const task = latestTasks.find((item) => deriveAgent(item) === agent);
            if (task) openTask(task.id);
        });
    });
    if (refreshBtn) refreshBtn.addEventListener('click', refreshWorkshop);
    if (drawerClose) drawerClose.addEventListener('click', () => drawer.classList.add('hidden'));
    if (drawer) drawer.addEventListener('click', (event) => {
        if (event.target === drawer) drawer.classList.add('hidden');
    });

    window.AgentWorkshopRefresh = refreshWorkshop;
    refreshWorkshop();
    setInterval(refreshWorkshop, 5000);
})();

// ══════════════════════════════════════════════════════════════
// ── Phase 1: Cmd+K Command Palette ──
// ══════════════════════════════════════════════════════════════
(function initCommandPalette() {
    // Build palette data
    const commands = [];

    // Navigation commands
    document.querySelectorAll('.sidebar-nav a[data-target]').forEach(a => {
        const label = a.textContent.trim().replace(/\d+$/, '').trim();
        commands.push({
            label: `Go to ${label}`,
            category: 'nav',
            action: () => { a.click(); }
        });
    });

    // Agent commands
    document.querySelectorAll('.ag').forEach(el => {
        const id = el.querySelector('.ag-id')?.textContent?.trim();
        if (id) {
            commands.push({
                label: `Agent: ${id}`,
                category: 'agent',
                action: () => { el.scrollIntoView({behavior:'smooth'}); el.classList.add('ag-highlight'); setTimeout(()=>el.classList.remove('ag-highlight'),2000); }
            });
        }
    });

    // Project commands
    document.querySelectorAll('#projects tbody tr').forEach(tr => {
        const name = tr.querySelector('.proj-name')?.textContent?.trim();
        if (name) {
            commands.push({
                label: `Project: ${name}`,
                category: 'project',
                action: () => { tr.scrollIntoView({behavior:'smooth'}); tr.classList.add('row-highlight'); setTimeout(()=>tr.classList.remove('row-highlight'),2000); }
            });
        }
    });

    // Focus commands from projects
    document.querySelectorAll('#projects tbody tr').forEach(tr => {
        const name = tr.querySelector('.proj-name')?.textContent?.trim();
        if (name) {
            commands.push({
                label: `Focus: ${name}`,
                category: 'focus',
                action: () => { location.href = `${location.pathname}?focus=${encodeURIComponent(name)}`; }
            });
        }
    });

    // Action commands
    commands.push({
        label: 'Rebuild Dashboard',
        category: 'action',
        action: () => postLocal('/api/rebuild').then(ok => {
            if (ok) showToast('Rebuild triggered');
            else showToast('Local API offline', 'warn');
        })
    });
    commands.push({
        label: 'Launch Agents',
        category: 'action',
        action: () => { document.getElementById('launchBtn')?.click(); }
    });
    commands.push({
        label: 'Refresh Page',
        category: 'action',
        action: () => location.reload()
    });
    commands.push({
        label: 'Clear Focus',
        category: 'action',
        action: () => { location.href = location.pathname; }
    });

    // Create palette DOM
    const palette = document.createElement('div');
    palette.className = 'cmd-palette hidden';
    palette.innerHTML = `
        <div class="cmd-backdrop"></div>
        <div class="cmd-dialog">
            <input class="cmd-input" type="text" placeholder="Search commands, agents, projects..." autofocus>
            <div class="cmd-results"></div>
            <div class="cmd-footer">
                <span class="cmd-hint">↑↓ navigate</span>
                <span class="cmd-hint">↵ select</span>
                <span class="cmd-hint">esc close</span>
            </div>
        </div>
    `;
    document.body.appendChild(palette);

    const input = palette.querySelector('.cmd-input');
    const results = palette.querySelector('.cmd-results');
    const backdrop = palette.querySelector('.cmd-backdrop');
    let selectedIdx = 0;
    let filtered = [];

    function render(query) {
        filtered = query
            ? commands.filter(c => c.label.toLowerCase().includes(query.toLowerCase()))
            : commands.slice(0, 10);
        selectedIdx = 0;
        results.innerHTML = filtered.map((c, i) => `
            <div class="cmd-item ${i===0?'cmd-selected':''}" data-idx="${i}">
                <span class="cmd-cat">${c.category}</span>
                <span class="cmd-label">${c.label}</span>
            </div>
        `).join('') || '<div class="cmd-empty">No results</div>';
    }

    function updateSelection() {
        results.querySelectorAll('.cmd-item').forEach((el, i) => {
            el.classList.toggle('cmd-selected', i === selectedIdx);
        });
        results.querySelector('.cmd-selected')?.scrollIntoView({block:'nearest'});
    }

    function execute() {
        if (filtered[selectedIdx]) {
            close();
            filtered[selectedIdx].action();
        }
    }

    function open() {
        palette.classList.remove('hidden');
        input.value = '';
        render('');
        setTimeout(() => input.focus(), 50);
    }

    function close() {
        palette.classList.add('hidden');
    }

    input.addEventListener('input', () => render(input.value));
    input.addEventListener('keydown', (e) => {
        if (e.key === 'ArrowDown') { e.preventDefault(); selectedIdx = Math.min(selectedIdx+1, filtered.length-1); updateSelection(); }
        else if (e.key === 'ArrowUp') { e.preventDefault(); selectedIdx = Math.max(selectedIdx-1, 0); updateSelection(); }
        else if (e.key === 'Enter') { e.preventDefault(); execute(); }
        else if (e.key === 'Escape') { close(); }
    });
    results.addEventListener('click', (e) => {
        const item = e.target.closest('.cmd-item');
        if (item) { selectedIdx = parseInt(item.dataset.idx); execute(); }
    });
    backdrop.addEventListener('click', close);

    // Global shortcut: Cmd+K or Ctrl+K
    document.addEventListener('keydown', (e) => {
        if ((e.metaKey || e.ctrlKey) && e.key === 'k') {
            e.preventDefault();
            palette.classList.contains('hidden') ? open() : close();
        }
    });

    // Expose for keyboard shortcut
    window._cmdPalette = { open, close };
})();

// ══════════════════════════════════════════════════════════════
// ── Phase 1: Keyboard Shortcuts ──
// ══════════════════════════════════════════════════════════════
(function initKeyboardShortcuts() {
    const navLinks = document.querySelectorAll('.sidebar-nav a[data-target]');
    const navArray = Array.from(navLinks);

    document.addEventListener('keydown', (e) => {
        // Skip if in input/textarea or palette open
        if (e.target.tagName === 'INPUT' || e.target.tagName === 'TEXTAREA') return;
        if (e.metaKey || e.ctrlKey || e.altKey) return;

        // 1-8 for sections
        const num = parseInt(e.key);
        if (num >= 1 && num <= navArray.length) {
            e.preventDefault();
            navArray[num - 1].click();
            return;
        }

        switch(e.key) {
            case 'r':
                e.preventDefault();
                location.reload();
                break;
            case '/':
                e.preventDefault();
                if (window._cmdPalette) window._cmdPalette.open();
                break;
            case '?':
                showToast('Shortcuts: 1-8 sections, / search, r refresh, ? help');
                break;
        }
    });
})();

// ══════════════════════════════════════════════════════════════
// ── Phase 2: Focus Mode ──
// ══════════════════════════════════════════════════════════════
(function initFocusMode() {
    const params = new URLSearchParams(location.search);
    const focus = params.get('focus');
    if (!focus) return;

    const focusLower = focus.toLowerCase();

    // Show focus indicator
    const indicator = document.createElement('div');
    indicator.className = 'focus-indicator';
    indicator.innerHTML = `<span class="focus-label">Focus: <strong>${focus}</strong></span><a class="focus-clear" href="${location.pathname}">× Clear</a>`;
    document.querySelector('.main')?.prepend(indicator);

    // Filter project rows — hide non-matching
    document.querySelectorAll('#projects tbody tr, #done tbody tr').forEach(tr => {
        const name = tr.querySelector('.proj-name')?.textContent?.trim().toLowerCase() || '';
        if (!name.includes(focusLower)) {
            tr.style.display = 'none';
        }
    });

    // Filter agent cards — dim non-matching
    document.querySelectorAll('.ag').forEach(el => {
        const badges = el.querySelector('.ag-badges')?.textContent?.toLowerCase() || '';
        const id = el.querySelector('.ag-id')?.textContent?.toLowerCase() || '';
        if (!badges.includes(focusLower) && !id.includes(focusLower)) {
            el.style.opacity = '0.3';
            el.style.pointerEvents = 'none';
        }
    });
})();

// ══════════════════════════════════════════════════════════════
// ── Toast notification helper ──
// ══════════════════════════════════════════════════════════════
function showToast(msg, type) {
    let container = document.querySelector('.toast-container');
    if (!container) {
        container = document.createElement('div');
        container.className = 'toast-container';
        document.body.appendChild(container);
    }
    const toast = document.createElement('div');
    toast.className = `toast ${type === 'warn' ? 'toast-warn' : 'toast-info'}`;
    toast.textContent = msg;
    container.appendChild(toast);
    setTimeout(() => { toast.classList.add('toast-out'); setTimeout(() => toast.remove(), 300); }, 3000);
}

// ══════════════════════════════════════════════════════════════
// ── Existing functionality ──
// ══════════════════════════════════════════════════════════════

function setOrchMeta(text) {
    const metaEl = document.querySelector('.orch-meta');
    if (metaEl) metaEl.textContent = text;
}

function escapeHtml(value) {
    return String(value ?? '')
        .replaceAll('&', '&amp;')
        .replaceAll('<', '&lt;')
        .replaceAll('>', '&gt;')
        .replaceAll('"', '&quot;')
        .replaceAll("'", '&#39;');
}

async function postLocal(path, data) {
    try {
        const res = await fetch(`${LOCAL_API}${path}`, {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify(data || {})
        });
        if (!res.ok) return false;
        return true;
    } catch (e) {
        return false;
    }
}

async function refreshLocalServices() {
    const summaryEl = document.getElementById('local-services-summary');
    const listEl = document.getElementById('local-services-list');
    if (!summaryEl || !listEl) return;
    try {
        const res = await fetch(`${LOCAL_API}/api/local-services?ts=${Date.now()}`, {cache: 'no-store'});
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const data = await res.json();
        summaryEl.textContent = `${data.enabled_count}/${data.launchd_total} launchd enabled · ${data.running_count}/${data.total} running`;
        const rows = (data.items || []).map(item => {
            const dotCls = item.running
                ? 'live-health-ok'
                : (item.status === 'disabled' ? 'live-health-off' : 'live-health-warn');
            const enabledLabel = item.enabled === null
                ? item.status
                : (item.enabled ? 'enabled' : 'disabled');
            const meta = [enabledLabel, item.kind, item.detail].filter(Boolean).join(' · ');
            return `<div class="live-svc"><span class="live-dot-sm ${dotCls}"></span><span class="live-svc-name">${escapeHtml(item.name)}</span><span class="live-svc-age">${escapeHtml(meta)}</span></div>`;
        }).join('');
        listEl.innerHTML = rows || '<div class="live-empty">No local services configured</div>';
    } catch (e) {
        summaryEl.textContent = 'Local API unavailable';
        listEl.innerHTML = '<div class="live-empty">Open the dashboard on this Mac while `dashboard-server.py` is running to see local service state.</div>';
    }
}

async function ensureGithubToken(allowPrompt) {
    if (!allowPrompt) return false;
    try {
        const statusRes = await fetch(`${LOCAL_API}/api/github/token`);
        if (statusRes.ok) {
            const status = await statusRes.json();
            if (status && status.has_token) return true;
        }
    } catch (e) {}
    const token = prompt('GitHub PAT (stored on local dashboard server only):');
    if (!token) return false;
    try {
        const saveRes = await fetch(`${LOCAL_API}/api/github/token`, {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({token})
        });
        return saveRes.ok;
    } catch (e) {
        return false;
    }
}

document.querySelectorAll('.oslider-item:not(.agent-model-item)').forEach(el => {
    el.style.cursor = 'pointer';
    el.addEventListener('click', async function(e) {
        e.preventDefault(); e.stopPropagation();
        const modeMap = {'CC':'claude-claude','CX':'claude-codex','XX':'codex-codex'};
        const mode = modeMap[this.textContent.trim()];
        if (!mode) return;
        this.closest('.oslider').querySelectorAll('.oslider-item').forEach(s => s.classList.remove('oslider-active'));
        this.classList.add('oslider-active');
        const descMap = {'claude-claude':'Claude + Claude','claude-codex':'Claude + Codex','codex-codex':'Codex + Codex'};
        const descEl = document.querySelector('.orch-desc');
        if (descEl) descEl.textContent = descMap[mode] || mode;
        setOrchMeta('Applying mode...');
        const localOk = await postLocal('/api/mode', {mode});
        let ghOk = false;
        if (localOk) {
            ghOk = await ghCommit(
                GH_MODE_PATH,
                {mode, ts: new Date().toISOString(), source: 'dashboard'},
                `mode: ${mode}`,
                {allowPrompt: false}
            );
            setOrchMeta(ghOk ? 'Applied locally + synced to GitHub' : 'Applied locally (cloud sync pending)');
        } else {
            setOrchMeta('Local API offline; queueing via GitHub...');
            ghOk = await ghCommit(
                GH_MODE_PATH,
                {mode, ts: new Date().toISOString(), source: 'dashboard'},
                `mode: ${mode}`,
                {allowPrompt: true}
            );
            if (ghOk) setOrchMeta('Queued — applies on next rebuild (~5 min)');
        }
        const ok = localOk || ghOk;
        if (ok) {
            return;
        } else {
            setOrchMeta('Mode switch failed (local + GitHub).');
            location.reload();
        }
    });
});

// ── Orchestrator ON/OFF toggle — GitHub API + local apply ──
const orchToggleInput = document.getElementById('orchToggleInput');
if (orchToggleInput) orchToggleInput.addEventListener('change', async function() {
    const cb = this;
    const on = cb.checked;
    const grid = document.querySelector('.orch-grid');
    const status = document.querySelector('.orch-master-status');
    status.textContent = on ? 'STARTING...' : 'STOPPING...';
    status.className = 'orch-master-status';

    const localOk = await postLocal('/api/orchestrator/toggle', {active: on});
    const ghOk = await ghCommit(
        'pause-request.json',
        {paused: !on, ts: new Date().toISOString(), source: 'dashboard'},
        `orchestrator: ${on ? 'resume' : 'pause'}`,
        {allowPrompt: !localOk}
    );
    const applied = localOk || ghOk;

    // 3. Update UI
    if (on) {
        grid.classList.remove('orch-disabled');
        status.textContent = localOk ? 'RUNNING (local)' : (ghOk ? 'RUNNING (queued)' : 'RUNNING (failed)');
        status.className = 'orch-master-status orch-status-on';
    } else {
        grid.classList.add('orch-disabled');
        status.textContent = localOk ? 'PAUSED (local)' : (ghOk ? 'PAUSED (queued)' : 'PAUSED (failed)');
        status.className = 'orch-master-status orch-status-off';
    }
    if (!applied) {
        // Revert checkbox if neither method worked
        cb.checked = !on;
        status.textContent = on ? 'PAUSED' : 'RUNNING';
        status.className = on ? 'orch-master-status orch-status-off' : 'orch-master-status orch-status-on';
        grid.classList.toggle('orch-disabled', on);
        alert('Could not toggle orchestrator. Check GitHub token or localhost server.');
    }
});

// ── Launch Agents ──
async function ghCommit(path, data, msg, options) {
    const opts = options || {};
    const allowPrompt = opts.allowPrompt !== false;
    const hasToken = await ensureGithubToken(allowPrompt);
    if (!hasToken) return false;
    try {
        const res = await fetch(`${LOCAL_API}/api/github/commit`, {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({path, message: msg, data})
        });
        if (res.ok) return true;
        if (res.status === 401 && allowPrompt) {
            await fetch(`${LOCAL_API}/api/github/token`, {method: 'DELETE'});
            const refreshed = await ensureGithubToken(true);
            if (!refreshed) return false;
            const retry = await fetch(`${LOCAL_API}/api/github/commit`, {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({path, message: msg, data})
            });
            return retry.ok;
        }
    } catch (e) {}
    return false;
}

async function launchAgents() {
    const btn = document.getElementById('launchBtn');
    if (!btn) return;
    btn.textContent = 'Launching...';
    btn.classList.add('running');
    const localOk = await postLocal('/api/orchestrator/run', {source:'dashboard'});
    const ghOk = await ghCommit(
        'run-request.json',
        {action:'run', ts: new Date().toISOString(), source:'dashboard'},
        'run: launch agents',
        {allowPrompt: !localOk}
    );
    if (localOk || ghOk) {
        btn.textContent = localOk ? 'Launched now (local)' : 'Queued — starts on next cycle (~5 min)';
        setTimeout(() => { btn.textContent = 'Launch Agents'; btn.classList.remove('running'); }, 5000);
    } else {
        btn.textContent = 'Launch Agents';
        btn.classList.remove('running');
    }
}

// ── Per-agent model switcher ──
document.querySelectorAll('.agent-model-item').forEach(el => {
    el.addEventListener('click', async function(e) {
        e.preventDefault(); e.stopPropagation();
        const agent = this.dataset.agent;
        const model = this.dataset.model;
        if (!agent || !model) return;
        // Update UI: only within same agent's slider
        this.closest('.agent-model-slider').querySelectorAll('.oslider-item').forEach(s => s.classList.remove('oslider-active'));
        this.classList.add('oslider-active');
        const label = this.closest('.agent-model-card').querySelector('.agent-model-current');
        if (label) label.textContent = model;
        const localOk = await postLocal('/api/model', {agent, model});
        const ghOk = await ghCommit(
            'model-request.json',
            {agent, model, ts: new Date().toISOString(), source: 'dashboard'},
            `model: ${agent}=${model}`,
            {allowPrompt: !localOk}
        );
        if (localOk || ghOk) {
            if (label) label.textContent = localOk ? (model + ' (applied)') : (model + ' (queued)');
        } else {
            // Rollback UI
            if (label) label.textContent = 'error — reload';
            setTimeout(() => location.reload(), 2000);
        }
    });
});
refreshLocalServices();
setInterval(refreshLocalServices, 15000);

// ══════════════════════════════════════════════════════════════
// ── Atlas: Hygiene Timer ──
// ══════════════════════════════════════════════════════════════
(function initHygieneTimer() {
    function update() {
        var el = document.getElementById('hygiene-timer');
        if (!el) return;
        var now = new Date();
        var utcMs = now.getTime() + now.getTimezoneOffset() * 60000;
        var klNow = new Date(utcMs + 8 * 3600000);
        var next = new Date(klNow);
        next.setHours(9, 0, 0, 0);
        if (klNow.getHours() >= 9) next.setDate(next.getDate() + 1);
        var diffMs = next.getTime() - klNow.getTime();
        var hours = Math.floor(diffMs / 3600000);
        var mins = Math.floor((diffMs % 3600000) / 60000);
        if (hours === 0 && mins <= 5) {
            el.innerHTML = '<span class="timer-active">Running now...</span>';
        } else {
            el.textContent = hours + 'h ' + mins + 'm';
        }
    }
    update();
    setInterval(update, 60000);
})();

// ══════════════════════════════════════════════════════════════
// ── Agent Theater: animated human-facing task flow ──
// ══════════════════════════════════════════════════════════════
(function initAgentTheater() {
    const stage = document.getElementById('theater-stage');
    const runnersEl = document.getElementById('theater-runners');
    const statusEl = document.getElementById('theater-status');
    const currentTitleEl = document.getElementById('theater-current-title');
    const currentEl = document.getElementById('theater-current');
    const storyEl = document.getElementById('theater-story');
    const storyCountEl = document.getElementById('theater-story-count');
    const refreshBtn = document.getElementById('theater-refresh');
    const opsServicesEl = document.getElementById('theater-ops-services');
    const opsLiveEl = document.getElementById('theater-ops-live');
    const opsBlockerEl = document.getElementById('theater-ops-blocker');
    const opsAuthEl = document.getElementById('theater-ops-auth');
    const opsNextEl = document.getElementById('theater-ops-next');
    const managerSprite = document.getElementById('manager-sprite');
    const managerDetails = document.getElementById('manager-details');
    const managerFields = Object.fromEntries(
        [...document.querySelectorAll('[data-manager-field]')].map((el) => [el.dataset.managerField, el])
    );
    if (!stage || !runnersEl || !currentEl || !storyEl) return;

    const LIVE_WINDOW_MS = 6 * 60 * 60 * 1000;

    const STATIONS = {
        USER: {x: 12, y: 55},
        JARVIS: {x: 28, y: 34},
        SUPERVISOR: {x: 39, y: 38},
        BRIDGE: {x: 44, y: 50},
        ROUTER: {x: 39, y: 38},
        PLANNER: {x: 39, y: 38},
        BUILDER: {x: 63, y: 32},
        TESTER: {x: 77, y: 48},
        DEPLOYER: {x: 86, y: 69},
        VAULT: {x: 52, y: 72},
        GITHUB: {x: 24, y: 76},
    };
    const LABELS = {
        USER: 'You',
        JARVIS: 'Jarvis',
        SUPERVISOR: 'Supervisor',
        BRIDGE: 'Bridge',
        ROUTER: 'Router',
        PLANNER: 'Planner',
        BUILDER: 'Builder',
        TESTER: 'Tester',
        DEPLOYER: 'Deployer',
        VAULT: 'Vault',
        GITHUB: 'GitHub',
    };
    const ROUTES = {
        SUPERVISOR: ['USER', 'JARVIS', 'SUPERVISOR', 'BRIDGE'],
        ROUTER: ['USER', 'JARVIS', 'SUPERVISOR', 'BRIDGE', 'JARVIS'],
        PLANNER: ['USER', 'JARVIS', 'SUPERVISOR', 'BRIDGE', 'PLANNER'],
        BUILDER: ['USER', 'JARVIS', 'SUPERVISOR', 'BRIDGE', 'BUILDER'],
        TESTER: ['USER', 'JARVIS', 'SUPERVISOR', 'BRIDGE', 'BUILDER', 'TESTER'],
        DEPLOYER: ['USER', 'JARVIS', 'SUPERVISOR', 'BRIDGE', 'BUILDER', 'TESTER', 'DEPLOYER'],
        VAULT: ['USER', 'JARVIS', 'SUPERVISOR', 'BRIDGE', 'VAULT'],
        GITHUB: ['USER', 'JARVIS', 'SUPERVISOR', 'BRIDGE', 'BUILDER', 'GITHUB'],
    };
    const MANAGER_STATE_CLASSES = {
        'в очереди': 'queued',
        'работает': 'working',
        'готово': 'done',
        'нужно решение Марка': 'decision',
        'ошибка': 'error',
    };
    const MANAGER_VISUAL_CLASSES = ['is-idle', 'is-queued', 'is-working', 'is-done', 'is-decision', 'is-error'];
    let theaterTasks = [];
    let theaterSelectedId = null;
    const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)');
    let theaterFrame = 0;

    const escTheater = (value) => String(value ?? '').replace(/[&<>"']/g, (ch) => ({
        '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
    }[ch]));

    function theaterText(value) {
        if (value == null) return '';
        if (typeof value === 'string') return value;
        try { return JSON.stringify(value); } catch (_) { return String(value); }
    }

    function theaterCompact(value, limit = 120) {
        const text = theaterText(value).replace(/\s+/g, ' ').trim();
        return text.length > limit ? text.slice(0, limit - 3).trim() + '...' : text;
    }

    function theaterTime(raw) {
        if (!raw) return '';
        const d = new Date(raw);
        if (Number.isNaN(d.getTime())) return String(raw).slice(0, 16);
        return d.toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'});
    }

    function renderManagerEvent(projection) {
        if (!managerSprite || !managerDetails) return;
        const active = projection?.active === true
            && projection.details && projection.station
            && MANAGER_STATE_CLASSES[projection.state];
        const details = active ? projection.details : {
            project: '—',
            time: '—',
            status: 'idle',
            next_step: 'Нет свежего события.',
        };

        managerSprite.classList.remove(...MANAGER_VISUAL_CLASSES);
        managerSprite.classList.add(active ? `is-${MANAGER_STATE_CLASSES[projection.state]}` : 'is-idle');
        managerSprite.dataset.managerState = active ? projection.state : 'idle';
        managerSprite.style.setProperty('--manager-x', active ? String(projection.station.x) : '50');
        managerSprite.style.setProperty('--manager-y', active ? String(projection.station.y) : '52');
        managerSprite.title = active ? `${details.project} · ${details.status}` : 'MAIN MANAGER · idle';
        const stateLabel = managerSprite.querySelector('.manager-state');
        if (stateLabel) stateLabel.textContent = details.status;
        for (const field of ['project', 'time', 'status', 'next_step']) {
            if (managerFields[field]) managerFields[field].textContent = String(details[field] ?? '—');
        }
    }

    function theaterMeta(item) {
        const raw = item?.metadata ?? item?.meta ?? null;
        if (!raw) return {};
        if (typeof raw === 'object') return raw;
        try {
            const parsed = JSON.parse(raw);
            return parsed && typeof parsed === 'object' ? parsed : {};
        } catch (_) {
            return {};
        }
    }

    function theaterAllMeta(task) {
        return [theaterMeta(task), ...(task.messages || []).map(theaterMeta)];
    }

    function theaterFirstMeta(task, keys) {
        for (const meta of theaterAllMeta(task)) {
            for (const key of keys) {
                if (meta[key] != null && meta[key] !== '') return meta[key];
            }
        }
        return '';
    }

    function theaterState(task) {
        const raw = String(task.status || task.state || '').toLowerCase();
        const result = `${task.error || ''} ${theaterText(task.result)}`.toLowerCase();
        if (result.match(/\b(authentication_error|failed|traceback|exception|exit code [1-9]|permission denied|fatal:|error: 4\d\d|error: 5\d\d)\b/)) return 'failed';
        if (['done', 'complete', 'completed', 'success', 'succeeded'].includes(raw)) return 'done';
        if (['failed', 'error'].includes(raw)) return 'failed';
        if (['blocked', 'waiting', 'needs_input'].includes(raw)) return 'blocked';
        if (['cancelled', 'canceled'].includes(raw)) return 'cancelled';
        if (['running', 'in_progress', 'working', 'active'].includes(raw)) return 'running';
        return 'pending';
    }

    function theaterTaskTime(task) {
        const raw = task?.updated_at || task?.completed_at || task?.claimed_at || task?.created_at || '';
        const time = new Date(raw).getTime();
        return Number.isNaN(time) ? 0 : time;
    }

    function theaterTaskAgeMs(task) {
        const time = theaterTaskTime(task);
        return time ? Date.now() - time : Number.POSITIVE_INFINITY;
    }

    function theaterIsLiveTask(task) {
        const state = theaterState(task);
        if (state === 'running' || state === 'pending') return true;
        if ((state === 'failed' || state === 'blocked') && theaterTaskAgeMs(task) <= LIVE_WINDOW_MS) return true;
        return false;
    }

    function theaterLastBlocker(tasks) {
        return [...tasks]
            .filter((task) => ['failed', 'blocked'].includes(theaterState(task)))
            .sort((a, b) => theaterTaskTime(b) - theaterTaskTime(a))[0] || null;
    }

    function theaterTaskText(task) {
        const messages = (task.messages || []).map((m) => `${m.sender} ${m.receiver} ${m.type} ${m.body}`).join(' ');
        const meta = theaterAllMeta(task).map(theaterText).join(' ');
        return `${task.description || ''} ${task.agent_role || ''} ${task.error || ''} ${theaterText(task.result)} ${messages} ${meta}`.toLowerCase();
    }

    function theaterAgent(task) {
        const explicit = String(theaterFirstMeta(task, ['assigned_agent']) || task.agent_role || '').toUpperCase().replace(/[^A-Z_]/g, '');
        if (LABELS[explicit]) return explicit;
        const text = theaterTaskText(task);
        if (text.match(/\b(supervisor|orchestrator|triage|route decision|who should handle|control room)\b/)) return 'SUPERVISOR';
        if (text.match(/\b(pytest|test|selftest|smoke|compileall|validation)\b/)) return 'TESTER';
        if (text.match(/\b(deploy|launchd|restart|rollout|mac mini|macmini|service)\b/)) return 'DEPLOYER';
        if (text.match(/\b(obsidian|vault|memory\.md|todo\.md|status\.md|changelog\.md|source-aware)\b/)) return 'VAULT';
        if (text.match(/\b(github|git push|commit|pull request|pr\b|linear|issue)\b/)) return 'GITHUB';
        if (text.match(/\b(plan|scope|breakdown|handoff|acceptance)\b/)) return 'PLANNER';
        if (text.match(/\b(route|router|telegram intake|intent)\b/)) return 'ROUTER';
        return 'BUILDER';
    }

    function theaterTitle(task) {
        return theaterCompact(task?.description || task?.title || 'Untitled task', 116);
    }

    function theaterReason(task, agent) {
        const structured = theaterFirstMeta(task, ['route_reason', 'reason']);
        if (structured) return theaterCompact(structured, 190);
        const state = theaterState(task);
        if (state === 'failed' || state === 'blocked') {
            const text = [task.error, task.result, ...(task.messages || []).map((m) => m.body)]
                .map(theaterText).join('\n');
            const line = text.split(/\n+/).map((x) => x.trim()).find((x) => /(permission denied|fatal:|error|failed|blocked|traceback|exception|mmap)/i.test(x));
            if (line) return theaterCompact(line, 190);
        }
        return `${LABELS[agent] || agent} is handling this task from Bridge queue.`;
    }

    function theaterHumanBlocker(task) {
        if (!task) return 'none';
        const reason = theaterReason(task, theaterAgent(task));
        if (/authentication_error|invalid authentication credentials/i.test(reason)) {
            return 'Agent auth is broken: Claude/Codex credentials need refresh.';
        }
        return reason;
    }

    function theaterAgentAction(agent, state) {
        if (state === 'blocked' || state === 'failed') {
            if (agent === 'SUPERVISOR') return 'fix';
            if (agent === 'BRIDGE') return 'hold';
            return 'check';
        }
        const actions = {
            USER: 'ask',
            JARVIS: 'parse',
            SUPERVISOR: 'route',
            BRIDGE: 'queue',
            ROUTER: 'route',
            PLANNER: 'plan',
            BUILDER: 'code',
            TESTER: 'test',
            DEPLOYER: 'ship',
            VAULT: 'write',
            GITHUB: 'sync',
        };
        return actions[agent] || 'work';
    }

    function theaterAuthState(tasks, health) {
        const authTask = [...tasks]
            .filter((task) => /authentication_error|invalid authentication credentials|failed to authenticate/i.test(theaterTaskText(task)))
            .sort((a, b) => theaterTaskTime(b) - theaterTaskTime(a))[0];
        if (authTask && theaterTaskAgeMs(authTask) <= LIVE_WINDOW_MS) {
            return {
                state: 'blocked',
                text: 'Claude login required',
                blocker: 'Recent Bridge task failed because Claude CLI credentials are invalid.',
            };
        }
        const direct = health?.agent_auth || health?.runtime_auth || health?.claude_auth || null;
        if (direct && typeof direct === 'object') {
            const provider = direct.provider || 'Claude';
            if (direct.available === false || direct.status === 'missing') {
                return {
                    state: 'blocked',
                    text: `${provider} CLI missing`,
                    blocker: `${provider} CLI is not available on Mac Mini.`,
                };
            }
            if (direct.logged_in === true || direct.status === 'ok') {
                return {state: 'ok', text: `${provider} ready`, blocker: ''};
            }
            if (direct.logged_in === false || direct.status === 'blocked') {
                return {
                    state: 'blocked',
                    text: `${provider} login required`,
                    blocker: `${provider} CLI is logged out on Mac Mini.`,
                };
            }
            if (direct.error || direct.status === 'error') {
                return {
                    state: 'blocked',
                    text: `${provider} auth check failed`,
                    blocker: theaterCompact(direct.error || direct.message || `${provider} auth check failed`, 120),
                };
            }
        }
        if (authTask) {
            return {
                state: 'blocked',
                text: 'Claude login required',
                blocker: 'Claude CLI on Mac Mini is not authenticated.',
            };
        }
        return {state: 'unknown', text: 'not checked', blocker: ''};
    }

    function theaterRoute(task) {
        const agent = theaterAgent(task);
        const text = theaterTaskText(task);
        let route = ROUTES[agent] || ROUTES.BUILDER;
        if (agent === 'BUILDER' && text.match(/\b(test|selftest|smoke|compileall)\b/)) route = ROUTES.TESTER;
        if (text.match(/\b(deploy|launchd|restart|mac mini|runtime)\b/)) route = ROUTES.DEPLOYER;
        if (text.match(/\b(obsidian|vault|memory|status\.md|todo\.md)\b/)) route = [...route, 'VAULT'];
        if (text.match(/\b(github|commit|push|issue|linear)\b/)) route = [...route, 'GITHUB'];
        return [...new Set(route)];
    }

    function theaterSeed(id) {
        return String(id || '').split('').reduce((sum, ch) => sum + ch.charCodeAt(0), 0) % 5000;
    }

    function routePoint(route, progress) {
        const points = route.map((name) => STATIONS[name] || STATIONS.BUILDER);
        if (points.length <= 1) return points[0] || STATIONS.BUILDER;
        const bounded = Math.max(0, Math.min(0.995, progress));
        const scaled = bounded * (points.length - 1);
        const index = Math.floor(scaled);
        const local = scaled - index;
        const a = points[index];
        const b = points[Math.min(index + 1, points.length - 1)];
        return {
            x: a.x + (b.x - a.x) * local,
            y: a.y + (b.y - a.y) * local,
        };
    }

    function progressForRunner(runner, now) {
        const state = runner.dataset.state;
        const seed = Number(runner.dataset.seed || 0);
        if (state === 'done' || state === 'cancelled') return 0.985;
        if (state === 'failed' || state === 'blocked') return 0.72;
        if (state === 'pending') return 0.16 + ((Math.sin((now + seed) / 900) + 1) * 0.025);
        const duration = 10500 + seed;
        return ((now + seed) % duration) / duration;
    }

    function placeTheaterRunners(now) {
        const runners = document.querySelectorAll('.theater-runner');
        runners.forEach((runner) => {
            const route = String(runner.dataset.route || 'USER,JARVIS,BRIDGE,BUILDER').split(',');
            const point = routePoint(route, progressForRunner(runner, now));
            runner.style.left = `${point.x}%`;
            runner.style.top = `${point.y}%`;
            runner.style.transform = 'translate(-50%, -50%)';
        });
        return runners.length;
    }

    // Runners move only while there are runners and motion is allowed;
    // with reduced motion they are placed once and stay still.
    function animateTheater() {
        theaterFrame = 0;
        if (!placeTheaterRunners(Date.now()) || reducedMotion.matches) return;
        theaterFrame = requestAnimationFrame(animateTheater);
    }

    function startTheaterAnimation() {
        if (theaterFrame) return;
        if (reducedMotion.matches) {
            placeTheaterRunners(Date.now());
            return;
        }
        theaterFrame = requestAnimationFrame(animateTheater);
    }
    reducedMotion.addEventListener?.('change', startTheaterAnimation);

    function updateTheaterPeople(tasks, selectedTask) {
        const personState = {};
        Object.keys(LABELS).forEach((agent) => { personState[agent] = []; });
        const focusRoute = selectedTask ? new Set(theaterRoute(selectedTask)) : new Set();
        tasks.slice(0, 16).forEach((task) => {
            const state = theaterState(task);
            theaterRoute(task).forEach((agent) => {
                if (personState[agent]) personState[agent].push(state);
            });
        });
        document.querySelectorAll('[data-theater-agent]').forEach((el) => {
            const agent = el.dataset.theaterAgent;
            const states = personState[agent] || [];
            el.classList.remove('is-active', 'is-running', 'is-pending', 'is-done', 'is-blocked', 'is-failed', 'is-focus-route', 'is-doing');
            delete el.dataset.action;
            const label = el.querySelector('.theater-person-state');
            if (!states.length) {
                if (label) label.textContent = 'idle';
                return;
            }
            let state = 'pending';
            if (states.some((s) => s === 'running')) state = 'running';
            else if (states.some((s) => s === 'failed' || s === 'blocked')) state = 'blocked';
            else if (states.some((s) => s === 'pending')) state = 'pending';
            else if (states.every((s) => s === 'done' || s === 'cancelled')) state = 'done';
            el.classList.add('is-active', `is-${state}`);
            const inFocus = focusRoute.has(agent);
            if (inFocus) {
                el.classList.add('is-focus-route', 'is-doing');
                el.dataset.action = theaterAgentAction(agent, state);
                const agentIndex = Math.max(0, Object.keys(LABELS).indexOf(agent));
                el.style.setProperty('--walk-delay', `${-0.18 * (agentIndex % 7)}s`);
            } else {
                el.style.removeProperty('--walk-delay');
            }
            if (label) {
                const neutralAgents = ['USER', 'JARVIS', 'SUPERVISOR', 'BRIDGE'];
                if (inFocus) label.textContent = state === 'blocked' ? 'fixing' : theaterAgentAction(agent, state);
                else if (neutralAgents.includes(agent)) label.textContent = `${states.length}`;
                else if (state === 'blocked') label.textContent = `check ${states.length}`;
                else if (state === 'running') label.textContent = `move ${states.length}`;
                else label.textContent = `${state} ${states.length}`;
            }
        });
    }

    function renderTheaterRunners(tasks, selectedTask) {
        const activeFirst = selectedTask ? [selectedTask] : [...tasks].sort((a, b) => {
            const rank = {running: 0, pending: 1, failed: 2, blocked: 2, done: 3, cancelled: 4};
            return (rank[theaterState(a)] ?? 5) - (rank[theaterState(b)] ?? 5);
        });
        const visible = activeFirst.slice(0, 1);
        runnersEl.innerHTML = visible.map((task) => {
            const state = theaterState(task);
            const agent = theaterAgent(task);
            const route = theaterRoute(task).join(',');
            const id = String(task.id || '');
            return `
                <button class="theater-runner theater-runner-${escTheater(state)}" data-task-id="${escTheater(id)}"
                    data-route="${escTheater(route)}" data-state="${escTheater(state)}"
                    data-runner-agent="${escTheater(agent)}" data-seed="${theaterSeed(id)}"
                    type="button" title="${escTheater(theaterTitle(task))}">
                    <span class="theater-mini-person" aria-hidden="true"></span>
                    <span class="theater-runner-label">focus task</span>
                </button>`;
        }).join('');
        startTheaterAnimation();
    }

    function renderTheaterCurrent(task) {
        if (!task) {
            if (currentTitleEl) currentTitleEl.textContent = 'Waiting for Bridge';
            currentEl.innerHTML = '<div class="theater-empty">No recent Bridge task.</div>';
            return;
        }
        const state = theaterState(task);
        const agent = theaterAgent(task);
        const route = theaterRoute(task);
        const messageCount = (task.messages || []).length;
        if (currentTitleEl) currentTitleEl.textContent = theaterTitle(task);
        currentEl.innerHTML = `
            <div class="theater-current-grid">
                <div class="theater-current-item"><span>agent</span><strong>${escTheater(LABELS[agent] || agent)}</strong></div>
                <div class="theater-current-item"><span>state</span><strong>${escTheater(state)}</strong></div>
                <div class="theater-current-item"><span>route</span><strong>${escTheater(route.map((r) => LABELS[r] || r).join(' -> '))}</strong></div>
                <div class="theater-current-item"><span>events</span><strong>${messageCount} messages</strong></div>
            </div>
            <div class="theater-current-reason">${escTheater(theaterReason(task, agent))}</div>`;
    }

    function renderTheaterStory(task) {
        if (!task) {
            if (storyCountEl) storyCountEl.textContent = '0 events';
            storyEl.innerHTML = '<div class="theater-empty">No events yet.</div>';
            return;
        }
        const events = [];
        if (task.created_at) {
            events.push({time: task.created_at, state: 'pending', actor: 'Bridge', body: `Task created: ${theaterTitle(task)}`});
        }
        (task.messages || []).slice(-8).forEach((message) => {
            const meta = theaterMeta(message);
            events.push({
                time: message.created_at,
                state: theaterState(task),
                actor: meta.event || message.type || `${message.sender || '?'} -> ${message.receiver || '?'}`,
                body: theaterCompact(meta.route_reason || meta.blocked_reason || message.body || '', 180),
            });
        });
        if (task.result || task.error) {
            events.push({time: task.updated_at || task.created_at, state: theaterState(task), actor: 'Result', body: theaterCompact(task.error || task.result, 180)});
        }
        if (storyCountEl) storyCountEl.textContent = `${events.length} events`;
        storyEl.innerHTML = events.length ? events.map((event) => `
            <div class="theater-event theater-event-${escTheater(event.state)}">
                <div class="theater-event-top">
                    <strong>${escTheater(event.actor)}</strong>
                    <span>${escTheater(theaterTime(event.time))}</span>
                </div>
                <p>${escTheater(event.body || '-')}</p>
            </div>`).join('') : '<div class="theater-empty">No events yet.</div>';
    }

    function chooseTheaterTask(tasks) {
        const liveTasks = tasks.filter(theaterIsLiveTask);
        if (!liveTasks.length) return null;
        const active = liveTasks.find((task) => ['running', 'pending'].includes(theaterState(task)));
        return active || liveTasks[0];
    }

    function renderOperatorStatus(tasks, liveTasks, health) {
        const services = Array.isArray(health?.services) ? health.services : [];
        const runningServices = services.filter((svc) => svc.status === 'running' && svc.port_ok !== false).length;
        const authState = theaterAuthState(tasks, health);
        const blocker = theaterLastBlocker(tasks);
        const blockerText = authState.blocker || theaterHumanBlocker(blocker);
        if (opsServicesEl) {
            opsServicesEl.textContent = services.length ? `${runningServices}/${services.length} running` : 'health unavailable';
        }
        if (opsLiveEl) {
            const stale = Math.max(0, tasks.length - liveTasks.length);
            opsLiveEl.textContent = `${liveTasks.length} live · ${stale} historical`;
        }
        if (opsBlockerEl) {
            opsBlockerEl.textContent = blockerText;
        }
        if (opsAuthEl) {
            opsAuthEl.textContent = authState.text;
        }
        if (opsNextEl) {
            if (!services.length) opsNextEl.textContent = 'Fix dashboard health API visibility first.';
            else if (authState.state === 'blocked' || /auth|credentials/i.test(blockerText)) {
                opsNextEl.textContent = 'Run claude auth login on Mac Mini, then send a real Builder smoke.';
            } else if (!liveTasks.length) {
                opsNextEl.textContent = 'Send a small Builder task from Telegram and watch it appear here.';
            } else {
                opsNextEl.textContent = 'Open the focused task and verify result/evidence.';
            }
        }
    }

    function renderTheater(tasks) {
        theaterTasks = tasks;
        const liveTasks = tasks.filter(theaterIsLiveTask);
        const selectedCandidate = liveTasks.find((task) => String(task.id) === String(theaterSelectedId));
        const selected = selectedCandidate || chooseTheaterTask(tasks);
        theaterSelectedId = selected ? String(selected.id || '') : null;
        const blocked = liveTasks.filter((task) => ['blocked', 'failed'].includes(theaterState(task))).length;
        if (statusEl) statusEl.textContent = `${liveTasks.length} live · ${tasks.length} total · ${blocked} blocked`;
        updateTheaterPeople(liveTasks, selected);
        renderTheaterRunners(liveTasks, selected);
        renderTheaterCurrent(selected);
        renderTheaterStory(selected);
    }

    async function refreshTheater() {
        if (statusEl) statusEl.textContent = 'loading';
        try {
            const [res, healthRes, managerRes] = await Promise.all([
                fetch('/api/bridge/tasks?limit=24&include_messages=1', {cache: 'no-store'}),
                fetch('/api/health', {cache: 'no-store'}).catch(() => null),
                fetch('/api/manager/events?limit=24', {cache: 'no-store'}).catch(() => null),
            ]);
            if (!res.ok) throw new Error(`HTTP ${res.status}`);
            const data = await res.json();
            const tasks = data.tasks || [];
            let health = null;
            if (healthRes && healthRes.ok) {
                try { health = await healthRes.json(); } catch (_) { health = null; }
            }
            let managerProjection = null;
            if (managerRes && managerRes.ok) {
                try { managerProjection = await managerRes.json(); } catch (_) { managerProjection = null; }
            }
            renderManagerEvent(managerProjection);
            renderTheater(tasks);
            renderOperatorStatus(tasks, tasks.filter(theaterIsLiveTask), health);
        } catch (err) {
            if (statusEl) statusEl.textContent = 'offline';
            currentEl.innerHTML = `<div class="theater-empty">Bridge unavailable: ${escTheater(err.message)}</div>`;
            storyEl.innerHTML = '<div class="theater-empty">No live events.</div>';
            renderOperatorStatus([], [], null);
            renderManagerEvent(null);
        }
    }

    stage.addEventListener('click', (event) => {
        const runner = event.target.closest?.('.theater-runner');
        if (!runner) return;
        theaterSelectedId = runner.dataset.taskId;
        const selected = theaterTasks.find((task) => String(task.id) === String(theaterSelectedId));
        renderTheaterCurrent(selected);
        renderTheaterStory(selected);
    });
    if (managerSprite && managerDetails) {
        managerSprite.addEventListener('click', () => {
            const shouldOpen = managerDetails.hidden;
            managerDetails.hidden = !shouldOpen;
            managerSprite.setAttribute('aria-expanded', String(shouldOpen));
        });
    }
    if (refreshBtn) refreshBtn.addEventListener('click', refreshTheater);
    refreshTheater();
    setInterval(refreshTheater, 5000);
})();
