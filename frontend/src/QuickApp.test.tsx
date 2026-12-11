// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import App from './App';
import Diagnostics from './Diagnostics';
import fixture from '../../data/fixtures/workspace-api.synthetic.json';
import { scanClub, prepareSbc } from './lib/club-scan';
import { fillSbc, type PreparedSbc } from './lib/sbc-fill';
import { updateProtection } from './lib/sbc-api';
import { scanVision } from './lib/vision-scan';

vi.mock('./lib/club-scan', () => ({ scanClub: vi.fn(), prepareSbc: vi.fn() }));
vi.mock('./lib/vision-scan', () => ({ scanVision: vi.fn() }));
vi.mock('./lib/sbc-fill', () => ({ fillSbc: vi.fn() }));
vi.mock('./lib/sbc-api', async (original) => ({
    ...(await original<typeof import('./lib/sbc-api')>()),
    updateProtection: vi.fn(),
}));
vi.mock('./lib/platform', async (original) => ({
    ...(await original<typeof import('./lib/platform')>()),
    loadApiUrl: vi.fn(async () => 'http://127.0.0.1:8000'),
    authorizeApi: vi.fn(async () => {}),
    saveApiUrl: vi.fn(async () => {}),
}));
beforeEach(() => {
    localStorage.clear();
    vi.mocked(scanVision).mockReset();
    vi.mocked(scanClub)
        .mockReset()
        .mockResolvedValue({ capture_id: 'synthetic-scan', pages: [], complete: true });
    vi.mocked(prepareSbc)
        .mockReset()
        .mockResolvedValue({
            ...fixture.proposal,
            context: {},
            board: {},
        } as unknown as PreparedSbc);
    vi.mocked(fillSbc).mockReset().mockResolvedValue(3);
    vi.mocked(updateProtection)
        .mockReset()
        .mockResolvedValue({ ...fixture.workspace, mode: 'local' } as Awaited<
            ReturnType<typeof updateProtection>
        >);
    vi.stubGlobal(
        'fetch',
        vi.fn(
            async (url: string, options?: RequestInit) =>
                new Response(
                    JSON.stringify(
                        url.endsWith('/health')
                            ? { status: 'ok', version: '0.1.0', model_loaded: true }
                            : url.endsWith('/capabilities')
                              ? { perception: true, ocr: true }
                              : url.endsWith('/workspace')
                                ? { ...fixture.workspace, mode: 'local' }
                                : {
                                      observed: 20,
                                      identified: 10,
                                      pending: 10,
                                      loans: 2,
                                      active_squad: 3,
                                      protected: 1,
                                      protection_policy: 'active_squad',
                                      categories: { prêts: 2, TOTW: 4, Héros: 1, or: 13 },
                                      cards: [
                                          {
                                              reading: {
                                                  element_id: 'p1',
                                                  name: 'Jo Démo',
                                                  rating: 75,
                                              },
                                              candidate_ids: [1],
                                              loan: false,
                                          },
                                      ],
                                      complete: true,
                                      expected_revision: fixture.workspace.revision,
                                      inventory_updated: options?.body
                                          ? JSON.parse(String(options.body)).confirmed
                                          : false,
                                  },
                    ),
                ),
        ),
    );
});

it('le choix vision ne lance pas le scan HTML et présente les preuves séparément', async () => {
    vi.mocked(scanVision).mockResolvedValue({
        source: 'vision',
        captures: 12,
        readings: 18,
        identified: 10,
        uncertain: 4,
        complete: true,
        inventory_updated: false,
        cards: [
            {
                element_id: 'a',
                reading: { capture_id: '1', name: 'Alex Exemple', rating: 83 },
                issues: [],
                candidate_ids: [1],
            },
            {
                element_id: 'b',
                reading: { capture_id: '2', name: 'Sam Démo', rating: 75 },
                issues: ['Statistiques à relire.'],
                candidate_ids: [],
            },
        ],
    });
    render(<App />);
    const scan = await screen.findByRole('button', { name: 'Scanner mon club' });
    await vi.waitFor(() => expect((scan as HTMLButtonElement).disabled).toBe(false));
    fireEvent.change(screen.getByLabelText('Mode de scan'), { target: { value: 'vision' } });
    fireEvent.click(scan);
    await screen.findByText('Analyse terminée. Inventaire SBC conservé.');
    expect(screen.getByRole('region', { name: 'Bilan du scan du club' })).toBeTruthy();
    expect(screen.getByText('Voir les cartes lues')).toBeTruthy();
    expect(screen.getByText('18 lectures OCR · nombre de cartes non vérifié').tagName).toBe('LI');
    expect(screen.getByText('10 lectures OCR avec une version identifiée').tagName).toBe('LI');
    expect(screen.getByText(/Alex Exemple · 83/).tagName).toBe('LI');
    expect(screen.getByText(/Sam Démo · 75 · à identifier · stats à relire/).tagName).toBe('LI');
    expect(scanClub).not.toHaveBeenCalled();
    expect(vi.mocked(fetch).mock.calls.some(([u]) => String(u).endsWith('/club-scan'))).toBe(false);
    expect(fillSbc).not.toHaveBeenCalled();
    expect(screen.getByText(/Dernière analyse le/).textContent).toContain('Vision + OCR');
});
afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
    window.history.replaceState(null, '', '/');
});

