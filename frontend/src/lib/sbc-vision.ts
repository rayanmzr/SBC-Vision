import { SIMULATOR_URL, requireActionPage, type ActionTarget } from './action-target';
import { requestJson } from './api';
import { loadWorkspace, solveWorkspace, type PlacementCard, type Workspace } from './sbc-api';
import type { PreparedSbc } from './sbc-fill';
import type { SolverReport } from './sbc-report';
import {
    captureActiveTab,
    activeContext,
    imagePointToViewport,
    sameContext,
    type TabCapture,
} from './tab-capture';

type Box = { x: number; y: number; width: number; height: number };
type Slot = { bbox: Box; position: string };
type Control = 'add_player' | 'name' | 'search' | 'reset' | 'scroll' | 'next';
type Frame = {
    capture_id: string;
    image: { width: number; height: number };
    source: 'vision';
    stage: 'squad' | 'details' | 'filters' | 'results' | 'unknown';
    title: string;
    requirements: string;
    heading: Box | null;
    panel: Box | null;
    slots: Slot[];
    controls: Partial<Record<Control, Box>>;
    rows: {
        name: string;
        stats: Record<string, number>;
        candidate_ids: number[];
        bbox: Box;
        add: Box;
    }[];
    issues: string[];
};
type Action = { x: number; y: number } & (
    { kind: 'click' } | { kind: 'scroll'; distance: number } | { kind: 'name'; name: string }
);
type State = { capture: TabCapture; frame: Frame };
export type VisionBoard = { slots: Slot[] };

async function analyze(base: string, capture: TabCapture, signal: AbortSignal): Promise<Frame> {
    const id = crypto.randomUUID();
    const frame = (await requestJson(
        base,
        '/api/v1/perception/sbc-analyze?capture_id=' + id,
        { method: 'POST', headers: { 'Content-Type': 'image/png' }, body: capture.file },
        signal,
        20000,
    )) as Frame;
    if (
        frame.source !== 'vision' ||
        frame.capture_id !== id ||
        frame.image.width !== capture.width ||
        frame.image.height !== capture.height ||
        !['squad', 'details', 'filters', 'results', 'unknown'].includes(frame.stage) ||
        !Array.isArray(frame.slots) ||
        !Array.isArray(frame.rows) ||
        !Array.isArray(frame.issues)
    )
        throw new Error('Observation du SBC incompatible avec la capture.');
    for (const bounds of [
        frame.heading,
        frame.panel,
        ...frame.slots.map((s) => s.bbox),
        ...frame.rows.flatMap((r) => [r.add, r.bbox]),
        ...Object.values(frame.controls),
    ])
        if (bounds) imagePointToViewport(capture, bounds);
    return frame;
}

export async function prepareVisionSbc(
    base: string,
    workspace: Workspace,
    budget: number,
    cap: number,
    signal: AbortSignal,
    progress: (message: string) => void,
    target: ActionTarget,
): Promise<PreparedSbc> {
    progress('Lecture visuelle des conditions et des cases du SBC…');
    const context = await activeContext(signal);
    requireActionPage(context.viewport.href, target);
    const capture = await captureActiveTab(signal);
    try {
        if (!sameContext(capture.context, context)) throw new Error('L’onglet du SBC a changé.');
        const frame = await analyze(base, capture, signal);
        if (frame.stage !== 'squad' || frame.issues.length || !frame.title || !frame.requirements)
            throw new Error(frame.issues.join(' ') || 'Ouvre les conditions du SBC à l’écran.');
        const positions = frame.slots.map((s) => s.position);
        if (!positions.length)
            throw new Error('Ouvre une composition vide dont les cases sont entièrement visibles.');
        const reading = (await requestJson(
            base,
            '/api/v1/sbc/read',
            {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    source: 'vision',
                    requirements: frame.requirements,
                    positions,
                    budget,
                    market: 'pc',
                }),
            },
            signal,
            15000,
        )) as { ready: boolean; challenge: SolverReport['challenge']; issues: string[] };
        if (!reading.ready || !reading.challenge)
            throw new Error('Conditions à relire. ' + reading.issues.join(' '));
        if (reading.challenge.mode !== 'squad')
            throw new Error('Cette lecture visuelle prend en charge les SBC de composition.');
        progress('Recherche de la meilleure composition avec l’inventaire confirmé…');
        const solved = await solveWorkspace(
            base,
            { ...workspace, challenge: { ...reading.challenge, max_card_value: cap } },
            budget,
            signal,
            true,
        );
        return {
            ...solved,
            context,
            board: {
                title: frame.title,
                requirements: frame.requirements,
                positions,
                slot_indices: positions.map((_, i) => i),
            },
            vision: { slots: frame.slots },
        };
    } finally {
        URL.revokeObjectURL(capture.url);
    }
}

