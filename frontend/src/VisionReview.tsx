import { useEffect, useRef, useState } from 'react';
import { requestJson } from './lib/api';
import { normalizeApiUrl } from './lib/platform';
import type { VisionReport, VisionTrack } from './lib/vision-scan';
import VisionInventoryForm from './VisionInventoryForm';

function name(track: VisionTrack) {
    const text = track.ocr_fields.name?.value;
    return track.catalogue?.name ?? (typeof text === 'string' ? text : 'Carte à identifier');
}

export default function VisionReview({
    report,
    api,
    busy = false,
    onBusy,
    onSaved,
}: {
    report: VisionReport;
    api?: string;
    busy?: boolean;
    onBusy?: (busy: boolean) => void;
    onSaved?: (report: VisionReport) => Promise<void>;
}) {
    const [preview, setPreview] = useState<{
        id: string;
        image?: string;
        error?: string;
        inForm?: boolean;
    } | null>(null);
    const active = useRef<AbortController | null>(null);
    useEffect(() => {
        setPreview(null);
        return () => {
            active.current?.abort();
        };
    }, [report, api]);
    async function inspect(track: VisionTrack, inForm = false) {
        active.current?.abort();
        const controller = new AbortController();
        active.current = controller;
        setPreview({ id: track.id, inForm });
        try {
            const scan = report.capture_ids?.[0];
            if (!api || !scan) throw new Error('Capture absente.');
            const value = (await requestJson(
                normalizeApiUrl(api),
                `/api/v1/sbc/vision-scan/${encodeURIComponent(scan)}/rows/${encodeURIComponent(track.id)}`,
                {},
                controller.signal,
                10000,
            )) as { image_data_url?: string };
            if (!value.image_data_url?.startsWith('data:image/png;base64,'))
                throw new Error('La réponse ne contient pas une capture PNG.');
            if (!controller.signal.aborted)
                setPreview({ id: track.id, image: value.image_data_url, inForm });
        } catch (error) {
            if (!controller.signal.aborted)
                setPreview({
                    id: track.id,
                    inForm,
                    error: error instanceof Error ? error.message : 'Capture inaccessible.',
                });
        }
    }
    const tracking = report.tracking;
    if (!tracking) return null;
    const pending = tracking.tracks.filter((t) => t.issues.length || t.candidate_ids.length !== 1);
    const duplicates = Object.entries(tracking.copies).filter(([, n]) => n > 1);
    return (
        <section className="vision-review panel" aria-label="Relevé visuel du club">
            <h2>Relevé visuel</h2>
            <p>
                {tracking.instances} lignes suivies · {tracking.pages} pages · {tracking.identified}{' '}
                versions proposées · {tracking.pending}{' '}
                {report.inventory_updated ? 'lectures initialement incertaines' : 'à relire'}
            </p>
            {!tracking.complete && <p>Le comptage reste à vérifier. {tracking.issues.join(' ')}</p>}
            <p className="field-hint">
                {report.inventory_updated
                    ? 'Ce relevé a été confirmé. Les lectures OCR originales restent consultables.'
                    : 'Chaque ligne suivie représente une carte proposée. Les lectures restent à confirmer avant leur ajout à l’inventaire. Les prêts et les cartes de l’équipe active sont à vérifier.'}
            </p>
            {duplicates.length > 0 && (
                <ul aria-label="Doublons observés">
                    {duplicates.map(([id, count]) => {
                        const track = tracking.tracks.find(
                            (t) =>
                                t.candidate_ids.length === 1 && t.candidate_ids[0] === Number(id),
                        );
                        return (
                            <li key={id}>
                                {count} exemplaires proposés ·{' '}
                                {track ? name(track) : 'Version à relire'}
                            </li>
                        );
                    })}
                </ul>
            )}
            {pending.length > 0 && (
                <details open>
                    <summary>
                        {report.inventory_updated
                            ? 'Lectures originales incertaines'
                            : 'Lectures à corriger'}{' '}
                        ({pending.length})
                    </summary>
                    <ul>
                        {pending.map((track) => (
                            <li key={track.id}>
                                <strong>{name(track)}</strong> · Page {track.page}
                                <p>{track.issues.join(' ')}</p>
                                {Boolean(api && report.capture_ids?.length) && (
                                    <button className="text-button" onClick={() => inspect(track)}>
                                        Voir la capture
                                    </button>
                                )}
                            </li>
                        ))}
                    </ul>
                </details>
            )}
            <details>
                <summary>Toutes les lectures</summary>
                <ul>
                    {tracking.tracks.map((track) => (
                        <li key={track.id}>
                            {name(track)} · Page {track.page}
                            {track.catalogue && (
                                <p>
                                    Note {track.catalogue.rating} · Postes du catalogue :{' '}
                                    {track.catalogue.positions.join(', ')}
                                    {' · '}
                                    {track.rating_source === 'catalogue'
                                        ? 'Note fournie par le catalogue'
                                        : 'Note lue sur la capture'}
                                </p>
                            )}
                            {report.inventory_updated && api && report.capture_ids?.length && (
                                <button
                                    type="button"
                                    className="text-button"
                                    onClick={() => inspect(track)}
                                >
                                    Voir la capture
                                </button>
                            )}
                        </li>
                    ))}
                </ul>
            </details>
            {preview &&
                !preview.inForm &&
                (preview.error ? (
                    <p role="alert">{preview.error}</p>
                ) : preview.image ? (
                    <img
                        className="vision-row-image"
                        src={preview.image}
                        alt={`Capture de la carte à relire, page ${tracking.tracks.find((t) => t.id === preview.id)?.page}`}
                    />
                ) : (
                    <p>Chargement de la capture…</p>
                ))}
            {report.inventory_updated && report.confirmation ? (
                <p className="vision-receipt" role="status">
                    Inventaire confirmé : {report.confirmation.items} cartes ·{' '}
                    {report.confirmation.protected} protégées · {report.confirmation.loans} prêt(s)
                    exclu(s) · {report.confirmation.excluded} ligne(s) ignorée(s).
                </p>
            ) : api && onBusy && onSaved && report.capture_ids?.length ? (
                <VisionInventoryForm
                    report={report}
                    api={api}
                    busy={busy}
                    onBusy={onBusy}
                    onSaved={onSaved}
                    inspect={(track) => inspect(track, true)}
                    preview={preview?.inForm ? preview : null}
                />
            ) : null}
        </section>
    );
}
