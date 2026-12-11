// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import App from './App';
import fixture from '../../data/fixtures/workspace-api.synthetic.json';
import { scanClub } from './lib/club-scan';
import { prepareVisionSbc as prepareSbc } from './lib/sbc-vision';
import { fillSbc, type PreparedSbc } from './lib/sbc-fill';
import { updateProtection } from './lib/sbc-api';
import { scanVision } from './lib/vision-scan';

vi.mock('./lib/club-scan', () => ({ scanClub: vi.fn() }));
vi.mock('./lib/sbc-vision', () => ({ prepareVisionSbc: vi.fn() }));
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
    sessionStorage.clear();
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
            board: {
                title: 'SBC de test',
                requirements: '',
                positions: fixture.proposal.report.challenge.positions,
                slot_indices: [0, 1, 2],
            },
            placement: { cards: fixture.proposal.report.solution.assignments, issues: [] },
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
                                      protected: 3,
                                      protection_policy: 'active_squad',
                                      categories: { prêts: 2, TOTW: 4, Héros: 1, or: 13 },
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
    });
    render(<App />);
    const scan = await screen.findByRole('button', { name: 'Scanner mon club' });
    await vi.waitFor(() => expect((scan as HTMLButtonElement).disabled).toBe(false));
    fireEvent.change(screen.getByLabelText('Mode de scan'), { target: { value: 'vision' } });
    fireEvent.click(scan);
    await screen.findByText(/18 lectures OCR uniques sauvegardées/);
    expect(screen.getByText(/Source : captures uniquement, sans lecture HTML/)).toBeTruthy();
    expect(scanClub).not.toHaveBeenCalled();
    expect(
        vi
            .mocked(fetch)
            .mock.calls.some(([u, o]) => String(u).endsWith('/club-scan') && o?.method === 'POST'),
    ).toBe(false);
    expect(fillSbc).not.toHaveBeenCalled();
});
afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
});

