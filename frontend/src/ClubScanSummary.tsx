import type { VisionReport } from './lib/vision-scan';

export type HtmlScanReport = {
    observed: number;
    identified: number;
    pending: number;
    loans: number;
    complete: boolean;
    inventory_updated: boolean;
    protected?: number;
    active_squad?: number;
    categories?: Record<string, number>;
    expected_revision: string;
    protection_policy?: 'preserve' | 'active_squad';
    ocr_readable?: number;
    cards?: Array<{
        reading: { element_id: string; name: string; rating: number; position?: string | null };
        candidate_ids: number[];
        loan: boolean;
    }>;
};

export type ClubScanResult =
    { mode: 'html'; report: HtmlScanReport } | { mode: 'vision'; report: VisionReport };

export default function ClubScanSummary({ result }: { result: ClubScanResult }) {
    const html = result.mode === 'html' ? result.report : null;
    const vision = result.mode === 'vision' ? result.report : null;
    const observed = html?.observed ?? vision?.cards_observed;
    const identified = result.report.identified;
    const unmatched = html ? html.pending - html.loans : (vision?.readings ?? 0) - identified;
    const unit = observed == null ? 'lectures OCR' : 'cartes';
    const cards =
        html?.cards?.map(({ reading, candidate_ids, loan }) => ({
            key: reading.element_id,
            reading,
            hints: loan ? ['prêt'] : candidate_ids.length !== 1 ? ['à identifier'] : [],
        })) ??
        vision?.cards?.map(({ element_id, reading, candidate_ids, catalogue_rating, issues }) => ({
            key: `${reading.capture_id}/${element_id}`,
            reading,
            hints: [
                ...(catalogue_rating != null && catalogue_rating !== reading.rating
                    ? [`note catalogue ${catalogue_rating}`]
                    : []),
                ...(candidate_ids.length !== 1 ? ['à identifier'] : []),
                ...(issues.length ? ['stats à relire'] : []),
            ],
        }));

    return (
        <section aria-label="Bilan du scan du club">
            <h3>Bilan du club</h3>
            <ul className="scan-summary">
                <li>Mode {html ? 'HTML rapide' : 'Vision + OCR'}</li>
                <li>
                    {observed == null
                        ? `${vision?.readings ?? 0} lectures OCR · nombre de cartes non vérifié`
                        : `${observed} cartes observées`}
                </li>
                <li>
                    {identified} {unit} avec une version identifiée
                </li>
                <li>
                    {unmatched} {unit} sans correspondance unique
                </li>
            </ul>
            <details>
                <summary>Détails du scan</summary>
                <ul className="scan-summary">
                    {html?.inventory_updated && html.protected != null && (
                        <li>Cartes protégées dans l’inventaire ({html.protected})</li>
                    )}
                    {html?.inventory_updated && (
                        <li>{html.active_squad ?? 0} cartes repérées dans ton équipe active</li>
                    )}
                    {Object.entries(html?.categories ?? {}).map(([category, count]) => (
                        <li key={category}>
                            {count} {category}
                        </li>
                    ))}
                    {vision && (
                        <>
                            <li>{vision.captures} captures analysées</li>
                            <li>{vision.readings} lectures OCR</li>
                            {vision.coverage_complete === false && (
                                <li>Couverture de la liste à vérifier</li>
                            )}
                            <li>
                                {vision.uncertain} tentatives OCR illisibles avant dédoublonnage
                            </li>
                            {vision.unread_rows?.map(({ page, row }) => (
                                <li key={`${page}/${row}`}>
                                    À relire · page {page}, ligne {row}
                                </li>
                            ))}
                        </>
                    )}
                </ul>
            </details>
            {!!cards?.length && (
                <details>
                    <summary>Voir les cartes lues</summary>
                    <ul className="scan-summary">
                        {cards.map(({ key, reading, hints }) => (
                            <li key={key}>
                                {[reading.name, reading.rating, reading.position, ...hints]
                                    .filter(Boolean)
                                    .join(' · ')}
                            </li>
                        ))}
                    </ul>
                </details>
            )}
        </section>
    );
}
