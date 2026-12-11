// The captured DOM provides the presentation. All interactions and inventory are local.
const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
const pages = new Map();
const rows = new Map();
const largeCards = new Map();
const titles = {
    'Daily Login Upgrade': 'sbc-quotidien',
    '2x 80+ Upgrade': 'sbc-cinq-joueurs',
    '10x 82+ Upgrade': 'sbc-onze-joueurs',
    'LALIGA & Liga F': 'sbc-groupe',
};
const state = {
    page: 'home',
    challenge: '',
    panel: '',
    selectedSlot: null,
    work: false,
    selectedPlayer: '',
    pageNumber: 0,
    filters: {},
    squads: {},
    scoreIds: new Set(),
    spent: new Set(),
    message: '',
};
const pageSize = 20;
let items = [],
    byId,
    aliases;

async function resource(path, json = false) {
    const response = await fetch(path);
    if (!response.ok) throw new Error('Ressource locale indisponible : ' + path);
    return json ? response.json() : response.text();
}

function putText(root, selector, value) {
    const node = $(selector, root);
    if (node) node.textContent = value;
}

function setEnabled(button, enabled) {
    button.disabled = !enabled;
    button.classList.toggle('disabled', !enabled);
}

function fixAssetPaths(root) {
    for (const node of $$('[src], [data-sim-canvas]', root)) {
        for (const attr of ['src', 'data-sim-canvas']) {
            const value = node.getAttribute(attr);
            if (!value?.startsWith('../assets/')) continue;
            const path = value.slice(3);
            node.setAttribute(attr, aliases[path] ?? '/kit/' + path);
        }
    }
    for (const el of $$('[style*="../assets/"]', root))
        el.setAttribute('style', el.getAttribute('style').replaceAll('../assets/', '/kit/assets/'));
}

async function initialize() {
    const [manifest, catalogue, logoMap] = await Promise.all([
        resource('/kit/manifest.json', true),
        resource('/catalogue.json', true),
        resource('/logo-aliases.json', true),
    ]);
    aliases = logoMap;
    items = catalogue.items;
    byId = new Map(items.map((i) => [i.id, i]));
    await Promise.all(
        manifest.pages.map(async (entry) => {
            const text = await resource('/kit/' + entry.html);
            // An inert template preserves captured canvases and never runs captured scripts.
            const template = document.createElement('template');
            const main = text.match(/<main\b[^>]*>[\s\S]*?<\/main>/i);
            if (!main) throw new Error('Écran local illisible : ' + entry.html);
            const header = text.match(/<div class="fc-header-view">[\s\S]*?<\/div>/);
            template.innerHTML = (header?.[0] ?? '') + main[0];
            fixAssetPaths(template.content);
            pages.set(entry.html.split('/').pop().replace('.html', ''), template);
        }),
    );
    const clubPages = ['club-joueurs', 'club-joueurs-page-2'].map((k) => pages.get(k).content);
    const sourceRows = clubPages.flatMap((p) => $$('ul.paginated > li.listFUTItem', p));
    const sourceCards = clubPages.flatMap((p) => $$('.ui-layout-right .large.player.item', p));
    for (const item of items) {
        const index = Number(item.template_id.slice(5)) - 1;
        if (!sourceRows[index]) throw new Error('Modèle visuel manquant : ' + item.template_id);
        const row = sourceRows[index].cloneNode(true);
        row.dataset.playerId = item.id;
        row.classList.remove('selected');
        row.classList.toggle('is-active', item.active);
        putText(row, '.entityContainer > .name', item.name);
        customizeCard($('.player.item', row), item);
        for (const li of $$('.player-stats-data-component li', row)) {
            putText(li, '.value', item.stats[$('.label', li).textContent.trim()]);
        }
        if (item.active) {
            const tag = document.createElement('span');
            tag.className = 'ut-list-active-tag-view';
            tag.textContent = 'Active';
            $('.entityContainer', row).append(tag);
        }
        rows.set(item.id, row);
        const big = sourceCards[index]?.cloneNode(true);
        if (big) {
            customizeCard(big, item);
            putText(big, '.main-view.name', item.name);
            largeCards.set(item.id, big);
        }
    }
    render();
}

