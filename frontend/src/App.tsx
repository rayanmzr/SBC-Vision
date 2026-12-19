import { useEffect, useRef, useState } from 'react';
import ClubScanSummary, { type ClubScanResult, type HtmlScanReport } from './ClubScanSummary';
import { StadiumBrand } from './design-a1/StadiumKit';
import { requestJson, checkConnection } from './lib/api';
import { loadApiUrl, authorizeApi, DEFAULT_API_URL, normalizeApiUrl } from './lib/platform';
import { clearSessionApiKey } from './lib/api-key';
import { scanClub, prepareSbc, type ClubScan } from './lib/club-scan';
import { loadWorkspace } from './lib/sbc-api';
import { credits, type SolverReport } from './lib/sbc-report';
import { fillSbc } from './lib/sbc-fill';
import { scanVision } from './lib/vision-scan';
import { readLastClubAnalysis, recordActivity, type ClubAnalysis } from './lib/activity-log';

const analysisDate = new Intl.DateTimeFormat('fr-FR', { dateStyle: 'long', timeStyle: 'short' });
const olderThanDay = (observed: string, reference: string) =>
    Date.parse(reference) - Date.parse(observed) > 24 * 60 * 60 * 1000;
export default function App() {
    const [api, setApi] = useState(DEFAULT_API_URL);
    const [busy, setBusy] = useState(false),
        [message, setMessage] = useState('Ouvre ton club ou un SBC dans la Web App EA.');
    const [scan, setScan] = useState<ClubScanResult | null>(null);
    const [scanMode, setScanMode] = useState<'vision' | 'html'>('html');
    const [proposal, setProposal] = useState<SolverReport | null>(null);
    const [lastAnalysis, setLastAnalysis] = useState<ClubAnalysis | null>(null);
    const [ready, setReady] = useState(false);
    const current = useRef<AbortController | null>(null);
    useEffect(() => {
        loadApiUrl()
            .then(setApi)
            .catch(() => {})
            .finally(() => setReady(true));
        readLastClubAnalysis()
            .then((saved) => setLastAnalysis((latest) => latest ?? saved))
            .catch(() => {});
        return () => {
            current.current?.abort();
            clearSessionApiKey();
        };
    }, []);

    function log(message: string) {
        void recordActivity(message).catch(() => {});
    }

    async function saveAnalysis(message: string, complete: boolean) {
        const analysis = { time: Date.now(), mode: scanMode, complete };
        setLastAnalysis(analysis);
        await recordActivity(message, analysis).catch(() => {});
    }

    async function run(action: 'scan' | 'sbc') {
        if (current.current) return;
        const controller = new AbortController();
        current.current = controller;
        setBusy(true);
        setProposal(null);
        setMessage('Connexion…');
        log(
            action === 'scan'
                ? `Début du scan · ${scanMode === 'vision' ? 'vision + OCR' : 'HTML'}`
                : 'Début du SBC · limites automatiques',
        );
        try {
            const base = normalizeApiUrl(api);
            await authorizeApi(base);
            await checkConnection(base, controller.signal, () => {
                setMessage('Démarrage du serveur local…');
                log('Démarrage du serveur local');
            });
            const workspace = await loadWorkspace(base, controller.signal);
            if (workspace.mode !== 'local')
                throw new Error('Les actions EA nécessitent un inventaire local réel.');
            const available = workspace.items.filter((c) => !c.protected);
            const estimated = available.filter((c) => c.value != null);
            const oldEstimates = estimated.filter((c) =>
                olderThanDay(c.observed_at, workspace.price_reference_at),
            ).length;
            log(
                `Club · ${workspace.items.length} identifiées · ${workspace.items.length - available.length} protégées · ${available.length - estimated.length} sans prix · ${oldEstimates} avec estimation ancienne`,
            );
            if (action === 'scan') {
                setScan(null);
                if (scanMode === 'vision') {
                    const report = await scanVision(base, controller.signal, setMessage);
                    setScan({ mode: 'vision', report });
                    setMessage(
                        report.complete
                            ? 'Analyse terminée. Inventaire SBC conservé.'
                            : 'Analyse partielle. Inventaire SBC conservé.',
                    );
                    await saveAnalysis(
                        `Scan vision · ${report.readings} lectures · ${report.identified} identifiées`,
                        report.complete,
                    );
                    return;
                }
                const observation: ClubScan = await scanClub(
                    base,
                    controller.signal,
                    setMessage,
                    100,
                );
                const body = {
                    ...observation,
                    expected_revision: workspace.revision,
                    confirmed: false,
                    protection_policy: 'active_squad',
                };
                let report = (await requestJson(
                    base,
                    '/api/v1/sbc/club-scan',
                    {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify(body),
                    },
                    controller.signal,
                    15000,
                )) as HtmlScanReport;
                if (report.complete && report.identified) {
                    // Seule l'identification locale est automatique, jamais un échange EA.
                    report = (await requestJson(
                        base,
                        '/api/v1/sbc/club-scan',
                        {
                            method: 'POST',
                            headers: { 'Content-Type': 'application/json' },
                            body: JSON.stringify({
                                ...body,
                                expected_revision: report.expected_revision,
                                confirmed: true,
                            }),
                        },
                        controller.signal,
                        15000,
                    )) as HtmlScanReport;
                }
                setScan({ mode: 'html', report });
                await saveAnalysis(
                    `Scan du club · ${report.observed} observées · ${report.identified} identifiées · ${report.pending} à vérifier · inventaire ${report.inventory_updated ? 'actualisé' : 'conservé'}`,
                    report.complete,
                );
                setMessage(
                    report.inventory_updated
                        ? 'Inventaire du club actualisé.'
                        : 'Observations sauvegardées. Inventaire SBC conservé.',
                );
            } else {
                const result = await prepareSbc(base, workspace, controller.signal, setMessage);
                const { solution, selected_candidates: selected } = result.report;
                const solved = solution.status === 'optimal' || solution.status === 'feasible';
                log(
                    solved
                        ? `Composition · ${selected.filter((c) => c.owned).length} du club · ${selected.filter((c) => !c.owned).length} achats · ${credits(solution.purchase_cost)} à dépenser`
                        : solution.status === 'infeasible'
                          ? 'Calcul terminé · aucune composition avec les cartes disponibles'
                          : 'Calcul arrêté · délai dépassé ou résultat indéterminé',
                );
                if (solved) {
                    setProposal(result.report);
                    if (workspace.items.length && workspace.items.every((c) => c.protected)) {
                        setMessage(
                            workspace.protection_policy === 'active_squad'
                                ? 'Les cartes identifiées appartiennent à ton équipe active et restent protégées. Les achats proposés sont manuels.'
                                : `Tes ${workspace.items.length} cartes sont bien enregistrées mais protégées. Tu peux vérifier leurs protections dans les options de l’extension. Les achats proposés sont manuels.`,
                        );
                        return;
                    }
                    const count = await fillSbc(base, result, controller.signal, setMessage);
                    setProposal(null);
                    log(`Placement dans EA · ${count} joueurs placés`);
                    setMessage(
                        `${count} joueurs placés. Vérifie les conditions dans EA ; la validation reste manuelle.`,
                    );
                    return;
                }
                setMessage(
                    solution.status === 'infeasible'
                        ? workspace.items.length && workspace.items.every((c) => c.protected)
                            ? `Tes ${workspace.items.length} cartes sont protégées. Aucune équipe trouvée dans le catalogue actuel.`
                            : 'Aucune équipe trouvée dans le catalogue actuel. Vérifie les protections et les prix disponibles.'
                        : 'Le calcul n’a pas trouvé de composition dans le temps imparti. Aucun joueur n’a été déplacé.',
                );
            }
        } catch (error) {
            const failure = controller.signal.aborted
                ? 'Opération arrêtée. Vérifie les cartes déjà placées dans EA.'
                : error instanceof Error
                  ? error.message
                  : 'Opération impossible.';
            setMessage(failure);
            log(`Arrêt · ${failure}`);
        } finally {
            current.current = null;
            setBusy(false);
        }
    }
    return (
        <main className="app-shell stadium-kit stadium-app quick-app">
            <header className="app-header stadium-header">
                <StadiumBrand />
            </header>
            <div className="app-page">
                <label>
                    Mode de scan{' '}
                    <select
                        aria-label="Mode de scan"
                        value={scanMode}
                        disabled={busy}
                        onChange={(e) => setScanMode(e.target.value as 'vision' | 'html')}
                    >
                        <option value="vision">Vision + OCR uniquement</option>
                        <option value="html">HTML rapide</option>
                    </select>
                </label>
                {scanMode === 'vision' && (
                    <p className="field-hint">
                        Démonstration par captures : lectures OCR et preuves séparées de
                        l’inventaire utilisé pour remplir les SBC.
                    </p>
                )}
                {lastAnalysis && (
                    <p className="field-hint last-club-analysis">
                        Dernière analyse le{' '}
                        <time dateTime={new Date(lastAnalysis.time).toISOString()}>
                            {analysisDate.format(lastAnalysis.time)}
                        </time>
                        {' · '}
                        {lastAnalysis.mode === 'vision' ? 'Vision + OCR' : 'HTML'}
                        {lastAnalysis.complete === false && ' · parcours partiel'}
                    </p>
                )}
                <div className="quick-actions">
                    <button
                        className="primary-button"
                        disabled={busy || !ready}
                        onClick={() => run('scan')}
                    >
                        Scanner mon club
                    </button>
                    <button
                        className="primary-button"
                        disabled={busy || !ready}
                        onClick={() => run('sbc')}
                    >
                        Compléter ce SBC
                    </button>
                </div>
                <p className="field-hint">La validation finale du SBC reste manuelle.</p>
                <p role="status" className="quick-status">
                    {message}
                </p>
                {busy && (
                    <button className="text-button" onClick={() => current.current?.abort()}>
                        Arrêter
                    </button>
                )}
                {scan && <ClubScanSummary result={scan} />}
                {proposal && (
                    <section className="panel">
                        <h3>Composition proposée</h3>
                        <p>
                            {proposal.solution.purchase_cost === 0 ? 'Club uniquement · ' : ''}
                            {proposal.selected_candidates.some(
                                (c) =>
                                    !c.owned &&
                                    olderThanDay(c.observed_at, proposal.price_reference_at),
                            )
                                ? 'Achats estimés (prix à vérifier)'
                                : 'Achats'}
                            {' : '}
                            {credits(proposal.solution.purchase_cost)} · Valeur des cartes utilisées
                            : {credits(proposal.solution.sacrifice_value)}
                            {proposal.selected_candidates.some(
                                (c) =>
                                    c.owned &&
                                    olderThanDay(c.observed_at, proposal.price_reference_at),
                            ) && ' (estimation sur le dernier prix connu)'}
                        </p>
                        <ul>
                            {(proposal.solution.assignments ?? []).map((a) => {
                                const c = proposal.selected_candidates.find(
                                    (c) => c.key === a.candidate_key,
                                );
                                return (
                                    <li key={a.slot}>
                                        {proposal.challenge.positions?.[a.slot] ?? 'Carte'} :{' '}
                                        {c?.name} {c?.rating} · {c?.owned ? 'club' : 'à acheter'}
                                        {c &&
                                            !c.owned &&
                                            olderThanDay(
                                                c.observed_at,
                                                proposal.price_reference_at,
                                            ) &&
                                            ' · dernier prix connu'}
                                    </li>
                                );
                            })}
                        </ul>
                    </section>
                )}
            </div>
        </main>
    );
}
