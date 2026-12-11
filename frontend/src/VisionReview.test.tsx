// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import VisionReview from './VisionReview';
import type { VisionReport } from './lib/vision-scan';

afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
});

const report: VisionReport = {
    source: 'vision',
    captures: 3,
    readings: 1,
    identified: 1,
    uncertain: 0,
    complete: true,
    inventory_updated: false,
    tracking: {
        complete: true,
        instances: 2,
        pages: 1,
        identified: 2,
        pending: 0,
        copies: { '42': 2 },
        issues: [],
        tracks: [1, 2].map((id) => ({
            id: String(id),
            page: 1,
            candidate_ids: [42],
            catalogue: { name: 'Carte exemple', rating: 89, positions: ['CM'] },
            rating_source: 'catalogue',
            ocr_fields: {},
            issues: [],
            needs_confirmation: true,
        })),
    },
};

it('affiche deux copies identiques et attribue leur note au catalogue', () => {
    render(<VisionReview report={report} />);
    expect(screen.getByText('2 exemplaires proposés · Carte exemple')).toBeTruthy();
    expect(screen.getAllByText(/Note fournie par le catalogue/)).toHaveLength(2);
    expect(screen.queryByText(/Note lue sur la capture/)).toBeNull();
    expect(screen.getByText(/Les lectures restent à confirmer/)).toBeTruthy();
});

it('signale un comptage interrompu même lorsque les cartes ont une version proposée', () => {
    render(
        <VisionReview
            report={{
                ...report,
                tracking: {
                    ...report.tracking!,
                    complete: false,
                    issues: ['Chevauchement ambigu.'],
                },
            }}
        />,
    );
    expect(screen.getByText(/Le comptage reste à vérifier. Chevauchement ambigu/)).toBeTruthy();
});

it('charge la capture de la ligne demandée pour relire les caractères', async () => {
    const image = 'data:image/png;base64,iVBORw0KGgo=';
    const fetcher = vi.fn(
        async (_url: RequestInfo | URL) => new Response(JSON.stringify({ image_data_url: image })),
    );
    vi.stubGlobal('fetch', fetcher);
    const pending: VisionReport = {
        ...report,
        capture_ids: ['scan'],
        tracking: {
            ...report.tracking!,
            pending: 1,
            tracks: [{ ...report.tracking!.tracks[0], catalogue: null, issues: ['Nom à relire.'] }],
        },
    };
    render(<VisionReview report={pending} api="http://127.0.0.1:8000" />);
    fireEvent.click(screen.getByRole('button', { name: 'Voir la capture' }));
    const preview = await screen.findByRole('img', {
        name: 'Capture de la carte à relire, page 1',
    });
    expect(preview.getAttribute('src')).toBe(image);
    expect(String(fetcher.mock.calls[0][0])).toContain('/vision-scan/scan/rows/1');
});