function customizeCard(card, item) {
    card.classList.toggle('loan', item.loan);
    card.classList.toggle('specials', item.rarity !== 'Base');
    card.classList.toggle('common', item.rarity === 'Base');
    putText(card, '.rating', item.rating);
    putText(card, '.position', item.position);
    // The three invented cards use a neutral tier background, with live text for OCR.
    if (item.id !== item.template_id) {
        const canvas = $('canvas', card);
        canvas.removeAttribute('data-sim-canvas');
        canvas.classList.add('sim-fictional', 'sim-' + item.quality.toLowerCase());
        if (item.rarity === 'Team of the Week') canvas.classList.add('sim-totw');
        putText(card, '.main-view.name', item.name);
    }
}

function repaintCanvases() {
    for (const node of $$('canvas[data-sim-canvas]')) {
        const image = new Image();
        image.onload = () => node.getContext('2d')?.drawImage(image, 0, 0, node.width, node.height);
        image.src = node.dataset.simCanvas;
    }
}

function goto(page) {
    Object.assign(state, {
        page,
        panel: '',
        selectedSlot: null,
        work: false,
        pageNumber: 0,
        filters: {},
        selectedPlayer: '',
        message: '',
    });
    if (Object.values(titles).includes(page) && page !== 'sbc-groupe') {
        state.challenge = page;
        state.squads[page] ??= {};
    }
    render();
}

function eligible(item) {
    return !item.loan && !item.active && !state.spent.has(item.id);
}
function currentSquad() {
    return state.squads[state.challenge] ?? {};
}
function usedInSquad(item) {
    return Object.entries(currentSquad()).some(
        ([slot, id]) =>
            id === item.id ||
            (Number(slot) < 11 && state.selectedSlot < 11 && byId.get(id).base_id === item.base_id),
    );
}
const fields = {
    Position: 'position',
    Quality: 'quality',
    Rarity: 'rarity',
    'Country/Region': 'nation_id',
    League: 'league_id',
    Club: 'club_id',
};
function filtered(isSbc) {
    return items.filter(
        (item) =>
            !state.spent.has(item.id) &&
            (!isSbc || !usedInSquad(item)) &&
            Object.entries(state.filters).every(
                ([k, v]) =>
                    !v ||
                    (k === 'Name'
                        ? item.name.toLocaleLowerCase().includes(v.toLocaleLowerCase())
                        : String(item[fields[k]]) === v),
            ),
    );
}
function paginate(list) {
    state.pageNumber = Math.max(
        0,
        Math.min(state.pageNumber, Math.ceil(list.length / pageSize) - 1),
    );
    return list.slice(state.pageNumber * pageSize, (state.pageNumber + 1) * pageSize);
}
function renderPagination(root, length) {
    const controls = $('.ut-pagination-control-view', root);
    if (controls) controls.style.display = length > pageSize ? '' : 'none';
    for (const [selector, available] of [
        ['.prev', state.pageNumber > 0],
        ['.next', (state.pageNumber + 1) * pageSize < length],
    ]) {
        const button = $('button.pagination' + selector, root);
        if (button) {
            button.style.display = available ? '' : 'none';
            setEnabled(button, available);
        }
    }
}
function displayRows(isSbc) {
    const root = $('.ut-club-search-results-view' + (isSbc ? '.sbc' : ''));
    const ul = $('.paginated-item-list > ul', root);
    const list = filtered(isSbc);
    const displayed = paginate(list);
    if (!displayed.some((i) => i.id === state.selectedPlayer))
        state.selectedPlayer = displayed[0]?.id ?? '';
    ul.replaceChildren(
        ...displayed.map((item) => {
            const row = rows.get(item.id).cloneNode(true);
            row.classList.toggle('selected', item.id === state.selectedPlayer);
            if (isSbc) {
                row.classList.add('has-action');
                const button = $('.btnAction', row);
                button.classList.add('add');
                button.style.display = '';
                button.setAttribute('aria-label', 'Add ' + item.name);
                setEnabled(button, eligible(item));
            }
            return row;
        }),
    );
    if (!displayed.length) {
        const notice = document.createElement('li');
        notice.className = 'sim-no-result';
        notice.textContent = 'No players found.';
        ul.append(notice);
    }
    renderPagination(root, list.length);
    if (!isSbc) renderClubDetail();
}
function renderClubDetail() {
    const item = byId.get(state.selectedPlayer);
    const detail = $('.ui-layout-right');
    if (!item) {
        detail.hidden = true;
        return;
    }
    if (state.page === 'joueur-fiche') {
        const bio = $('.ut-player-bio-view', detail);
        const row = $('.listFUTItem', bio);
        if (row) row.replaceWith(rows.get(item.id).cloneNode(true));
        const known = {
            Rarity: item.rarity,
            'Full Name': item.name,
            'Known As': item.name,
            'Preferred Position': item.position,
            'Country/Region': item.nation_id,
            Club: item.club_id,
            League: item.league_id,
        };
        for (const entry of $$('.ut-item-bio-row-view', bio)) {
            const key = $('h1', entry)?.textContent.trim();
            putText(entry, 'h2', known[key] ?? '—');
        }
        return;
    }
    const slider = $('.slider', detail);
    if (slider) {
        const slide = $('.tns-item', slider);
        const original = $('.player.item', slide);
        if (original && largeCards.has(item.id))
            original.replaceWith(largeCards.get(item.id).cloneNode(true));
        slider.replaceChildren(slide);
        slider.style.transform = 'none';
    }
}
function renderFilters() {
    const root = $('.ut-club-search-filters-view');
    for (const control of $$('.ut-search-filter-control', root)) {
        const label = $('.label', control);
        if (!label) continue;
        const key = label.textContent === 'GK' ? 'Position' : label.textContent;
        if (!(key in fields)) continue;
        control.dataset.filter = key;
        control.classList.toggle('has-selection', !!state.filters[key]);
        control.classList.remove('disabled');
        label.textContent = state.filters[key] || key;
        const clear = $('button.ut-search-filter-control--row-button', control);
        if (clear) {
            clear.style.display = state.filters[key] ? '' : 'none';
            clear.disabled = false;
        }
    }
    const input = $('input[placeholder*="Player Name"]', root);
    if (input) input.value = state.filters.Name || '';
}
function showFilterPicker(control) {
    const key = control.dataset.filter;
    const old = $('.sim-picker', control);
    if (old) return;
    $$('.sim-picker').forEach((el) => el.remove());
    const select = document.createElement('select');
    select.className = 'sim-picker';
    select.setAttribute('aria-label', key);
    const options = [...new Set(items.map((item) => String(item[fields[key]])))].sort();
    select.append(new Option('Any', ''), ...options.map((value) => new Option(value, value)));
    select.value = state.filters[key] || '';
    select.onchange = () => {
        state.filters[key] = select.value;
        render();
    };
    control.append(select);
    select.focus();
}

