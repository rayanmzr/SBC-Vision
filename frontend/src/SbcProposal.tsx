import SbcSquadPreview from './SbcSquadPreview';
import { conditionLabel, credits } from './lib/sbc-report';
import type { PreparedSbc } from './lib/sbc-fill';

export default function SbcProposal({
    prepared,
    busy,
    placementStarted,
    canPlace,
    onPlace,
}: {
    prepared: PreparedSbc;
    busy: boolean;
    placementStarted: boolean;
    canPlace: boolean;
    onPlace: () => void;
}) {
    const report = prepared.report;
    const solved = ['optimal', 'feasible'].includes(report.solution.status);
    return (
        <section className="quick-proposal" aria-label="Proposition pour le SBC">
            <h2>{prepared.board.title || 'SBC sélectionné'}</h2>
            {solved ? (
                <>
                    <p>
                        {report.solution.status === 'optimal'
                            ? 'Composition optimale'
                            : 'Composition valide'}
                        {report.selection_scope === 'club'
                            ? ' · Club uniquement'
                            : ' · Club et achats'}
                    </p>
                    <p className="field-hint">
                        {report.selection_priority === 'rating_then_value'
                            ? 'Priorité aux notes les plus basses, puis à la valeur des cartes.'
                            : 'Coût des achats et valeur des cartes utilisées minimisés.'}
                    </p>
                    <SbcSquadPreview report={report} sourceLabel="Composition proposée" />
                    <details open>
                        <summary>Joueurs sélectionnés</summary>
                        <ul>
                            {(report.solution.assignments ?? []).map((a) => {
                                const c = report.selected_candidates.find(
                                    (c) => c.key === a.candidate_key,
                                )!;
                                return (
                                    <li key={a.slot}>
                                        {report.challenge.positions?.[a.slot]} · {c.name} {c.rating}
                                        {' · '}
                                        {c.owned ? 'Club' : 'À acheter'} · {credits(c.value)}
                                    </li>
                                );
                            })}
                        </ul>
                    </details>
                    <details>
                        <summary>
                            {prepared.vision
                                ? 'Conditions lues sur la capture'
                                : 'Conditions du SBC'}
                        </summary>
                        <ul>
                            {report.verification?.checks.map((check, i) => (
                                <li key={i}>
                                    {check.passed ? '✓' : 'À vérifier'} · {conditionLabel(check)}
                                </li>
                            ))}
                        </ul>
                        {prepared.vision && (
                            <p className="field-hint">
                                {prepared.board.requirements.split('\n').join(' · ')}
                            </p>
                        )}
                    </details>
                    {prepared.placement?.issues.map((issue) => (
                        <p key={issue}>{issue}</p>
                    ))}
                    <button
                        className="primary-button"
                        disabled={busy || !canPlace}
                        onClick={onPlace}
                    >
                        {placementStarted
                            ? busy
                                ? 'Placement en cours…'
                                : 'Proposition utilisée'
                            : 'Placer cette équipe'}
                    </button>
                    <p className="field-hint">
                        Vérifie les cartes et leur valeur avant de lancer le placement.
                    </p>
                </>
            ) : (
                <h3>Aucune composition disponible</h3>
            )}
        </section>
    );
}
