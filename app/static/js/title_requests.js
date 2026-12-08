/**
 * Requests on the title page: what is wanted, and a one-click request for what is not.
 *
 * Decorates the rows title.html renders (each carries `data-app-id`, and update rows a
 * `data-app-version`) and adds a block for what the page has no row for - the DLC of a
 * game the library does not hold yet, or the game itself. Missing DLC is offered,
 * never wanted on its own (D1). The endpoint URLs come from the script tag's data
 * attributes, which the template builds with url_for.
 *
 *   TitleRequests.decorate(document.querySelector('.title-content'));
 */
const TitleRequests = (() => {
    const script = document.currentScript;
    const OVERVIEW_URL = script.dataset.overviewUrl;
    const CREATE_URL = script.dataset.createUrl;

    const esc = s => String(s === null || s === undefined ? '' : s)
        .replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;',
                                    "'": '&#39;'}[c]));
    /** acquisition/ids.py's app_kind: the low 13 bits name the kind, null if none. */
    const kindOf = id => {
        const low = parseInt(String(id || '').slice(-4), 16) & 0x1FFF;
        if (Number.isNaN(low)) return null;
        if (low === 0) return 'base';
        if (low === 0x800) return 'update';
        return (low & 0x1000) && (low & 0xFFF) ? 'dlc' : null;
    };

    let overview = null;

    /** Keeps a badge and its button on one line in the narrow status column. */
    const inline = html => `<span class="d-inline-flex align-items-center gap-1 text-nowrap">${html}</span>`;

    function why(sources) {
        return (sources || []).map(s => s.type === 'request'
            ? `Requested by ${s.user || 'someone'}`
            : `Installed on ${s.user ? s.user + "'s" : 'a'} console`).join('; ');
    }

    function wantedBadge(item) {
        return `<span class="badge text-bg-warning" title="${esc(why(item.sources))}">Wanted</span>`;
    }

    function requestButton(appId, label = 'Request') {
        if (!overview || !overview.can_request) return '';
        return `<button type="button" class="btn btn-sm btn-outline-primary py-0"
            data-title-request="${esc(appId)}">${esc(label)}</button>`;
    }

    function deniedFor(appId) {
        return (overview.requests || []).some(r => r.app_id === appId && r.state === 'denied');
    }

    /** The status cell for an app the library lacks. */
    function missingStatus(appId, version) {
        const wanted = overview.wanted[appId];
        if (wanted && (version === null || wanted.min_version === null
                       || version >= wanted.min_version)) {
            return wantedBadge(wanted);
        }
        if (deniedFor(appId)) return '<span class="badge text-bg-danger">Denied</span>';
        if (kindOf(appId) === 'dlc') {
            return `<span class="badge border text-info">Available</span>${requestButton(appId)}`;
        }
        return null;
    }

    function decorateRows(container) {
        const updateRows = [...container.querySelectorAll('.title-row[data-app-version]')];
        const newestUpdate = Math.max(-1, ...updateRows.map(r => Number(r.dataset.appVersion)));
        container.querySelectorAll('.title-row[data-app-id]').forEach(row => {
            if (row.dataset.owned === 'true') return;
            const appId = row.dataset.appId;
            const version = row.dataset.appVersion ? Number(row.dataset.appVersion) : null;
            const status = row.querySelector('.title-col--status');
            if (!status) return;
            let html = missingStatus(appId, version);
            if (html === null && (kindOf(appId) === 'base'
                    || (kindOf(appId) === 'update' && version === newestUpdate))) {
                html = status.innerHTML + requestButton(appId);
            }
            if (html !== null) status.innerHTML = inline(html);
        });
    }

    /** What the page has no row for: the game itself, and DLC titledb knows of. */
    function extraBlock(container) {
        const present = new Set([...container.querySelectorAll('.title-row[data-app-id]')]
            .map(row => row.dataset.appId));
        const rows = [];
        if (!present.has(overview.base_id) && overview.owned_base === false) {
            const status = missingStatus(overview.base_id, null);
            rows.push(['Base Game', status === null ? requestButton(overview.base_id) : status]);
        }
        (overview.dlc || []).filter(d => !d.owned && !present.has(d.app_id)).forEach(d => {
            rows.push([d.name || d.app_id, missingStatus(d.app_id, null)]);
        });
        if (!rows.length) return '';
        return `<section class="title-content title-requests mt-3">
            <div class="title-row title-row--head"><span class="title-col--name">Not in the library</span></div>
            ${rows.map(([name, status]) => `<div class="title-row">
                <span class="title-col--name">${esc(name)}</span>
                <span class="title-col--status">${inline(status || '')}</span></div>`).join('')}
        </section>`;
    }

    async function decorate(container) {
        if (!container || !OVERVIEW_URL) return;
        try {
            const response = await fetch(OVERVIEW_URL, {credentials: 'same-origin',
                                                        headers: {'Accept': 'application/json'}});
            if (!response.ok) return;  // no shop access, or nothing to say: leave the page be
            overview = await response.json();
        } catch (e) {
            console.error(e);
            return;
        }
        overview.wanted = overview.wanted || {};
        decorateRows(container);
        const old = container.parentElement.querySelector('.title-requests');
        if (old) old.remove();
        container.insertAdjacentHTML('afterend', extraBlock(container));
    }

    document.addEventListener('click', async event => {
        const button = event.target.closest('[data-title-request]');
        if (!button) return;
        button.disabled = true;
        try {
            const response = await fetch(CREATE_URL, {method: 'POST', credentials: 'same-origin',
                headers: {'Accept': 'application/json', 'Content-Type': 'application/json'},
                body: JSON.stringify({app_id: button.dataset.titleRequest})});
            const body = await response.json();
            if (!response.ok) throw new Error(body.error || `HTTP ${response.status}`);
            decorate(document.querySelector('.title-content'));
        } catch (e) {
            button.disabled = false;
            alert(e.message);
        }
    });

    return {decorate};
})();