function teamRating(cards) {
    const total = cards.reduce((sum, c) => sum + c.rating, 0);
    const correctedTimes11 =
        total * 11 + cards.reduce((sum, c) => sum + Math.max(11 * c.rating - total, 0), 0);
    return Math.floor(Math.floor(correctedTimes11 / 11 + 0.5) / 11);
}
function checkRule(line, cards) {
    const match = line.match(/^(.+?):\s*(?:(Min|Max|Exact)\.?\s*)?(.+?)(?:\s+Players)?$/i);
    if (!match) return false;
    const [, key, operator, target] = match;
    const compare = (a, b) =>
        operator?.toLowerCase() === 'min'
            ? a >= b
            : operator?.toLowerCase() === 'max'
              ? a <= b
              : a === b;
    const levels = ['BRONZE', 'SILVER', 'GOLD'];
    if (key === 'Player Quality')
        return (
            cards.length > 0 &&
            cards.every((c) =>
                compare(levels.indexOf(c.quality), levels.indexOf(target.toUpperCase())),
            )
        );
    if (key === 'Number of Players in the Squad') return compare(cards.length, Number(target));
    if (key === 'Team of the Week')
        return compare(cards.filter((c) => c.rarity === key).length, Number(target));
    if (key === 'Team Rating') return compare(teamRating(cards), Number(target));
    return false;
}
function pitchCards() {
    return Object.entries(currentSquad())
        .filter(([k]) => Number(k) < 11)
        .map(([, id]) => byId.get(id));
}
function updateBoard() {
    const cards = pitchCards();
    const slots = $$('.ut-squad-slot-view');
    let valid =
        cards.length > 0 &&
        slots.filter((s) => Number(s.getAttribute('index')) < 11 && !s.classList.contains('locked'))
            .length === cards.length;
    for (const li of $$('.sbc-requirements-checklist > li')) {
        const ok = checkRule(li.textContent.trim(), cards);
        li.classList.toggle('sim-passed', ok);
        li.classList.toggle('complete', ok);
        valid &&= ok;
    }
    const requirements = $('.sbc-requirements-checklist');
    const total = requirements.children.length;
    const met = requirements.querySelectorAll(':scope > .sim-passed').length;
    putText(document, '.progress-bar-container .ut-squad-summary-value', met + '/' + total);
    const progress = $('.progress-bar-container .ut-progress-bar--fill');
    if (progress) progress.style.width = (total ? (100 * met) / total : 0) + '%';
    // Scenario cards have one preferred position and use standard chemistry thresholds.
    const inPosition = slots
        .filter((slot) => {
            const index = Number(slot.getAttribute('index'));
            const card = byId.get(currentSquad()[index]);
            return (
                index < 11 &&
                card &&
                card.position === $('.ut-squad-slot-pedestal-view .label', slot).textContent
            );
        })
        .map((slot) => byId.get(currentSquad()[Number(slot.getAttribute('index'))]));
    const thresholds = { club_id: [2, 4, 7], nation_id: [2, 5, 8], league_id: [3, 5, 8] };
    let chemistry = 0;
    for (const card of inPosition) {
        let points = 0;
        for (const [key, minimums] of Object.entries(thresholds)) {
            const n = inPosition.filter((c) => c[key] === card[key]).length;
            points += minimums.filter((min) => n >= min).length;
        }
        chemistry += Math.min(3, points);
    }
    putText(document, '.ut-squad-summary-value-button .ut-squad-summary-value', chemistry + '/33');
    for (const slot of slots) {
        const index = Number(slot.getAttribute('index'));
        slot.classList.toggle('ui-slot-selected', index === state.selectedSlot);
        const item = byId.get(currentSquad()[index]);
        if (!item) continue;
        const card = $('.player.item', rows.get(item.id)).cloneNode(true);
        card.dataset.simulatorInstanceId = item.id;
        const canvas = $('canvas', card);
        canvas.style.width = '100%';
        canvas.style.height = '100%';
        card.classList.add('droppable');
        $('.player.item', slot).replaceWith(card);
    }
    const rating = teamRating(cards);
    putText(document, '.ut-squad-star-rating-view .ut-squad-summary-value', rating);
    const stars = $('.ut-star-rating--fill');
    if (stars) stars.style.width = rating + '%';
    for (const button of $$('button')) {
        const text = button.textContent.trim();
        if (['Exchange Players', 'Submit'].includes(text)) setEnabled(button, valid);
        if (text === 'Clear Squad') setEnabled(button, Object.keys(currentSquad()).length > 0);
    }
    if (state.work) {
        const dock = $('.ut-squad-slot-dock-view');
        dock.style.bottom = '287px';
        const work = $('button.workTab');
        work.style.bottom = '287px';
        work.classList.add('ui-direction-down');
    }
}
function showBoard() {
    const panels = { details: 'sbc-case-vide', filters: 'sbc-recherche', results: 'sbc-resultats' };
    if (state.panel) {
        const detail = $('.ui-layout-right', pages.get(panels[state.panel]).content).cloneNode(
            true,
        );
        $('.ui-layout-right').replaceWith(detail);
        const item = byId.get(currentSquad()[state.selectedSlot]);
        if (state.panel === 'details' && item) {
            const button = $$('button', detail).find((b) => b.textContent.trim() === 'Add Player');
            button.textContent = 'Remove Player';
            const big = $('.player.item', detail);
            if (big)
                big.replaceWith(
                    (largeCards.get(item.id) || $('.player.item', rows.get(item.id))).cloneNode(
                        true,
                    ),
                );
        }
        if (state.panel === 'filters') renderFilters();
        if (state.panel === 'results') displayRows(true);
    }
    updateBoard();
}
function scoreRules() {
    const reference = pages.get('sbc-score').content;
    const text = $('.sbc-requirements-checklist', reference).textContent.trim();
    const progress = $('.ut-one-click-sbc-header-view--score-value', reference).textContent;
    const min = text.match(/^OVR Min:\s*(\d+)$/);
    const score = progress.match(/^0\/([\d,]+)$/);
    if (!min || !score) throw new Error('Conditions du défi par score illisibles.');
    return { rating: Number(min[1]), total: Number(score[1].replaceAll(',', '')) };
}
function eligibleForScore(item) {
    return eligible(item) && item.rating >= scoreRules().rating;
}
function scoreTotal() {
    return [...state.scoreIds].reduce((sum, id) => sum + byId.get(id).item_score, 0);
}
function scoreReady() {
    return (
        scoreTotal() >= scoreRules().total &&
        [...state.scoreIds].every((id) => eligibleForScore(byId.get(id)))
    );
}
function renderScore() {
    const grid = $('.ut-one-click-sbc-item-grid-view--grid');
    const tile = $('.ut-one-click-sbc-work-area-item-view', grid);
    const list = items.filter((i) => !state.spent.has(i.id));
    grid.replaceChildren(
        ...paginate(list).map((item) => {
            const el = tile.cloneNode(true);
            el.dataset.scoreId = item.id;
            $('.player.item', el).replaceWith($('.player.item', rows.get(item.id)).cloneNode(true));
            putText(el, '.ut-one-click-sbc-work-area-item-view--score-value', item.item_score);
            el.setAttribute('aria-label', item.name);
            el.classList.toggle('sim-score-selected', state.scoreIds.has(item.id));
            el.classList.toggle('sim-disabled', !eligibleForScore(item));
            return el;
        }),
    );
    renderPagination(document, list.length);
    putText(
        document,
        '.ut-one-click-sbc-header-view--score-value',
        scoreTotal().toLocaleString('en-US') + '/' + scoreRules().total.toLocaleString('en-US'),
    );
    for (const button of $$('button')) {
        if (button.textContent.trim() === 'Review Selection') setEnabled(button, scoreReady());
        if (button.textContent.trim() === 'Remove All') setEnabled(button, state.scoreIds.size > 0);
    }
}
function render() {
    const fragment = pages.get(state.page).content.cloneNode(true);
    document.body.replaceChildren(fragment);
    if (['club-joueurs', 'joueur-fiche'].includes(state.page)) displayRows(false);
    if (state.page === 'club-filtres') renderFilters();
    if (state.page === state.challenge) showBoard();
    if (state.page === 'sbc-score') renderScore();
    repaintCanvases();
    const status = document.createElement('div');
    status.className = 'sim-status';
    status.setAttribute('role', 'status');
    status.textContent = state.message || 'Simulation locale · Club fictif';
    document.body.append(status);
}
function back() {
    if (state.page === state.challenge && state.panel) {
        state.panel =
            state.panel === 'results' ? 'filters' : state.panel === 'filters' ? 'details' : '';
        if (!state.panel) state.selectedSlot = null;
        render();
        return;
    }
    if (state.page === 'joueur-fiche' || state.page === 'club-filtres') {
        state.page = 'club-joueurs';
        render();
        return;
    }
    const parent = { 'club-joueurs': 'club', 'sbc-score': 'sbc-groupe', 'sbc-groupe': 'sbc-liste' };
    goto(state.page === state.challenge ? 'sbc-liste' : parent[state.page] || 'home');
}
function exchange() {
    const scored = state.page === 'sbc-score';
    const valid = scored ? scoreReady() : !!$('.actionTab:not(.disabled):not(:disabled)');
    if (!valid) return;
    const ids = scored ? [...state.scoreIds] : pitchCards().map((i) => i.id);
    const accepted = window.confirm(
        'Confirmer l’échange local de ' + ids.length + ' carte(s) fictive(s) ?',
    );
    if (!accepted) return;
    for (const id of ids) state.spent.add(id);
    for (const squad of Object.values(state.squads)) {
        for (const [slot, id] of Object.entries(squad)) if (state.spent.has(id)) delete squad[slot];
    }
    for (const id of ids) state.scoreIds.delete(id);
    state.panel = '';
    state.selectedSlot = null;
    state.message = 'Échange local effectué · ' + ids.length + ' carte(s) fictive(s) utilisée(s).';
    render();
}
function click(event) {
    const target = event.target;
    if (!(target instanceof Element) || target.closest('select,input')) return;
    const button = target.closest('button');
    const text = button?.textContent.trim();
    if (button?.disabled) return;
    if (target.closest('a')) event.preventDefault();
    if (target.closest('.icon-home')) return goto('home');
    if (target.closest('.icon-club')) return goto('club');
    if (target.closest('.icon-sbc')) return goto('sbc-liste');
    if (target.closest('.players-tile')) return goto('club-joueurs');
    if (target.closest('.ut-navigation-button-control')) return back();
    const tile = target.closest('.ut-sbc-set-tile-view');
    if (tile) {
        const page = titles[$('.tileTitle', tile)?.textContent.trim()];
        if (page) goto(page);
        else {
            state.message = 'Ce défi ne fait pas partie du scénario local.';
            render();
        }
        return;
    }
    if (text === 'Start Challenge' && state.page === 'sbc-groupe') return goto('sbc-score');
    if (target.closest('button.pagination')) {
        state.pageNumber += button.classList.contains('next') ? 1 : -1;
        render();
        return;
    }
    const control = target.closest('[data-filter]');
    if (control) {
        if (
            target.closest('.ut-search-filter-control--row-button') &&
            state.filters[control.dataset.filter]
        ) {
            delete state.filters[control.dataset.filter];
            render();
            return;
        }
        return showFilterPicker(control);
    }
    if (text === 'Reset') {
        state.filters = {};
        render();
        return;
    }
    if (text === 'Search') {
        if (state.page === state.challenge) state.panel = 'results';
        else if (state.page === 'club-filtres') state.page = 'club-joueurs';
        else state.page = 'club-filtres';
        state.pageNumber = 0;
        render();
        return;
    }
    const row = target.closest('[data-player-id]');
    if (row) {
        const item = byId.get(row.dataset.playerId);
        if (target.closest('button.add') && state.panel === 'results') {
            if (!eligible(item) || usedInSquad(item) || currentSquad()[state.selectedSlot]) return;
            currentSquad()[state.selectedSlot] = item.id;
            state.panel = '';
            state.selectedSlot = null;
            state.filters = {};
            render();
            return;
        }
        state.selectedPlayer = item.id;
        // Keep the scrolling list and the visual selection stable during a scan.
        $$('[data-player-id].selected').forEach((el) => el.classList.remove('selected'));
        row.classList.add('selected');
        if (state.page === 'club-joueurs') {
            renderClubDetail();
            repaintCanvases();
        }
        return;
    }
    if (text === 'Player Bio' && state.page === 'club-joueurs') {
        state.page = 'joueur-fiche';
        render();
        return;
    }
    const slot = target.closest('.ut-squad-slot-view');
    if (slot && state.page === state.challenge && !slot.classList.contains('locked')) {
        state.selectedSlot = Number(slot.getAttribute('index'));
        state.panel = 'details';
        state.pageNumber = 0;
        state.filters = {};
        state.message = '';
        render();
        return;
    }
    if (text === 'Add Player' && state.panel === 'details') {
        state.panel = 'filters';
        const label = $('.ui-slot-selected .ut-squad-slot-pedestal-view .label')?.textContent;
        state.filters = label && label !== '---' ? { Position: label } : {};
        render();
        return;
    }
    if (text === 'Remove Player') {
        delete currentSquad()[state.selectedSlot];
        state.panel = '';
        state.selectedSlot = null;
        render();
        return;
    }
    if (text === 'Clear Squad') {
        state.squads[state.challenge] = {};
        state.selectedSlot = null;
        state.panel = '';
        render();
        return;
    }
    if (button?.matches('.workTab')) {
        state.work = !state.work;
        state.selectedSlot = null;
        state.panel = '';
        render();
        return;
    }
    const score = target.closest('[data-score-id]');
    if (score) {
        const item = byId.get(score.dataset.scoreId);
        if (eligibleForScore(item)) {
            if (state.scoreIds.has(item.id)) state.scoreIds.delete(item.id);
            else state.scoreIds.add(item.id);
            render();
        }
        return;
    }
    if (text === 'Remove All') {
        state.scoreIds.clear();
        render();
        return;
    }
    if (text === 'Auto-Select') {
        state.scoreIds.clear();
        for (const item of items.filter(eligibleForScore).sort((a, b) => a.value - b.value)) {
            state.scoreIds.add(item.id);
            if (scoreReady()) break;
        }
        render();
        return;
    }
    if (['Submit', 'Exchange Players', 'Review Selection'].includes(text)) exchange();
}
document.addEventListener('click', click);
document.addEventListener('input', (event) => {
    if (event.target.matches?.('input[placeholder*="Player Name"]'))
        state.filters.Name = event.target.value;
});
initialize().catch((error) => {
    document.body.innerText = error.message;
    console.error(error);
});