// Seul l'envoi de l'action passe dans la page. Toute identification vient des pixels.
export function sbcPointInTab(action: Action, simulatorUrl?: string) {
    if (
        simulatorUrl
            ? location.href !== simulatorUrl
            : location.protocol !== 'https:' ||
              !['ea.com', 'www.ea.com'].includes(location.hostname) ||
              !location.pathname.includes('/ultimate-team/web-app/')
    )
        throw new Error('L’onglet du SBC a changé.');
    if (
        ![action.x, action.y].every(Number.isFinite) ||
        action.x < 0 ||
        action.y < 0 ||
        action.x >= innerWidth ||
        action.y >= innerHeight
    )
        throw new Error('Point visuel hors de l’écran.');
    const element = document.elementFromPoint(action.x, action.y);
    if (!element) return false;
    if (action.kind === 'scroll') {
        if (!Number.isFinite(action.distance) || Math.abs(action.distance) > innerHeight)
            return false;
        let area: Element | null = element;
        while (
            area &&
            (area.scrollHeight <= area.clientHeight + 2 ||
                !['auto', 'scroll'].includes(getComputedStyle(area).overflowY))
        )
            area = area.parentElement;
        if (!area || area === document.body || area === document.documentElement) return false;
        const before = area.scrollTop;
        area.scrollBy({ top: action.distance, behavior: 'instant' });
        return area.scrollTop !== before;
    }
    if (action.kind === 'name') {
        if (
            !(element instanceof HTMLInputElement) ||
            element.disabled ||
            element.readOnly ||
            !['text', 'search'].includes(element.type) ||
            !action.name.trim() ||
            action.name.length > 100 ||
            /[\u0000-\u001f\u007f]/u.test(action.name)
        )
            return false;
        element.focus();
        Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(
            element,
            action.name,
        );
        element.dispatchEvent(new Event('input', { bubbles: true }));
        element.dispatchEvent(new Event('change', { bubbles: true }));
        element.blur();
        return true;
    }
    for (const type of ['mousedown', 'mouseup', 'click'])
        element.dispatchEvent(
            new MouseEvent(type, {
                bubbles: true,
                button: 0,
                buttons: type === 'mousedown' ? 1 : 0,
                clientX: action.x,
                clientY: action.y,
            }),
        );
    return true;
}

async function fingerprints(capture: TabCapture, regions: Box[]) {
    const bitmap = await createImageBitmap(capture.file);
    try {
        const canvas = new OffscreenCanvas(bitmap.width, bitmap.height);
        const ctx = canvas.getContext('2d', { willReadFrequently: true })!;
        ctx.drawImage(bitmap, 0, 0);
        return await Promise.all(
            regions.map(async ({ x, y, width, height }) => {
                const data = ctx.getImageData(x, y, width, height).data;
                return Array.from(
                    new Uint8Array(await crypto.subtle.digest('SHA-256', data)),
                    (b) => b.toString(16).padStart(2, '0'),
                ).join('');
            }),
        );
    } finally {
        bitmap.close();
    }
}

async function slotPixels(capture: TabCapture, regions: Box[]) {
    const bitmap = await createImageBitmap(capture.file);
    try {
        const canvas = new OffscreenCanvas(20, 28);
        const ctx = canvas.getContext('2d', { willReadFrequently: true })!;
        return regions.map(({ x, y, width, height }) => {
            ctx.clearRect(0, 0, 20, 28);
            ctx.drawImage(bitmap, x, y, width, height, 0, 0, 20, 28);
            return ctx.getImageData(0, 0, 20, 28).data;
        });
    } finally {
        bitmap.close();
    }
}

