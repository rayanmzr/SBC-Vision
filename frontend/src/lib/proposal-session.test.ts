// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest';
import { loadProposal, saveProposal, type SavedProposal } from './proposal-session';
import fixture from '../../../data/fixtures/workspace-api.synthetic.json';
import { SIMULATOR_API, SIMULATOR_URL } from './action-target';

function proposal(): SavedProposal {
    return {
        base: SIMULATOR_API,
        target: 'simulator',
        budget: 2000,
        cap: 1000,
        prepared: {
            ...structuredClone(fixture.proposal),
            context: {
                tabId: 3,
                windowId: 2,
                documentId: 'simulation-document',
                viewport: {
                    href: SIMULATOR_URL,
                    width: 1512,
                    height: 861,
                    pixelRatio: 1,
                    scrollX: 0,
                    scrollY: 0,
                    visualScale: 1,
                    offsetX: 0,
                    offsetY: 0,
                    timeOrigin: 100,
                    visibility: 'visible',
                },
            },
            board: {
                title: 'Défi fictif',
                requirements: 'Number of Players: 3',
                positions: ['CAM', 'CM', 'ST'],
                slot_indices: [0, 1, 2],
            },
        },
    } as SavedProposal;
}

afterEach(() => {
    sessionStorage.clear();
    vi.unstubAllGlobals();
});

it('retrouve le rapport et le contexte après fermeture du popup puis les efface après accord', async () => {
    const saved = proposal();
    await saveProposal(saved.base, saved.target, saved);
    expect(await loadProposal(saved.base, saved.target)).toEqual(saved);
    expect(await loadProposal('http://127.0.0.1:8000', 'ea')).toBeNull();
    await saveProposal(saved.base, saved.target, null);
    expect(await loadProposal(saved.base, saved.target)).toBeNull();
});

it.each(['contexte', 'rapport', 'budget', 'emplacements'])(
    'écarte une proposition stockée incohérente : %s',
    async (kind) => {
        const saved = proposal();
        if (kind === 'contexte') saved.prepared.context.viewport.href = 'https://www.ea.com/';
        if (kind === 'rapport') saved.prepared.report.solution.total_cost = 1;
        if (kind === 'budget') saved.budget++;
        if (kind === 'emplacements') saved.prepared.board.slot_indices = [0, 0, 1];
        await saveProposal(saved.base, saved.target, saved);
        expect(await loadProposal(saved.base, saved.target)).toBeNull();
        expect(sessionStorage.length).toBe(0);
    },
);

it('utilise la session Chrome pour survivre à une nouvelle instance du popup', async () => {
    const entries: Record<string, unknown> = {};
    vi.stubGlobal('chrome', {
        runtime: { id: 'sbc-extension' },
        storage: {
            session: {
                get: vi.fn(async (key: string) => ({ [key]: entries[key] })),
                set: vi.fn(async (value: Record<string, unknown>) => {
                    Object.assign(entries, value);
                }),
                remove: vi.fn(async (key: string) => {
                    delete entries[key];
                }),
            },
        },
    });
    const saved = proposal();
    await saveProposal(saved.base, saved.target, saved);
    expect(await loadProposal(saved.base, saved.target)).toEqual(saved);
    expect(sessionStorage.length).toBe(0);
});
