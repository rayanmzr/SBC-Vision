import { lazy, Suspense, useEffect, useRef, useState } from 'react';
import { StadiumBrand } from './design-a1/StadiumKit';
import { requestJson, checkConnection } from './lib/api';
import {
    loadApiUrl,
    loadSimulationSetting,
    saveSimulationSetting,
    saveApiUrl,
    authorizeApi,
    DEFAULT_API_URL,
    normalizeApiUrl,
} from './lib/platform';
import { setSessionApiKey, clearSessionApiKey } from './lib/api-key';
import { scanClub, type ClubScan } from './lib/club-scan';
import { prepareVisionSbc } from './lib/sbc-vision';
import { loadWorkspace, updateProtection, type Workspace } from './lib/sbc-api';
import { credits } from './lib/sbc-report';
import { fillSbc, type PreparedSbc } from './lib/sbc-fill';
import { loadProposal, saveProposal } from './lib/proposal-session';
import SbcProposal from './SbcProposal';
import VisionReview from './VisionReview';
import ClubScanSummary, { type HtmlScanReport as ScanReport } from './ClubScanSummary';
import { readLastClubAnalysis, recordActivity, type ClubAnalysis } from './lib/activity-log';
import {
    SIMULATOR_API,
    SIMULATOR_URL,
    requireActionApi,
    type ActionTarget,
} from './lib/action-target';
import { scanVision, type VisionReport } from './lib/vision-scan';

const Diagnostics = lazy(() => import('./Diagnostics'));
const analysisDate = new Intl.DateTimeFormat('fr-FR', {
    dateStyle: 'short',
    timeStyle: 'short',
});

