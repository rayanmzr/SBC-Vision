import { SIMULATOR_URL, requireActionPage, type ActionTarget } from './action-target';
import { requestJson } from './api';
import {
    activeContext,
    captureActiveTab,
    imagePointToViewport,
    sameContext,
    type TabCapture,
} from './tab-capture';
import validateFrame from '../generated/vision-frame-validator.js';

type Box = { x: number; y: number; width: number; height: number };
type Control = 'club' | 'players' | 'previous' | 'next';
export type VisionFrame = {
    source: 'vision';
    capture_id: string;
    model_name: string;
    image: { width: number; height: number };
    scene: 'players' | 'club' | 'other';
    screen_hash: string;
    image_sha256: string;
    list_bbox: Box | null;
    controls: Partial<Record<Control, Box>>;
    rows: Array<{ element_id: string; bbox: Box; detector: string; list_index?: number | null }>;
    ocr?: {
        cards: Array<{
            element_id: string;
            reading: { name: string; rating: number } | null;
            issues: string[];
            candidate_ids: number[];
        }>;
    } | null;
};
export type VisionTrack = {
    id: string;
    page: number;
    candidate_ids: number[];
    catalogue: { name: string; rating: number; positions: string[] } | null;
    rating_source: 'ocr' | 'catalogue' | null;
    ocr_fields: Record<
        string,
        {
            value: string | number | Record<string, number>;
            confidence: number;
            capture_id: string;
        }
    >;
    issues: string[];
    needs_confirmation: true;
};
export type VisionReport = {
    capture_ids?: string[];
    tracking?: {
        complete: boolean;
        instances: number;
        pages: number;
        identified: number;
        pending: number;
        copies: Record<string, number>;
        issues: string[];
        tracks: VisionTrack[];
    } | null;
    source: 'vision';
    captures: number;
    readings: number;
    identified: number;
    uncertain: number;
    complete: boolean;
    inventory_updated: boolean;
    confirmation?: {
        items: number;
        protected: number;
        loans: number;
        excluded: number;
    };
    cards_observed?: number;
    coverage_complete?: boolean;
    unread_rows?: Array<{ page: number; row: number }>;
    cards?: Array<{
        element_id: string;
        reading: { capture_id: string; name: string; rating: number; position?: string | null };
        catalogue_rating?: number;
        issues: string[];
        candidate_ids: number[];
    }>;
};

// Actionneur générique : aucun nom, attribut de joueur, sélecteur ou HTML n'est lu.
export function visionPointInTab(
    command: {
        type: 'click' | 'scroll';
        x: number;
        y: number;
        amount: number;
    },
    simulatorUrl?: string,
) {
    if (
        simulatorUrl
            ? location.href !== simulatorUrl
            : !['ea.com', 'www.ea.com'].includes(location.hostname) ||
              !location.pathname.includes('/ultimate-team/web-app/')
    )
        throw new Error('Ouvrir la Web App EA.');
    const { type, x, y, amount } = command;
    if (
        ![x, y, amount].every(Number.isFinite) ||
        x < 0 ||
        y < 0 ||
        x >= innerWidth ||
        y >= innerHeight ||
        Math.abs(amount) > 100000
    )
        throw new Error('Coordonnées vision invalides.');
    const target = document.elementFromPoint(x, y);
    if (!target) throw new Error('Point visuel inaccessible.');
    if (type === 'scroll') {
        let node: Element | null = target;
        while (node && node.scrollHeight <= node.clientHeight + 2) node = node.parentElement;
        if (node) node.scrollBy({ top: amount, behavior: 'instant' });
        else window.scrollBy({ top: amount, behavior: 'instant' });
    } else if (type === 'click') {
        for (const event of ['mousedown', 'mouseup', 'click'])
            target.dispatchEvent(
                new MouseEvent(event, {
                    bubbles: true,
                    button: 0,
                    buttons: event === 'mousedown' ? 1 : 0,
                    clientX: x,
                    clientY: y,
                }),
            );
    } else throw new Error('Action vision inconnue.');
    return true;
}

async function pixelHash(capture: TabCapture, box: Box) {
    const bitmap = await createImageBitmap(capture.file),
        canvas = new OffscreenCanvas(64, 96),
        context = canvas.getContext('2d')!;
    context.drawImage(bitmap, box.x, box.y, box.width, box.height, 0, 0, 64, 96);
    bitmap.close();
    const bytes = context.getImageData(0, 0, 64, 96).data;
    for (let i = 0; i < bytes.length; i++) bytes[i] = Math.floor(bytes[i] / 16) * 16;
    return Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', bytes)))
        .map((x) => x.toString(16).padStart(2, '0'))
        .join('');
}

