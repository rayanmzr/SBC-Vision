// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import VisionInventoryForm from './VisionInventoryForm';
import type { VisionReport } from './lib/vision-scan';

afterEach(() => {
    cleanup();
    sessionStorage.clear();
    vi.unstubAllGlobals();
});
const api = 'http://127.0.0.1:8000';
const revision = 'a'.repeat(64);
const option = {
    id: 42,
    name: 'Carte exemple',
    rating: 84,
    positions: ['ST'],
    stats: { PAC: 80 },
    nation_id: 1,
    league_id: 2,
    club_id: 3,
};
const review = {
    revision,
    inventory_count: 8,
    protected_ids: [],
    options: [option],
    suggestions: { one: [42], two: [42] },
};
const report: VisionReport = {
    source: 'vision',
    capture_ids: ['scan'],
    captures: 2,
    readings: 2,
    identified: 1,
    uncertain: 1,
    complete: true,
    inventory_updated: false,
    tracking: {
        complete: true,
        instances: 2,
        pages: 1,
        identified: 1,
        pending: 1,
        copies: {},
        issues: [],
        tracks: ['one', 'two'].map((id, n) => ({
            id,
            page: 1,
            candidate_ids: n ? [] : [42],
            catalogue: null,
            rating_source: null,
            ocr_fields: {},
            issues: [],
            needs_confirmation: true,
        })),
    },
};
const props = {
    report,
    api,
    busy: false,
    onBusy: vi.fn(),
    onSaved: vi.fn(async () => {}),
    inspect: vi.fn(),
};

it('exige la correction, le statut et la confirmation avant tout enregistrement', async () => {
    const receipt = {
        ...report,
        inventory_updated: true,
        confirmation: { items: 1, protected: 0, loans: 1, excluded: 0 },
    };
    const fetcher = vi.fn(
        async (_url: unknown, init?: RequestInit) =>
            new Response(JSON.stringify(init?.method === 'POST' ? receipt : review)),
    );
    vi.stubGlobal('fetch', fetcher);
    const saved = vi.fn(async () => {});
    render(<VisionInventoryForm {...props} onSaved={saved} />);
    const version = await screen.findByRole('combobox', { name: 'Version two' });
    const submit = screen.getByRole('button', {
        name: 'Enregistrer l’inventaire confirmé',
    }) as HTMLButtonElement;
    fireEvent.change(screen.getByRole('combobox', { name: 'Statut one' }), {
        target: { value: 'loan' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Marquer les autres comme disponibles' }));
    fireEvent.click(screen.getByRole('checkbox'));
    expect(submit.disabled).toBe(true);
    expect(fetcher.mock.calls.some(([, init]) => init?.method === 'POST')).toBe(false);
    fireEvent.change(version, { target: { value: '42' } });
    expect((screen.getByRole('checkbox') as HTMLInputElement).checked).toBe(false);
    fireEvent.click(screen.getByRole('checkbox'));
    fireEvent.click(submit);
    await waitFor(() => expect(saved).toHaveBeenCalledWith(receipt));
    const [, init] = fetcher.mock.calls.find(([, value]) => value?.method === 'POST')!;
    expect(JSON.parse(String(init?.body))).toEqual({
        expected_revision: revision,
        confirmed: true,
        choices: {
            one: { card_id: 42, status: 'loan', manual: false },
            two: { card_id: 42, status: 'available', manual: true },
        },
    });
});

it('retrouve un brouillon après fermeture, sans rétablir la confirmation finale', async () => {
    vi.stubGlobal(
        'fetch',
        vi.fn(async () => new Response(JSON.stringify(review))),
    );
    const view = render(<VisionInventoryForm {...props} />);
    const status = await screen.findByRole('combobox', { name: 'Statut two' });
    fireEvent.change(status, { target: { value: 'excluded' } });
    await waitFor(() =>
        expect(sessionStorage.getItem(`sbc-vision-review:${api}:scan`)).toContain('excluded'),
    );
    view.unmount();
    render(<VisionInventoryForm {...props} />);
    await waitFor(() =>
        expect(
            (screen.getByRole('combobox', { name: 'Statut two' }) as HTMLSelectElement).value,
        ).toBe('excluded'),
    );
    expect((screen.getByRole('checkbox') as HTMLInputElement).checked).toBe(false);
});

it('ignore un brouillon lié à une ancienne révision de l’inventaire', async () => {
    sessionStorage.setItem(
        `sbc-vision-review:${api}:scan`,
        JSON.stringify({
            revision: 'b'.repeat(64),
            options: [option],
            choices: { two: { card_id: 42, status: 'available', manual: true } },
        }),
    );
    vi.stubGlobal(
        'fetch',
        vi.fn(async () => new Response(JSON.stringify(review))),
    );
    render(<VisionInventoryForm {...props} />);
    expect(
        ((await screen.findByRole('combobox', { name: 'Statut two' })) as HTMLSelectElement).value,
    ).toBe('review');
    expect((screen.getByRole('combobox', { name: 'Version two' }) as HTMLSelectElement).value).toBe(
        '',
    );
});