export default function App() {
    const [api, setApi] = useState(DEFAULT_API_URL),
        [key, setKey] = useState('');
    const [budget, setBudget] = useState(5000),
        [cap, setCap] = useState(1000);
    const [target, setTarget] = useState<ActionTarget>('ea');
    const simulation = target === 'simulator';
    const [busy, setBusy] = useState(false),
        [message, setMessage] = useState('Ouvre ton club ou un SBC dans la Web App EA.');
    const [scan, setScan] = useState<ScanReport | null>(null);
    const [scanMode, setScanMode] = useState<'vision' | 'html'>('html');
    const [vision, setVision] = useState<VisionReport | null>(null);
    const [lastAnalysis, setLastAnalysis] = useState<ClubAnalysis | null>(null);
    const [authorization, setAuthorization] = useState(false);
    const [prepared, setPrepared] = useState<PreparedSbc | null>(null);
    const proposal = prepared?.report;
    const [placementStarted, setPlacementStarted] = useState(false);
    const [inventory, setInventory] = useState<Workspace | null>(null);
    const [tools, setTools] = useState(false),
        [ready, setReady] = useState(false);
    const current = useRef<AbortController | null>(null);
    const restoration = useRef(0);
    useEffect(() => {
        void readLastClubAnalysis()
            .then(setLastAnalysis)
            .catch(() => {});
        Promise.all([loadApiUrl(), loadSimulationSetting()])
            .then(([url, local]) => {
                setApi(url);
                if (local) {
                    setTarget('simulator');
                    setMessage('Ouvre le simulateur local sur ' + SIMULATOR_URL);
                }
            })
            .catch(() => {})
            .finally(() => setReady(true));
        return () => {
            current.current?.abort();
            clearSessionApiKey();
        };
    }, []);

    function log(message: string) {
        void recordActivity(message).catch(() => {});
    }

    function rememberScan(summary: string, complete: boolean) {
        const analysis = { time: Date.now(), mode: scanMode, complete };
        setLastAnalysis(analysis);
        void recordActivity(summary, analysis).catch(() => {});
    }

    const base = simulation ? SIMULATOR_API : api;
    useEffect(() => {
        if (!ready) return;
        const abort = new AbortController();
        const version = ++restoration.current;
        let mounted = true;
        setInventory(null);
        setPrepared(null);
        setPlacementStarted(false);
        async function restore() {
            try {
                const connection = await checkConnection(base, abort.signal);
                requireActionApi(base, target, connection.simulator === true);
                const workspace = await loadWorkspace(base, abort.signal);
                const saved = await loadProposal(base, target);
                const latest = await requestJson(
                    base,
                    '/api/v1/sbc/club-scan',
                    {},
                    abort.signal,
                    10000,
                )
                    .then((value) => value as { report?: ScanReport })
                    .catch(() => null);
                const visual = await requestJson(
                    base,
                    '/api/v1/sbc/vision-scan',
                    {},
                    abort.signal,
                    10000,
                )
                    .then((value) => {
                        const report = value as VisionReport;
                        return report.source === 'vision' ? report : null;
                    })
                    .catch(() => null);
                if (!mounted || version !== restoration.current || current.current) return;
                setVision(
                    visual &&
                        (!visual.inventory_updated ||
                            (workspace.inventory_source === 'vision' &&
                                workspace.inventory_scan_id === visual.capture_ids?.[0]))
                        ? visual
                        : null,
                );
                setInventory(workspace);
                setScan(workspace.inventory_source === 'vision' ? null : (latest?.report ?? null));
                if (saved?.prepared.vision && saved.prepared.revision === workspace.revision) {
                    setPrepared(saved.prepared);
                    setBudget(saved.budget);
                    setCap(saved.cap);
                    setMessage('Proposition retrouvée. Vérifie l’équipe avant de la placer.');
                } else if (saved) await saveProposal(base, target, null);
            } catch {
                // La connexion peut être configurée depuis Options ou lors de la prochaine action.
            }
        }
        void restore();
        return () => {
            mounted = false;
            abort.abort();
        };
    }, [ready, base, target]);

    function invalidateProposal() {
        restoration.current++;
        setPrepared(null);
        setPlacementStarted(false);
        void saveProposal(base, target, null).catch(() => {});
    }

    function chooseTarget(next: ActionTarget) {
        setTarget(next);
        setAuthorization(false);
        invalidateProposal();
        setScan(null);
        setVision(null);
        setMessage(
            next === 'simulator'
                ? 'Ouvre le simulateur local sur ' + SIMULATOR_URL
                : 'Ouvre ton club ou un SBC dans la Web App EA.',
        );
        void saveSimulationSetting(next === 'simulator').catch(() =>
            setMessage('Choix actif pour cette ouverture uniquement.'),
        );
    }

    async function run(action: 'scan' | 'sbc' | 'basics' | 'authorize-sbc' | 'place') {
        if (current.current) return;
        restoration.current++;
        const controller = new AbortController();
        current.current = controller;
        setBusy(true);
        const approved = action === 'place' ? prepared : null;
        if (action !== 'place') invalidateProposal();
        setMessage('Connexion…');
        try {
            const base = simulation ? SIMULATOR_API : normalizeApiUrl(api);
            await authorizeApi(base);
            if (!simulation) {
                setSessionApiKey(base, key);
                await saveApiUrl(base);
            }
            const connection = await checkConnection(base, controller.signal, () => {
                setMessage('Démarrage du serveur local…');
                log('Démarrage du serveur local');
            });
            requireActionApi(base, target, connection.simulator === true);
            let workspace = await loadWorkspace(base, controller.signal);
            if (workspace.mode !== (simulation ? 'demo' : 'local'))
                throw new Error(
                    simulation
                        ? 'Le simulateur nécessite un inventaire fictif.'
                        : 'Les actions EA nécessitent un inventaire local réel.',
                );
            setInventory(workspace);
            if (action === 'place') {
                if (!approved) throw new Error('Calcule une composition avant de la placer.');
                // Consommer la proposition avant le premier clic, y compris si le popup est fermé.
                await saveProposal(base, target, null);
                setPlacementStarted(true);
                const count = await fillSbc(base, approved, controller.signal, setMessage, target);
                log(`Placement visuel · ${count} cartes`);
                setMessage(
                    `${count} ${count === 1 ? 'joueur placé' : 'joueurs placés'}. Vérifie les conditions dans ${simulation ? 'le simulateur' : 'la Web App EA'} avant de valider.`,
                );
                return;
            }
            setAuthorization(
                workspace.protection_policy !== 'active_squad' &&
                    workspace.items.length > 0 &&
                    workspace.items.every((c) => c.protected),
            );
            if (action === 'basics' || action === 'authorize-sbc') {
                if (!Number.isSafeInteger(cap) || cap < 1)
                    throw new Error('Choisir un plafond entier positif.');
                const cards = workspace.items.filter(
                    (c) =>
                        c.protected &&
                        !workspace.active_squad_keys?.includes(c.key) &&
                        c.chemistry_kind === 'standard' &&
                        c.value != null &&
                        c.value <= cap,
                );
                // L'autorisation est explicite ; les cartes spéciales et les prix inconnus restent exclus.
                for (const [i, card] of cards.entries()) {
                    setMessage(`Autorisation des cartes de base : ${i + 1}/${cards.length}…`);
                    workspace = await updateProtection(
                        base,
                        workspace,
                        card.key,
                        false,
                        controller.signal,
                    );
                }
                setMessage(
                    `${cards.length} cartes de base sous ${credits(cap)} autorisées pour les prochains calculs.`,
                );
                if (cards.length) setAuthorization(false);
                if (action === 'basics') {
                    setInventory(workspace);
                    return;
                }
            }
            if (action === 'scan') {
                setVision(null);
                setScan(null);
                if (scanMode === 'vision') {
                    const report = await scanVision(
                        base,
                        controller.signal,
                        setMessage,
                        500,
                        target,
                    );
                    setVision(report);
                    rememberScan(
                        `Scan vision · ${report.readings} lectures · ${report.identified} identifiées`,
                        report.complete,
                    );
                    setAuthorization(false);
                    setMessage(
                        report.tracking
                            ? `Parcours visuel ${report.complete ? 'terminé' : 'partiel'} · ${report.captures} captures analysées.`
                            : `${report.readings} lectures OCR uniques sauvegardées · ${report.captures} captures · ${report.complete ? 'navigation terminée' : 'parcours partiel'}.`,
                    );
                    return;
                }
                const observation: ClubScan = await scanClub(
                    base,
                    controller.signal,
                    setMessage,
                    100,
                    undefined,
                    target,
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
                )) as ScanReport;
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
                    )) as ScanReport;
                }
                setScan(report);
                rememberScan(
                    `Scan du club · ${report.observed} observées · ${report.identified} identifiées`,
                    report.complete,
                );
                setInventory(await loadWorkspace(base, controller.signal));
                if (report.inventory_updated)
                    setAuthorization(
                        report.protection_policy !== 'active_squad' &&
                            (report.protected ?? report.identified) > 0,
                    );
                setMessage(
                    report.inventory_updated
                        ? `Observations : ${report.observed} · Exemplaires enregistrés : ${report.identified} · Prêts exclus : ${report.loans} · Exemplaires protégés : ${report.protected ?? 0}.`
                        : `${report.observed} observations sauvegardées ; le club confirmé est conservé.`,
                );
            } else {
                const result = await prepareVisionSbc(
                    base,
                    workspace,
                    budget,
                    cap,
                    controller.signal,
                    setMessage,
                    target,
                );
                setPrepared(result);
                log(`Calcul du SBC · ${result.report.solution.status}`);
                await saveProposal(base, target, { base, target, budget, cap, prepared: result });
                setInventory(workspace);
                if (['optimal', 'feasible'].includes(result.report.solution.status)) {
                    if (workspace.items.length && workspace.items.every((c) => c.protected)) {
                        setMessage(
                            workspace.protection_policy === 'active_squad'
                                ? 'Les cartes identifiées appartiennent à ton équipe active et restent protégées. Les achats proposés sont manuels.'
                                : `Tes ${workspace.items.length} cartes sont bien enregistrées mais protégées. Autorise tes cartes de base ci-dessous pour utiliser le club. La proposition affichée utilise uniquement le marché.`,
                        );
                        return;
                    }
                    setMessage(
                        result.placement?.issues.length
                            ? result.placement.issues.join(' ')
                            : 'Composition prête. Vérifie l’équipe proposée, puis clique sur « Placer cette équipe ».',
                    );
                    return;
                }
                setMessage(
                    result.report.solution.status === 'infeasible'
                        ? workspace.items.length && workspace.items.every((c) => c.protected)
                            ? `Tes ${workspace.items.length} cartes sont protégées : le calcul utilise seulement des achats. Aucune équipe trouvée dans le catalogue actuel avec ${credits(budget)} de budget et ${credits(cap)} par carte. Autorise tes cartes de base ci-dessous, ou ajuste les limites.`
                            : `Aucune équipe trouvée dans le catalogue actuel avec ${credits(budget)} de budget et ${credits(cap)} par carte. Vérifie les protections et les prix disponibles.`
                        : 'Le calcul n’a pas trouvé de composition dans le temps imparti. Aucun joueur n’a été déplacé.',
                );
            }
        } catch (error) {
            const failure = controller.signal.aborted
                ? 'Opération arrêtée. Vérifie l’état de la composition.'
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
    if (tools)
        return (
            <Suspense fallback={<p>Chargement…</p>}>
                <button className="text-button" onClick={() => setTools(false)}>
                    ← Retour
                </button>
                <Diagnostics target={target} />
            </Suspense>
        );
    return (
        <main className="app-shell stadium-kit stadium-app quick-app">
            <header className="app-header stadium-header">
                <StadiumBrand />
            </header>
            <div className="app-page">
                <label>
                    Environnement{' '}
                    <select
                        aria-label="Environnement"
                        value={target}
                        disabled={busy || !ready}
                        onChange={(e) => chooseTarget(e.target.value as ActionTarget)}
                    >
                        <option value="ea">Web App EA</option>
                        <option value="simulator">Simulateur local</option>
                    </select>
                </label>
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
                {inventory && (
                    <p className="quick-inventory" aria-label="Inventaire enregistré">
                        Club enregistré · {inventory.items.length} exemplaires ·{' '}
                        {inventory.items.filter((c) => c.protected).length} protégés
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
                        Calculer la composition
                    </button>
                </div>
                <p className="field-hint">
                    Ouvre le SBC souhaité, calcule la composition, puis confirme son placement.
                </p>
                <p role="status" className="quick-status">
                    {message}
                </p>
                {authorization && !busy && (
                    <button
                        className="primary-button authorize-button"
                        onClick={() => run(proposal ? 'authorize-sbc' : 'basics')}
                    >
                        Autoriser mes cartes de base sous {credits(cap)}
                        {proposal ? ' et recalculer' : ''}
                    </button>
                )}
                {busy && (
                    <button className="text-button" onClick={() => current.current?.abort()}>
                        Arrêter
                    </button>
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
                {scan && <ClubScanSummary result={{ mode: 'html', report: scan }} />}
                {vision && !vision.tracking && (
                    <ClubScanSummary result={{ mode: 'vision', report: vision }} />
                )}
                {vision && (
                    <p>
                        Source : captures uniquement, sans lecture HTML.{' '}
                        {vision.tracking
                            ? 'Les lectures sont regroupées par ligne et comparées au catalogue.'
                            : `${vision.identified} lectures rapprochées du catalogue. Preuves enregistrées ; l’inventaire SBC est conservé.`}
                    </p>
                )}
                {vision?.tracking && (
                    <VisionReview
                        report={vision}
                        api={base}
                        busy={busy}
                        onBusy={setBusy}
                        onSaved={async (report) => {
                            invalidateProposal();
                            setVision(report);
                            setScan(null);
                            const workspace = await loadWorkspace(
                                base,
                                new AbortController().signal,
                            );
                            setInventory(workspace);
                            setAuthorization(false);
                            setMessage(
                                `Inventaire visuel enregistré · ${workspace.items.length} cartes. Ouvre un SBC pour calculer la composition.`,
                            );
                        }}
                    />
                )}
                {prepared && (
                    <SbcProposal
                        prepared={prepared}
                        busy={busy}
                        placementStarted={placementStarted}
                        canPlace={Boolean(
                            !placementStarted &&
                            prepared.report.verification?.valid &&
                            prepared.placement &&
                            !prepared.placement.issues.length &&
                            prepared.placement.cards.length ===
                                prepared.report.solution.assignments?.length &&
                            prepared.placement.cards.length > 0,
                        )}
                        onPlace={() => run('place')}
                    />
                )}
                <details className="quick-options">
                    <summary>Options</summary>
                    {scan && (
                        <p>
                            {scan.loans} prêts exclus · {Math.max(0, scan.pending - scan.loans)}{' '}
                            versions absentes ou ambiguës dans le catalogue, exclues du calcul.{' '}
                            {scan.identified} cartes identifiées.{' '}
                            {scan.ocr_readable === 0
                                ? 'Aucune carte lue par OCR sur ce passage ; données HTML uniquement.'
                                : ''}
                        </p>
                    )}
                    <label>
                        Budget d’achat{' '}
                        <input
                            type="number"
                            min="0"
                            value={budget}
                            disabled={busy}
                            onChange={(e) => {
                                invalidateProposal();
                                setBudget(Number(e.target.value));
                            }}
                        />
                    </label>
                    <label>
                        Valeur maximale par carte{' '}
                        <input
                            type="number"
                            min="1"
                            value={cap}
                            disabled={busy}
                            onChange={(e) => {
                                invalidateProposal();
                                setCap(Number(e.target.value));
                            }}
                        />
                    </label>
                    <button
                        className="text-button"
                        disabled={busy || !ready}
                        onClick={() => run('basics')}
                    >
                        Autoriser les cartes de base sous ce plafond
                    </button>
                    <p className="field-hint">
                        Une carte protégée est exclue du calcul. L’autorisation conserve le plafond
                        de valeur. Cartes de base, rares comprises, avec un prix récent inférieur ou
                        égal au plafond.
                    </p>
                    <label>
                        Serveur{' '}
                        <input
                            type="url"
                            value={simulation ? SIMULATOR_API : api}
                            disabled={busy || simulation}
                            onChange={(e) => {
                                invalidateProposal();
                                setApi(e.target.value);
                                setKey('');
                                clearSessionApiKey();
                            }}
                        />
                    </label>
                    <label>
                        Clé API, si demandée{' '}
                        <input
                            type="password"
                            value={simulation ? '' : key}
                            autoComplete="off"
                            disabled={busy || simulation}
                            onChange={(e) => {
                                invalidateProposal();
                                clearSessionApiKey();
                                setKey(e.target.value);
                            }}
                        />
                    </label>
                    <button className="text-button" disabled={busy} onClick={() => setTools(true)}>
                        Diagnostic et protections des cartes
                    </button>
                </details>
            </div>
        </main>
    );
}