it('affiche seulement les deux actions principales, avec les réglages repliés', async () => {
    render(<App />);
    expect(await screen.findByRole('button', { name: 'Scanner mon club' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Calculer la composition' })).toBeTruthy();
    expect(document.querySelectorAll('.quick-actions button')).toHaveLength(2);
    expect((document.querySelector('.quick-options') as HTMLDetailsElement).open).toBe(false);
    await screen.findByLabelText('Inventaire enregistré');
    expect(
        vi
            .mocked(fetch)
            .mock.calls.every(([u]) =>
                /health|capabilities|workspace|club-scan|vision-scan/.test(String(u)),
            ),
    ).toBe(true);
    expect(screen.queryByRole('button', { name: 'Envoyer à l’API' })).toBeNull();
});

it('un clic scanne puis enregistre le club identifié sous protection sans toucher à EA', async () => {
    render(<App />);
    const scan = await screen.findByRole('button', { name: 'Scanner mon club' });
    await vi.waitFor(() => expect((scan as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(scan);
    await screen.findByText(
        'Observations : 20 · Exemplaires enregistrés : 10 · Prêts exclus : 2 · Exemplaires protégés : 3.',
    );
    const calls = vi
        .mocked(fetch)
        .mock.calls.filter(([u, o]) => String(u).endsWith('/club-scan') && o?.method === 'POST');
    expect(calls).toHaveLength(2);
    expect(JSON.parse(String(calls[0][1]?.body)).confirmed).toBe(false);
    expect(JSON.parse(String(calls[1][1]?.body)).confirmed).toBe(true);
    expect(JSON.parse(String(calls[1][1]?.body)).protection_policy).toBe('active_squad');
    for (const summary of ['2 prêts', '4 TOTW', '1 Héros', '13 or'])
        expect(screen.getByText(summary)).toBeTruthy();
    expect(screen.queryByRole('button', { name: /Autoriser mes cartes/ })).toBeNull();
    expect(prepareSbc).not.toHaveBeenCalled();
});

it('attend la confirmation après calcul et affiche le terrain avant le placement', async () => {
    render(<App />);
    const button = await screen.findByRole('button', { name: 'Calculer la composition' });
    await vi.waitFor(() => expect((button as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(button);
    await screen.findByText('Composition proposée');
    expect(prepareSbc).toHaveBeenCalled();
    expect(fillSbc).not.toHaveBeenCalled();
    expect(screen.getByRole('region', { name: 'Aperçu de l’équipe du rapport' })).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Placer cette équipe' }));
    await screen.findByText(/3 joueurs placés/);
    expect(fillSbc).toHaveBeenCalledOnce();
    expect(screen.queryByRole('button', { name: /valider|submit|exchange/i })).toBeNull();
    expect(scanClub).not.toHaveBeenCalled();
});

it('ne présente jamais un calcul impossible comme une proposition prête', async () => {
    vi.mocked(prepareSbc).mockResolvedValue({
        ...fixture.proposal,
        context: {},
        board: {},
        report: { ...fixture.proposal.report, solution: { status: 'infeasible', assignments: [] } },
    } as unknown as PreparedSbc);
    render(<App />);
    const button = await screen.findByRole('button', { name: 'Calculer la composition' });
    await vi.waitFor(() => expect((button as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(button);
    await screen.findByText('Aucune composition disponible');
    expect(screen.getByText(/Aucune équipe trouvée dans le catalogue actuel/)).toBeTruthy();
    expect(screen.queryByText(/Prix inconnu/)).toBeNull();
    expect(screen.queryByText(/Proposition prête/)).toBeNull();
    expect(fillSbc).not.toHaveBeenCalled();
});

it.each(['infeasible', 'optimal'])(
    'explique les protections avec un calcul %s sans les lever automatiquement',
    async (status) => {
        vi.mocked(prepareSbc).mockResolvedValue({
            ...fixture.proposal,
            board: { title: 'SBC de test' },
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
        const button = await screen.findByRole('button', { name: 'Calculer la composition' });
        await vi.waitFor(() => expect((button as HTMLButtonElement).disabled).toBe(false));
        fireEvent.click(button);
        await screen.findByText(
            status === 'optimal'
                ? /bien enregistrées mais protégées/
                : /Tes 3 cartes sont protégées/,
        );
        expect(
            screen.getByRole('button', { name: /Autoriser mes cartes de base sous/ }),
        ).toBeTruthy();
        expect(updateProtection).not.toHaveBeenCalled();
        expect(fillSbc).not.toHaveBeenCalled();
        expect(screen.queryByText(/Prix inconnu/)).toBeNull();
    },
);

it('autorise explicitement les cartes de base protégées sous le plafond sur une action explicite', async () => {
    const items = fixture.workspace.items.map((c) => ({ ...c, chemistry_kind: 'standard' }));
    items[2].value = 500;
    items[2].protected = true;
    items.push({ ...items[0], key: 'club:unsupported', chemistry_kind: 'unsupported' });
    items.push({ ...items[0], key: 'club:expensive', value: 1001 });
    vi.mocked(fetch).mockImplementation(
        async (url) =>
            new Response(
                JSON.stringify(
                    String(url).endsWith('/health')
                        ? { status: 'ok', version: '0.1.0', model_loaded: true }
                        : String(url).endsWith('/capabilities')
                          ? { perception: true, ocr: true }
                          : { ...fixture.workspace, mode: 'local', items },
                ),
            ),
    );
    render(<App />);
    expect(updateProtection).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText('Options', { exact: true }));
    const button = screen.getByRole('button', {
        name: 'Autoriser les cartes de base sous ce plafond',
    });
    await vi.waitFor(() => expect((button as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(button);
    await screen.findByText(/cartes de base sous .* autorisées/);
    const eligible = items.filter(
        (c) => c.protected && c.chemistry_kind === 'standard' && c.value != null && c.value <= 1000,
    );
    expect(eligible.length).toBeGreaterThan(0);
    expect(eligible.some((c) => c.is_rare)).toBe(true);
    expect(vi.mocked(updateProtection).mock.calls.map((c) => c[2])).toEqual(
        eligible.map((c) => c.key),
    );
    expect(vi.mocked(updateProtection).mock.calls.every((c) => c[3] === false)).toBe(true);
    expect(scanClub).not.toHaveBeenCalled();
    expect(prepareSbc).not.toHaveBeenCalled();
    expect(fillSbc).not.toHaveBeenCalled();
});

it('conserve la proposition si un achat ou une vérification manuelle bloque le placement', async () => {
    vi.mocked(fillSbc).mockRejectedValue(new Error('À acheter manuellement : Exemple.'));
    render(<App />);
    const button = await screen.findByRole('button', { name: 'Calculer la composition' });
    await vi.waitFor(() => expect((button as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(button);
    fireEvent.click(await screen.findByRole('button', { name: 'Placer cette équipe' }));
    await screen.findByText('À acheter manuellement : Exemple.');
    expect(
        (screen.getByRole('button', { name: 'Proposition utilisée' }) as HTMLButtonElement)
            .disabled,
    ).toBe(true);
    expect(screen.queryByText(/joueurs placés/)).toBeNull();
});

it('enchaîne autorisation explicite, nouveau calcul et placement avec la nouvelle révision', async () => {
    let workspace = {
        ...fixture.workspace,
        mode: 'local',
        items: fixture.workspace.items.map((c) => ({
            ...c,
            chemistry_kind: 'standard',
            protected: true,
        })),
    };
    vi.mocked(fetch).mockImplementation(
        async (url) =>
            new Response(
                JSON.stringify(
                    String(url).endsWith('/health')
                        ? { status: 'ok', version: '0.1.0', model_loaded: true }
                        : String(url).endsWith('/capabilities')
                          ? { perception: true, ocr: true }
                          : workspace,
                ),
            ),
    );
    vi.mocked(updateProtection).mockImplementation(async (_, __, key) => {
        workspace = {
            ...workspace,
            revision: 'b'.repeat(64),
            items: workspace.items.map((c) => (c.key === key ? { ...c, protected: false } : c)),
        };
        return workspace as Awaited<ReturnType<typeof updateProtection>>;
    });
    render(<App />);
    const button = await screen.findByRole('button', { name: 'Calculer la composition' });
    await vi.waitFor(() => expect((button as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(button);
    const authorization = await screen.findByRole('button', {
        name: /Autoriser mes cartes de base .* et recalculer/,
    });
    expect(fillSbc).not.toHaveBeenCalled();
    fireEvent.click(authorization);
    await vi.waitFor(() => expect(prepareSbc).toHaveBeenCalledTimes(2));
    expect(fillSbc).not.toHaveBeenCalled();
    fireEvent.click(await screen.findByRole('button', { name: 'Placer cette équipe' }));
    await screen.findByText(/3 joueurs placés/);
    expect(prepareSbc).toHaveBeenCalledTimes(2);
    expect(vi.mocked(prepareSbc).mock.calls[1][1].revision).toBe('b'.repeat(64));
    expect(fillSbc).toHaveBeenCalledOnce();
    expect(scanClub).not.toHaveBeenCalled();
});

it('refuse un serveur sans capacité de simulation avant tout relevé ou changement du club', async () => {
    vi.stubGlobal('chrome', {
        runtime: { id: 'test-extension' },
        storage: { local: { get: vi.fn(async () => ({})), set: vi.fn(async () => {}) } },
    });
    render(<App />);
    const env = await screen.findByLabelText('Environnement');
    await vi.waitFor(() => expect((env as HTMLSelectElement).disabled).toBe(false));
    fireEvent.change(env, { target: { value: 'simulator' } });
    fireEvent.click(screen.getByRole('button', { name: 'Scanner mon club' }));
    await screen.findByText(/ne correspond pas à l’environnement choisi/);
    expect(vi.mocked(fetch).mock.calls.some(([u]) => String(u).includes('8027'))).toBe(true);
    expect(
        vi
            .mocked(fetch)
            .mock.calls.filter(([u]) => String(u).includes('8027'))
            .every(([u]) => /health|capabilities/.test(String(u))),
    ).toBe(true);
    expect(scanClub).not.toHaveBeenCalled();
    expect(fillSbc).not.toHaveBeenCalled();
});

it('retire le bouton de placement si le budget change après affichage de la proposition', async () => {
    render(<App />);
    const calculate = await screen.findByRole('button', { name: 'Calculer la composition' });
    await vi.waitFor(() => expect((calculate as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(calculate);
    await screen.findByRole('button', { name: 'Placer cette équipe' });
    fireEvent.click(screen.getByText('Options', { exact: true }));
    fireEvent.change(screen.getByLabelText('Budget d’achat'), { target: { value: '200' } });
    expect(screen.queryByRole('button', { name: 'Placer cette équipe' })).toBeNull();
    expect(fillSbc).not.toHaveBeenCalled();
});