export async function scanVision(
    base: string,
    signal: AbortSignal,
    progress: (message: string) => void,
    maxFrames = 500,
    target: ActionTarget = 'ea',
): Promise<VisionReport> {
    if (!Number.isInteger(maxFrames) || maxFrames < 3 || maxFrames > 500)
        throw new Error('Le parcours vision demande entre 3 et 500 captures.');
    const initial = await activeContext(signal),
        captureIds: string[] = [],
        actions: Array<{ capture_id: string; action: Control | 'up' | 'down' }> = [];
    requireActionPage(initial.viewport.href, target);
    let capture: TabCapture | undefined,
        frame: VisionFrame | undefined,
        complete = false;
    const release = () => {
        if (capture) URL.revokeObjectURL(capture.url);
        capture = undefined;
    };
    async function observe() {
        release();
        signal.throwIfAborted();
        if (captureIds.length >= maxFrames) return false;
        const context = await activeContext(signal);
        if (
            context.tabId !== initial.tabId ||
            context.documentId !== initial.documentId ||
            context.viewport.href !== initial.viewport.href
        )
            throw new Error('L’onglet a changé ; arrêt du scan vision.');
        capture = await captureActiveTab(signal);
        if (!sameContext(capture.context, context))
            throw new Error('L’onglet a changé avant la capture vision.');
        const id = crypto.randomUUID();
        const result = await requestJson(
            base,
            `/api/v1/perception/club-analyze?capture_id=${id}`,
            { method: 'POST', headers: { 'Content-Type': 'image/png' }, body: capture.file },
            signal,
            25000,
        );
        if (!validateFrame(result)) throw new Error('Observation vision non conforme.');
        frame = result as VisionFrame;
        if (
            frame.capture_id !== id ||
            frame.image.width !== capture.width ||
            frame.image.height !== capture.height ||
            !sameContext(capture.context, context)
        )
            throw new Error('La réponse vision ne correspond pas à la capture.');
        captureIds.push(id);
        progress(
            `Vision uniquement : ${captureIds.length} captures analysées ; lecture des cartes visibles…`,
        );
        return true;
    }
    async function act(action: Control | 'up' | 'down') {
        if (captureIds.length >= maxFrames) return false;
        if (!frame || !capture) throw new Error('Capture absente.');
        const scroll = action === 'up' || action === 'down',
            box = scroll ? frame.list_bbox : frame.controls[action];
        if (!box) throw new Error('Commande non reconnue dans les pixels.');
        if (!scroll) {
            // Le bouton doit être identique. Pour la pagination, vérifier aussi la liste.
            const area = frame.list_bbox;
            const fresh = await captureActiveTab(signal);
            try {
                if (
                    !sameContext(fresh.context, capture.context) ||
                    fresh.width !== capture.width ||
                    fresh.height !== capture.height ||
                    (await pixelHash(fresh, box)) !== (await pixelHash(capture, box)) ||
                    (area && (await pixelHash(fresh, area)) !== (await pixelHash(capture, area)))
                )
                    throw new Error('L’image a changé avant le clic vision.');
            } finally {
                URL.revokeObjectURL(fresh.url);
            }
        }
        const point = imagePointToViewport(capture, box),
            context = await activeContext(signal);
        if (!sameContext(context, capture.context)) throw new Error('L’onglet a changé.');
        signal.throwIfAborted();
        const row = scroll && frame.rows.find((row) => row.list_index != null);
        const hasUnread =
            row &&
            frame.rows.some(
                (row) =>
                    !frame?.ocr?.cards.some(
                        (card) => card.element_id === row.element_id && card.reading,
                    ),
            );
        const scrollStep = row
            ? Math.min(
                  context.viewport.height * 0.38,
                  ((row.bbox.height * context.viewport.height) / frame.image.height) *
                      (hasUnread ? 1.35 : 2.2),
              )
            : context.viewport.height * 0.38;
        const command: Parameters<typeof visionPointInTab>[0] = {
            type: scroll ? 'scroll' : 'click',
            ...point,
            amount: action === 'up' ? -100000 : scrollStep,
        };
        const results = await chrome.scripting.executeScript({
            target: { tabId: initial.tabId, documentIds: [initial.documentId] },
            func: visionPointInTab,
            args: target === 'simulator' ? [command, SIMULATOR_URL] : [command],
        });
        if (!results.some((r) => r.frameId === 0 && r.result === true))
            throw new Error('L’action vision n’a pas été confirmée.');
        actions.push({ capture_id: frame.capture_id, action });
        await new Promise((resolve) => setTimeout(resolve, 350));
        signal.throwIfAborted();
        return observe();
    }
    async function waitForScreen(ready: (screen: VisionFrame) => boolean) {
        for (let attempt = 0; frame && !ready(frame) && attempt < 4; attempt++) {
            await new Promise((resolve) => setTimeout(resolve, 350));
            if (!(await observe())) break;
        }
    }
    try {
        await observe();
        if (frame?.scene !== 'players') {
            progress('Ouverture du club par Vision + OCR…');
            await waitForScreen((screen) => screen.scene !== 'other' || !!screen.controls.club);
            if (frame?.scene === 'other' && frame.controls.club && (await act('club'))) {
                await waitForScreen((screen) => screen.scene !== 'other');
            }
            await waitForScreen((screen) => screen.scene !== 'club' || !!screen.controls.players);
            if (frame?.scene === 'club' && frame.controls.players && (await act('players'))) {
                await waitForScreen((screen) => screen.scene === 'players');
            }
        }
        if (frame?.scene !== 'players')
            throw new Error('Ouvrir « Club → Players » : la vision ne reconnaît pas cet écran.');
        let previousPages = 0;
        while (frame.controls.previous && previousPages++ < 50) {
            const previous = frame.screen_hash;
            if (!(await act('previous')) || frame.screen_hash === previous) break;
        }
        if (frame.controls.previous)
            throw new Error('La vision n’a pas pu revenir à la première page.');
        await act('up');
        while (captureIds.length < maxFrames && frame?.scene === 'players') {
            const before = frame.screen_hash;
            if (!(await act('down')) || frame.scene !== 'players') break;
            if (frame.screen_hash !== before) continue;
            if (!frame.controls.next) {
                complete = true;
                break;
            }
            if (!(await act('next')) || frame.scene !== 'players' || frame.screen_hash === before)
                break;
            if (!(await act('up'))) break;
        }
        const result = (await requestJson(
            base,
            '/api/v1/sbc/vision-scan',
            {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ capture_ids: captureIds, actions, complete }),
            },
            signal,
            15000,
        )) as VisionReport;
        if (
            result.source !== 'vision' ||
            result.inventory_updated !== false ||
            result.captures !== captureIds.length
        )
            throw new Error('Le relevé vision n’a pas pu être vérifié.');
        return result;
    } finally {
        release();
    }
}
