/* App shell (v1.15.0): theme switch, hash routing, settings groups, the mobile tab bar,
   and the Overview's "needs attention" strip and activity line.

   Loaded after dashboard.js, which owns the page-switching click handler on the sidebar
   links. This file listens to the same clicks afterwards rather than replacing that
   handler, so every loader dashboard.js already runs on navigation keeps running. */
(function () {
    'use strict';

    // ---------------------------------------------------------------- theme
    const THEME_KEY = 'vidshelf-theme';

    function storedTheme() {
        try {
            const t = localStorage.getItem(THEME_KEY);
            return (t === 'light' || t === 'dark') ? t : 'system';
        } catch (e) { return 'system'; }
    }

    function applyTheme(choice) {
        const root = document.documentElement;
        if (choice === 'light' || choice === 'dark') root.setAttribute('data-theme', choice);
        else root.removeAttribute('data-theme');
        try {
            if (choice === 'system') localStorage.removeItem(THEME_KEY);
            else localStorage.setItem(THEME_KEY, choice);
        } catch (e) { /* private mode: the choice just lasts for this page view */ }
        document.querySelectorAll('#theme-switch [data-theme-choice]').forEach(btn => {
            const on = btn.dataset.themeChoice === choice;
            btn.classList.toggle('active', on);
            btn.setAttribute('aria-pressed', on ? 'true' : 'false');
        });
    }

    document.querySelectorAll('#theme-switch [data-theme-choice]').forEach(btn => {
        btn.addEventListener('click', () => applyTheme(btn.dataset.themeChoice));
    });
    applyTheme(storedTheme());

    // -------------------------------------------------------------- routing
    // Routes are "#<page>" and, for settings, "#settings/<group>". The sidebar's page ids
    // differ from the URL for one page: the Overview is page "dashboard" internally.
    const ROUTE_TO_PAGE = { overview: 'dashboard' };
    const PAGE_TO_ROUTE = { dashboard: 'overview' };
    const GROUPS = ['library', 'plex', 'automation', 'maintenance', 'account', 'system'];
    const GROUP_KEY = 'vidshelf-settings-group';
    let currentPage = 'dashboard';
    let currentGroup = null;

    function pageExists(page) {
        return !!document.getElementById('page-' + page);
    }

    function writeHash() {
        const route = PAGE_TO_ROUTE[currentPage] || currentPage;
        const hash = '#' + route + (currentPage === 'settings' && currentGroup ? '/' + currentGroup : '');
        if (location.hash !== hash) history.replaceState(null, '', hash);
    }

    function showSettingsGroup(group) {
        if (!GROUPS.includes(group)) group = 'library';
        currentGroup = group;
        try { sessionStorage.setItem(GROUP_KEY, group); } catch (e) { /* optional */ }
        document.querySelectorAll('#page-settings [data-settings-group]').forEach(sec => {
            sec.classList.toggle('group-hidden', sec.dataset.settingsGroup !== group);
        });
        document.querySelectorAll('#settings-nav button').forEach(btn => {
            const on = btn.dataset.group === group;
            btn.classList.toggle('active', on);
            if (on) btn.setAttribute('aria-current', 'true'); else btn.removeAttribute('aria-current');
        });
        if (currentPage === 'settings') writeHash();
    }
    window.showSettingsGroup = showSettingsGroup;

    document.querySelectorAll('#settings-nav button').forEach(btn => {
        btn.addEventListener('click', () => showSettingsGroup(btn.dataset.group));
    });

    function syncTabbar() {
        document.querySelectorAll('#tabbar a').forEach(a => {
            a.classList.toggle('active', a.dataset.page === currentPage);
        });
    }

    // The sidebar handler in dashboard.js has already switched the page by the time this
    // runs (it was registered first), so all that is left is recording where we are.
    document.querySelectorAll('.sidebar-nav a').forEach(link => {
        let before = null;
        link.addEventListener('click', () => { before = currentPage; }, true);
        link.addEventListener('click', () => {
            const page = link.dataset.page;
            if (!pageExists(page)) {
                // "Create Collection" opens a modal and has no page of its own. dashboard.js
                // blanked the content area for it; put the page the person was on back.
                if (before && before !== page) navigate(before);
                return;
            }
            currentPage = page;
            if (page === 'settings') {
                let g = currentGroup;
                if (!g) { try { g = sessionStorage.getItem(GROUP_KEY); } catch (e) { g = null; } }
                showSettingsGroup(g || 'library');
            }
            writeHash();
            syncTabbar();
            window.scrollTo(0, 0);
        });
    });

    document.querySelectorAll('#tabbar a').forEach(a => {
        a.addEventListener('click', e => { e.preventDefault(); navigate(a.dataset.page); });
    });

    function navigate(page) {
        if (typeof navigateTo === 'function') navigateTo(page);
    }

    function routeFromHash() {
        const raw = decodeURIComponent((location.hash || '').replace(/^#/, ''));
        if (!raw) return false;
        const [route, sub] = raw.split('/');
        const page = ROUTE_TO_PAGE[route] || route;
        if (!pageExists(page)) return false;
        if (page === 'settings' && sub) currentGroup = GROUPS.includes(sub) ? sub : null;
        if (page !== currentPage || page === 'settings') navigate(page);
        return true;
    }

    window.addEventListener('hashchange', routeFromHash);
    // Initial group state so the settings page is never shown unfiltered.
    showSettingsGroup((function () {
        try { return sessionStorage.getItem(GROUP_KEY) || 'library'; } catch (e) { return 'library'; }
    })());
    if (!routeFromHash()) syncTabbar();

    // ------------------------------------------- attention strip + activity
    // Anything the person can act on becomes a chip that links to the place that fixes it.
    // Plex is deliberately absent: it is optional, so "not connected" is not a fault.
    const attention = {};

    function setAttention(key, item) {
        if (item) attention[key] = item; else delete attention[key];
        renderAttention();
    }
    window.setAttention = setAttention;

    function renderAttention() {
        const el = document.getElementById('attention-strip');
        if (!el) return;
        const items = Object.values(attention);
        if (!items.length) { el.hidden = true; el.innerHTML = ''; return; }
        const label = '<span class="attention-label"><svg class="i"><use href="#i-alert"/></svg> Needs attention</span>';
        const chips = items.map(it => {
            const external = it.external ? ' target="_blank" rel="noopener noreferrer"' : '';
            return `<a class="chip chip-${it.level || 'warn'}" href="${escapeHtml(it.href)}"${external}>`
                + `${escapeHtml(it.text)} <svg class="i"><use href="#i-arrow-right"/></svg></a>`;
        }).join('');
        const html = label + '<div class="attention-chips">' + chips + '</div>';
        if (el.innerHTML !== html) el.innerHTML = html;
        el.hidden = false;
    }

    function ago(epochSeconds) {
        if (!epochSeconds) return null;
        const s = Math.max(0, Math.round(Date.now() / 1000 - epochSeconds));
        if (s < 90) return 'just now';
        if (s < 5400) return Math.round(s / 60) + ' min ago';
        if (s < 129600) return Math.round(s / 3600) + ' h ago';
        return Math.round(s / 86400) + ' days ago';
    }

    function renderActivity(status) {
        const el = document.getElementById('activity-line');
        if (!el) return;
        const d = status.downloads || {};
        const busy = (d.active || 0) + (d.queued || 0);
        const parts = [];
        if (d.active) parts.push(`${d.active} downloading`);
        if (d.queued) parts.push(`${d.queued} queued`);
        const m = status.monitor || {};
        let monitorText = 'Channel monitoring is off';
        if (m.enabled) {
            monitorText = m.running ? 'Checking channels now'
                : (m.last_run ? 'Last channel check ' + ago(m.last_run) : 'Channel monitoring is on');
        }
        const dot = busy ? 'busy' : 'idle';
        const html = `<span class="activity-dot ${dot}" aria-hidden="true"></span>`
            + `<span class="activity-main">${busy ? parts.join(', ') : 'Nothing downloading'}</span>`
            + `<span class="activity-sep" aria-hidden="true">·</span><span class="activity-sub">${monitorText}</span>`
            + `<a class="activity-link" href="#downloads">Downloads <svg class="i"><use href="#i-arrow-right"/></svg></a>`;
        if (el.innerHTML !== html) el.innerHTML = html;
        el.hidden = false;
    }

    async function loadOverviewStatus() {
        try {
            const resp = await fetch('/api/overview/status');
            if (!resp.ok) return;
            const status = await resp.json();
            renderActivity(status);
            const failed = (status.downloads || {}).failed || 0;
            setAttention('failed', failed ? {
                text: `${failed} download${failed === 1 ? '' : 's'} failed in the last day`,
                href: '#downloads', level: 'bad',
            } : null);
            const m = status.monitor || {};
            setAttention('monitor', (m.enabled && m.last_error) ? {
                text: 'Channel check hit an error', href: '#settings/automation', level: 'bad',
            } : null);
            const u = status.update || {};
            setAttention('update', (u.available && u.latest) ? {
                text: 'Update v' + String(u.latest).replace(/^v/, '') + ' available',
                href: u.url || '#settings/system', level: 'info', external: !!u.url,
            } : null);
        } catch (e) { /* the strip is a convenience; stay quiet if the call fails */ }
    }
    window.loadOverviewStatus = loadOverviewStatus;

    // Refresh whenever the Overview is shown and then once a minute while it stays open.
    let timer = null;
    function startOverviewPolling() {
        if (timer) clearInterval(timer);
        loadOverviewStatus();
        timer = setInterval(() => { if (!document.hidden && currentPage === 'dashboard') loadOverviewStatus(); }, 60000);
    }
    document.querySelectorAll('.sidebar-nav a, #tabbar a').forEach(a => {
        a.addEventListener('click', () => { if (a.dataset.page === 'dashboard') loadOverviewStatus(); });
    });
    startOverviewPolling();
})();
