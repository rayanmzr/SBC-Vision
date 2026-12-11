import validateSolveResponse from '../generated/solve-response-validator.js';
import { isExtension } from './platform';
import { requireActionPage, type ActionTarget } from './action-target';
import { parseSolverReport } from './sbc-report';
import { validateViewport } from './tab-capture';
import type { PreparedSbc } from './sbc-fill';

export type SavedProposal = {
    base: string;
    target: ActionTarget;
    budget: number;
    cap: number;
    prepared: PreparedSbc;
};

const storageKey = (base: string, target: ActionTarget) => `sbc-proposal:${target}:${base}`;

export async function saveProposal(
    base: string,
    target: ActionTarget,
    value: SavedProposal | null,
) {
    const key = storageKey(base, target);
    // La session Chrome survit à la fermeture du popup. Les clés API restent en mémoire.
    if (isExtension() && chrome.storage.session) {
        if (value) await chrome.storage.session.set({ [key]: value });
        else await chrome.storage.session.remove(key);
    } else if (value) sessionStorage.setItem(key, JSON.stringify(value));
    else sessionStorage.removeItem(key);
}

export async function loadProposal(
    base: string,
    target: ActionTarget,
): Promise<SavedProposal | null> {
    const key = storageKey(base, target);
    const raw: unknown =
        isExtension() && chrome.storage.session
            ? (await chrome.storage.session.get(key))[key]
            : JSON.parse(sessionStorage.getItem(key) ?? 'null');
    if (!raw) return null;
    try {
        const saved = raw as SavedProposal;
        const p = saved.prepared;
        if (
            saved.base !== base ||
            saved.target !== target ||
            !Number.isSafeInteger(saved.budget) ||
            saved.budget < 0 ||
            !Number.isSafeInteger(saved.cap) ||
            saved.cap < 1 ||
            !p ||
            !validateSolveResponse({
                mode: p.mode,
                revision: p.revision,
                report: p.report,
                placement: p.placement,
            }) ||
            p.mode !== (target === 'simulator' ? 'demo' : 'local') ||
            p.report.data_kind !== (target === 'simulator' ? 'synthetic' : 'local') ||
            p.report.challenge.budget !== saved.budget ||
            p.report.challenge.max_card_value !== saved.cap ||
            !Number.isInteger(p.context?.tabId) ||
            !Number.isInteger(p.context?.windowId) ||
            typeof p.context?.documentId !== 'string' ||
            !p.context.documentId ||
            typeof p.board?.title !== 'string' ||
            typeof p.board?.requirements !== 'string' ||
            !Array.isArray(p.board.positions) ||
            !Array.isArray(p.board.slot_indices) ||
            p.board.slot_indices.length !== p.board.positions.length ||
            new Set(p.board.slot_indices).size !== p.board.slot_indices.length ||
            !p.board.slot_indices.every((i) => Number.isInteger(i) && i >= 0 && i <= 10) ||
            JSON.stringify(p.board.positions) !== JSON.stringify(p.report.challenge.positions)
        )
            throw new Error('Proposition enregistrée invalide.');
        validateViewport(p.context.viewport);
        requireActionPage(p.context.viewport.href, target);
        if (parseSolverReport(p.report).kind !== 'solver') throw new Error('Rapport à confirmer.');
        return saved;
    } catch {
        await saveProposal(base, target, null);
        return null;
    }
}