it('affiche les deux actions principales sans les réglages ni les limites de prix', async () => {
    render(<App />);
    expect(await screen.findByRole('button', { name: 'Scanner mon club' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Compléter ce SBC' })).toBeTruthy();
    expect(document.querySelectorAll('.quick-actions button')).toHaveLength(2);
    expect(screen.queryByText('Options', { exact: true })).toBeNull();
    expect(screen.queryByLabelText('Budget d’achat')).toBeNull();
    expect(screen.queryByLabelText('Valeur maximale par carte')).toBeNull();
    expect(fetch).not.toHaveBeenCalled();
    expect(screen.queryByRole('button', { name: 'Envoyer à l’API' })).toBeNull();
    expect(screen.queryByText(/Dernière analyse le/)).toBeNull();
});

it('un clic scanne puis enregistre le club identifié sous protection sans toucher à EA', async () => {
    const app = render(<App />);
    const scan = await screen.findByRole('button', { name: 'Scanner mon club' });
    await vi.waitFor(() => expect((scan as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(scan);
    await screen.findByText('Inventaire du club actualisé.');
    expect(screen.getByRole('region', { name: 'Bilan du scan du club' })).toBeTruthy();
    expect(screen.getByText('Voir les cartes lues')).toBeTruthy();
    expect(screen.getByText('Jo Démo · 75').tagName).toBe('LI');
    const calls = vi.mocked(fetch).mock.calls.filter(([u]) => String(u).endsWith('/club-scan'));
    expect(calls).toHaveLength(2);
    expect(JSON.parse(String(calls[0][1]?.body)).confirmed).toBe(false);
    expect(JSON.parse(String(calls[1][1]?.body)).confirmed).toBe(true);
    expect(JSON.parse(String(calls[1][1]?.body)).protection_policy).toBe('active_squad');
    for (const label of [
        '20 cartes observées',
        '8 cartes sans correspondance unique',
        'Cartes protégées dans l’inventaire (1)',
        '3 cartes repérées dans ton équipe active',
        '2 prêts',
        '4 TOTW',
        '1 Héros',
        '13 or',
    ]) {
        expect(screen.getByText(label).tagName).toBe('LI');
    }
    expect(screen.queryByRole('button', { name: /Autoriser mes cartes/ })).toBeNull();
    expect(prepareSbc).not.toHaveBeenCalled();
    const analysis = screen.getByText(/Dernière analyse le/);
    expect(analysis.textContent).toContain('HTML');
    const date = analysis.querySelector('time')?.dateTime;
    expect(date).toBeTruthy();
    expect(analysis.nextElementSibling?.contains(scan)).toBe(true);
    await vi.waitFor(() => expect(localStorage.getItem('lastClubAnalysis')).not.toBeNull());
    app.unmount();
    render(<App />);
    const restored = await screen.findByText(/Dernière analyse le/);
    expect(restored.querySelector('time')?.dateTime).toBe(date);
});

it('récupère la date d’un ancien scan quand seul le journal est disponible', async () => {
    const date = '2026-12-11T18:46:23.000Z';
    localStorage.setItem(
        'activityLog',
        JSON.stringify([
            { time: Date.parse(date), message: 'Scan vision · 229 lectures · 193 identifiées' },
            { time: Date.parse(date) + 60_000, message: 'Placement dans EA · 11 joueurs placés' },
        ]),
    );
    render(<App />);
    const label = await screen.findByText(/Dernière analyse le/);
    expect(label.querySelector('time')?.dateTime).toBe(date);
    expect(label.textContent).toContain('Vision + OCR');
    expect(fetch).not.toHaveBeenCalled();
});

it('raccorde la préparation au placement sans bouton de soumission', async () => {
    render(<App />);
    const button = await screen.findByRole('button', { name: 'Compléter ce SBC' });
    await vi.waitFor(() => expect((button as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(button);
    await vi.waitFor(() =>
        expect(screen.getByRole('status').textContent).toMatch(/3 joueurs placés/),
    );
    expect(prepareSbc).toHaveBeenCalled();
    expect(fillSbc).toHaveBeenCalledOnce();
    expect(screen.queryByRole('button', { name: /valider|submit|exchange/i })).toBeNull();
    expect(screen.queryByText('Composition proposée')).toBeNull();
    expect(screen.queryByRole('button', { name: 'Voir la composition' })).toBeNull();
    expect(scanClub).not.toHaveBeenCalled();
});

it('garde le journal du résultat et des erreurs à la réouverture', async () => {
    vi.mocked(fillSbc).mockRejectedValue(new Error('Carte introuvable pendant le placement.'));
    const app = render(<App />);
    const button = screen.getByRole('button', { name: 'Compléter ce SBC' });
    await vi.waitFor(() => expect((button as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(button);
    await vi.waitFor(() =>
        expect(localStorage.getItem('activityLog')).toContain('Carte introuvable'),
    );
    app.unmount();
    window.history.replaceState(null, '', '#connection-title');
    render(<Diagnostics />);
    await vi.waitFor(() => {
        const journal = screen.getByLabelText('Journal d’activité').textContent;
        expect(journal).toContain('1 du club · 2 achats');
        expect(journal).toContain('Arrêt · Carte introuvable');
    });
});

it('ne présente jamais un calcul impossible comme une proposition prête', async () => {
    vi.mocked(prepareSbc).mockResolvedValue({
        ...fixture.proposal,
        context: {},
        board: {},
        report: { ...fixture.proposal.report, solution: { status: 'infeasible', assignments: [] } },
    } as unknown as PreparedSbc);
    render(<App />);
    const button = await screen.findByRole('button', { name: 'Compléter ce SBC' });
    await vi.waitFor(() => expect((button as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(button);
    await screen.findByText(/Aucune équipe trouvée dans le catalogue actuel/);
    expect(screen.queryByRole('heading', { name: /composition/i })).toBeNull();
    expect(screen.queryByText(/Prix inconnu/)).toBeNull();
    expect(screen.queryByText(/Proposition prête/)).toBeNull();
    expect(screen.queryByRole('button', { name: 'Voir la composition' })).toBeNull();
    expect(fillSbc).not.toHaveBeenCalled();
});

it.each(['infeasible', 'optimal'])(
    'explique les protections avec un calcul %s sans les lever automatiquement',
    async (status) => {
        vi.mocked(prepareSbc).mockResolvedValue({
            ...fixture.proposal,
            report: {
                ...fixture.proposal.report,
                solution: { ...fixture.proposal.report.solution, status },
            },
        } as unknown as PreparedSbc);
        vi.mocked(fetch).mockImplementation(
            async (url) =>
                new Response(
                    JSON.stringify(
                        String(url).endsWith('/health')
                            ? { status: 'ok', version: '0.1.0', model_loaded: true }
                            : String(url).endsWith('/capabilities')
                              ? { perception: true, ocr: true }
                              : {
                                    ...fixture.workspace,
                                    mode: 'local',
                                    items: fixture.workspace.items.map((c) => ({
                                        ...c,
                                        protected: true,
                                    })),
                                },
                    ),
                ),
        );
        render(<App />);
        const button = await screen.findByRole('button', { name: 'Compléter ce SBC' });
        await vi.waitFor(() => expect((button as HTMLButtonElement).disabled).toBe(false));
        fireEvent.click(button);
        await screen.findByText(
            status === 'optimal'
                ? /bien enregistrées mais protégées/
                : /Tes 3 cartes sont protégées/,
        );
        expect(screen.queryByRole('button', { name: /Autoriser mes cartes/ })).toBeNull();
        expect(updateProtection).not.toHaveBeenCalled();
        expect(fillSbc).not.toHaveBeenCalled();
        expect(screen.queryByText(/Prix inconnu/)).toBeNull();
    },
);

it('conserve la proposition si un achat ou une vérification manuelle bloque le placement', async () => {
    vi.mocked(fillSbc).mockRejectedValue(new Error('À acheter manuellement : Exemple.'));
    render(<App />);
    const button = await screen.findByRole('button', { name: 'Compléter ce SBC' });
    await vi.waitFor(() => expect((button as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(button);
    await screen.findByText('À acheter manuellement : Exemple.');
    expect(screen.getByText('Composition proposée')).toBeTruthy();
    expect(screen.queryByText(/joueurs placés/)).toBeNull();
    expect(screen.queryByRole('button', { name: 'Voir la composition' })).toBeNull();
    expect(screen.getByText(/Eli Test.*à acheter/)).toBeTruthy();
    expect(prepareSbc).toHaveBeenCalledOnce();
    expect(fillSbc).toHaveBeenCalledOnce();
});