function distance(a: Uint8ClampedArray, b: Uint8ClampedArray) {
    return a.reduce((sum, p, i) => sum + Math.abs(p - b[i]), 0) / a.length;
}

function inset(b: Box, fraction: number): Box {
    const x = Math.round(b.width * fraction),
        y = Math.round(b.height * fraction);
    return { x: b.x + x, y: b.y + y, width: b.width - 2 * x, height: b.height - 2 * y };
}

function stableSlots(a: Slot[], b: Slot[]) {
    return (
        a.length === b.length &&
        a.every(({ bbox, position }, i) => {
            const slot = b[i];
            return (
                !!slot &&
                position === slot.position &&
                (Object.keys(bbox) as (keyof Box)[]).every((k) => bbox[k] === slot.bbox[k])
            );
        })
    );
}

export async function fillVisionSbc(
    base: string,
    proposal: PreparedSbc,
    cards: PlacementCard[],
    signal: AbortSignal,
    progress: (message: string) => void,
    target: ActionTarget,
) {
    const context = await activeContext(signal);
    requireActionPage(context.viewport.href, target);
    if (!proposal.vision || !sameContext(context, proposal.context))
        throw new Error('Recalcule la composition sur l’onglet et la taille de fenêtre actuels.');
    const slots = proposal.vision.slots;
    const interiors = slots.map((s) => inset(s.bbox, 0.18));
    let latest: TabCapture | undefined;
    let heading: Box | undefined;
    let steps = 0;
    let filled = 0;
    const deadline = Date.now() + 180000;
    async function screenshot() {
        if (Date.now() > deadline || ++steps > 225)
            throw new Error('Limite du parcours visuel atteinte.');
        const capture = await captureActiveTab(signal);
        if (!sameContext(capture.context, context)) {
            URL.revokeObjectURL(capture.url);
            throw new Error('L’onglet ou la taille de l’écran a changé.');
        }
        return capture;
    }
    async function observe(): Promise<State> {
        if (latest) URL.revokeObjectURL(latest.url);
        latest = await screenshot();
        const frame = await analyze(base, latest, signal);
        return { capture: latest, frame };
    }
    async function perform(
        state: State,
        bounds: Box | undefined,
        command:
            | Omit<Action, 'x' | 'y'>
            | { kind: 'name'; name: string }
            | { kind: 'scroll'; distance: number },
    ) {
        if (!bounds || !state.frame.panel) throw new Error('Commande visuelle absente ou ambiguë.');
        const areas = [bounds, state.frame.panel, ...interiors, ...(heading ? [heading] : [])];
        const before = await fingerprints(state.capture, areas);
        const fresh = await screenshot();
        try {
            const hashes = await fingerprints(fresh, areas);
            if (hashes.some((hash, i) => hash !== before[i]))
                throw new Error('L’écran a changé avant le clic visuel.');
            const point = imagePointToViewport(fresh, bounds);
            if (!sameContext(await activeContext(signal), context))
                throw new Error('Le SBC a changé.');
            signal.throwIfAborted();
            const result = await chrome.scripting.executeScript({
                target: { tabId: context.tabId, documentIds: [context.documentId] },
                func: sbcPointInTab,
                args: [
                    { ...command, ...point } as Action,
                    target === 'simulator' ? SIMULATOR_URL : undefined,
                ],
            });
            if (
                !result.some(
                    (r) => r.frameId === 0 && r.documentId === context.documentId && r.result,
                )
            )
                throw new Error('Commande visuelle non exécutée.');
        } finally {
            URL.revokeObjectURL(fresh.url);
        }
    }
    async function checkRevision() {
        const fresh = await loadWorkspace(base, signal);
        if (fresh.revision !== proposal.revision || fresh.mode !== proposal.mode)
            throw new Error('Inventaire modifié. Recalcule la composition.');
    }
    try {
        let state = await observe();
        if (
            !state.frame.heading ||
            state.frame.issues.length ||
            state.frame.stage !== 'squad' ||
            state.frame.title !== proposal.board.title ||
            state.frame.requirements !== proposal.board.requirements ||
            !stableSlots(slots, state.frame.slots)
        )
            throw new Error('Les conditions ou les cases ont changé depuis le calcul.');
        heading = state.frame.heading;
        const [titleHash] = await fingerprints(state.capture, [heading]);
        const reference = await slotPixels(state.capture, interiors);
        async function after(stage: Frame['stage'], changedSlot?: number) {
            const next = await observe();
            const [title] = await fingerprints(next.capture, [heading!]);
            const pixels = await slotPixels(next.capture, interiors);
            if (
                next.frame.stage !== stage ||
                title !== titleHash ||
                pixels.some((patch, i) => i !== changedSlot && distance(patch, reference[i]) > 3)
            )
                throw new Error(`La nouvelle capture ne confirme pas l’écran attendu (${stage}).`);
            if (stage === 'squad' && changedSlot !== undefined) {
                if (distance(pixels[changedSlot], reference[changedSlot]) < 8)
                    throw new Error('La case visée ne montre pas une nouvelle carte.');
                reference[changedSlot] = pixels[changedSlot];
            }
            return next;
        }
        for (const card of [...cards].sort((a, b) => a.slot - b.slot)) {
            await checkRevision();
            progress(`Placement visuel ${filled + 1}/${cards.length} · ${card.reading.name}`);
            const slot = slots[card.slot];
            if (!slot) throw new Error('Case visuelle introuvable.');
            const outline = inset(slot.bbox, -0.17);
            const [beforeOutline] = await slotPixels(state.capture, [outline]);
            await perform(state, slot.bbox, { kind: 'click' });
            state = await after('details', card.slot);
            const [selectedOutline] = await slotPixels(state.capture, [outline]);
            if (!selectedOutline.some((color, i) => color - beforeOutline[i] > 70))
                throw new Error('Le cadre de sélection de la case n’est pas visible.');
            await perform(state, state.frame.controls.add_player, { kind: 'click' });
            state = await after('filters');
            if (proposal.report.challenge.position_mode === 'any') {
                await perform(state, state.frame.controls.reset, { kind: 'click' });
                state = await after('filters');
            }
            for (let i = 0; i < 4 && !state.frame.controls.name; i++) {
                await perform(state, state.frame.controls.scroll, {
                    kind: 'scroll',
                    distance: context.viewport.height * 0.19,
                });
                state = await after('filters');
            }
            // Le champ est identifié par le texte « Type Player Name ».
            await perform(state, state.frame.controls.name, {
                kind: 'name',
                name: card.reading.name,
            });
            state = await after('filters');
            await perform(state, state.frame.controls.search, { kind: 'click' });
            state = await after('results');
            const matches = state.frame.rows.filter(
                (r) =>
                    r.candidate_ids.length === 1 &&
                    r.candidate_ids[0] === card.card_id &&
                    Object.keys(r.stats).length === 6 &&
                    Object.entries(card.reading.stats).every(
                        ([key, value]) => r.stats[key] === value,
                    ),
            );
            if (matches.length !== 1)
                throw new Error(`Version de ${card.reading.name} non confirmée par l’image.`);
            await checkRevision();
            await perform(state, matches[0].add, { kind: 'click' });
            const placed = await after('squad', card.slot);
            if (
                placed.frame.title !== proposal.board.title ||
                placed.frame.requirements !== proposal.board.requirements ||
                placed.frame.issues.length
            )
                throw new Error('Les conditions après le placement doivent être vérifiées.');
            state = placed;
            filled++;
        }
        return filled;
    } catch (error) {
        throw new Error(
            `${filled ? `${filled} placement(s) vérifié(s). ` : ''}${error instanceof Error ? error.message : 'Placement interrompu.'} Vérifie le terrain avant de reprendre.`,
        );
    } finally {
        if (latest) URL.revokeObjectURL(latest.url);
    }
}
