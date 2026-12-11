import { useEffect, useRef, useState } from 'react';
import { requestJson } from './lib/api';
import { isExtension, normalizeApiUrl } from './lib/platform';
import type { VisionReport, VisionTrack } from './lib/vision-scan';

type Status = 'review' | 'available' | 'keep' | 'active' | 'loan' | 'excluded';
type Choice = { card_id: number | null; status: Status; manual: boolean };
type Option = {
    id: number;
    name: string;
    rating: number;
    positions: string[];
    stats: Record<string, number>;
    nation_id: number;
    league_id: number;
    club_id: number;
};
type Review = {
    revision: string;
    inventory_count: number;
    protected_ids: number[];
    options: Option[];
    suggestions: Record<string, number[]>;
};
type Draft = { revision: string; choices: Record<string, Choice>; options: Option[] };

async function draftStorage(key: string, value?: Draft): Promise<Draft | null> {
    if (isExtension() && chrome.storage.session) {
        if (value) await chrome.storage.session.set({ [key]: value });
        return (await chrome.storage.session.get(key))[key] as Draft | null;
    }
    if (value) sessionStorage.setItem(key, JSON.stringify(value));
    return JSON.parse(sessionStorage.getItem(key) ?? 'null') as Draft | null;
}

export default function VisionInventoryForm({
    report,
    api,
    busy,
    onBusy,
    onSaved,
    inspect,
    preview,
}: {
    report: VisionReport;
    api: string;
    busy: boolean;
    onBusy: (busy: boolean) => void;
    onSaved: (report: VisionReport) => Promise<void>;
    inspect: (track: VisionTrack) => void;
    preview?: { id: string; image?: string; error?: string } | null;
}) {
    const [review, setReview] = useState<Review | null>(null);
    const [choices, setChoices] = useState<Record<string, Choice>>({});
    const [error, setError] = useState('');
    const [query, setQuery] = useState('');
    const [ack, setAck] = useState(false);
    const [working, setWorking] = useState(false);
    const request = useRef<AbortController | null>(null);
    const serial = useRef(Promise.resolve());
    const base = normalizeApiUrl(api),
        scan = report.capture_ids?.[0];
    const path = `/api/v1/sbc/vision-scan/${encodeURIComponent(scan ?? '')}`;
    const key = `sbc-vision-review:${base}:${scan}`;
    const tracks = report.tracking?.tracks ?? [];
    const frozen = busy || working;
    async function load(signal: AbortSignal) {
        const value = (await requestJson(base, `${path}/review`, {}, signal, 10000)) as Review;
        const draft = await draftStorage(key).catch(() => null);
        if (signal.aborted) return;
        if (draft?.revision === value.revision && Array.isArray(draft.options))
            value.options = Array.from(
                new Map([...draft.options, ...value.options].map((c) => [c.id, c])).values(),
            );
        setReview(value);
        setAck(false);
        setError('');
        setChoices(
            Object.fromEntries(
                tracks.map((t) => {
                    const card = t.candidate_ids.length === 1 ? t.candidate_ids[0] : null;
                    const saved = draft?.revision === value.revision ? draft.choices?.[t.id] : null;
                    const valid =
                        saved &&
                        ['review', 'available', 'keep', 'active', 'loan', 'excluded'].includes(
                            saved.status,
                        ) &&
                        (saved.card_id === null ||
                            (Number.isSafeInteger(saved.card_id) &&
                                value.options.some((o) => o.id === saved.card_id))) &&
                        typeof saved.manual === 'boolean';
                    return [
                        t.id,
                        valid
                            ? saved
                            : {
                                  card_id: card,
                                  status:
                                      card && value.protected_ids.includes(card)
                                          ? 'keep'
                                          : 'review',
                                  manual: false,
                              },
                    ];
                }),
            ),
        );
    }
    useEffect(() => {
        const abort = new AbortController();
        request.current = abort;
        void load(abort.signal).catch((e) => {
            if (!abort.signal.aborted) setError(String(e.message));
        });
        return () => {
            abort.abort();
            request.current?.abort();
        };
    }, [base, scan]);

    function change(next: Record<string, Choice>) {
        setChoices(next);
        setAck(false);
        if (review)
            serial.current = serial.current
                .catch(() => {})
                .then(async () => {
                    await draftStorage(key, {
                        revision: review.revision,
                        choices: next,
                        options: review.options.filter((o) =>
                            Object.values(next).some((c) => c.card_id === o.id),
                        ),
                    });
                })
                .catch(() =>
                    setError('Le brouillon ne peut pas être conservé après fermeture du popup.'),
                );
    }
    async function search() {
        request.current?.abort();
        const controller = new AbortController();
        request.current = controller;
        setWorking(true);
        setError('');
        try {
            const value = (await requestJson(
                base,
                `${path}/review?q=${encodeURIComponent(query)}`,
                {},
                controller.signal,
                10000,
            )) as Review;
            if (value.revision !== review?.revision)
                throw new Error(
                    'L’inventaire a changé. Actualiser la relecture avant de confirmer.',
                );
            setReview(
                (old) =>
                    old && {
                        ...old,
                        options: Array.from(
                            new Map(
                                [...old.options, ...value.options].map((c) => [c.id, c]),
                            ).values(),
                        ),
                    },
            );
        } catch (e) {
            if (!controller.signal.aborted) setError((e as Error).message);
        } finally {
            if (!controller.signal.aborted) setWorking(false);
        }
    }
    const pending = tracks.filter((t) => {
        const c = choices[t.id];
        return (
            !c || c.status === 'review' || (!['loan', 'excluded'].includes(c.status) && !c.card_id)
        );
    }).length;
    const owned = Object.values(choices).filter(
        (c) => ['available', 'keep', 'active'].includes(c.status) && c.card_id,
    );
    const protectedCount = owned.filter(
        (c) => c.status !== 'available' || review?.protected_ids.includes(c.card_id!),
    ).length;
    async function submit() {
        if (!review || pending || !ack || frozen) return;
        const controller = new AbortController();
        request.current = controller;
        setWorking(true);
        onBusy(true);
        setError('');
        try {
            const result = (await requestJson(
                base,
                `${path}/confirm`,
                {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        expected_revision: review.revision,
                        choices,
                        confirmed: true,
                    }),
                },
                controller.signal,
                30000,
            )) as VisionReport;
            if (!result.inventory_updated || !result.confirmation)
                throw new Error('L’enregistrement ne peut pas être confirmé. Rouvrir le relevé.');
            await onSaved(result);
        } catch (e) {
            if (!controller.signal.aborted) setError((e as Error).message);
        } finally {
            setWorking(false);
            onBusy(false);
        }
    }
    return (
        <div className="vision-inventory">
            <h3>Confirmer l’inventaire</h3>
            <p className="field-hint">
                Vérifie la version de chaque carte, puis son statut. Une proposition du catalogue
                reste à confirmer. Les protections déjà enregistrées sont conservées.
            </p>
            {error && <p role="alert">{error}</p>}
            {!review ? (
                <p>Chargement des versions du catalogue…</p>
            ) : (
                <>
                    <div className="vision-search">
                        <label>
                            Rechercher une version
                            <input
                                value={query}
                                onChange={(e) => setQuery(e.target.value)}
                                placeholder="Nom ou identifiant du catalogue"
                                disabled={frozen}
                            />
                        </label>
                        <button
                            type="button"
                            className="secondary-button"
                            disabled={frozen || !query.trim()}
                            onClick={search}
                        >
                            Rechercher
                        </button>
                    </div>
                    <button
                        type="button"
                        className="text-button"
                        disabled={frozen}
                        onClick={() =>
                            change(
                                Object.fromEntries(
                                    tracks.map((t) => [
                                        t.id,
                                        {
                                            ...choices[t.id],
                                            status:
                                                choices[t.id].status === 'review'
                                                    ? 'available'
                                                    : choices[t.id].status,
                                        },
                                    ]),
                                ),
                            )
                        }
                    >
                        Marquer les autres comme disponibles
                    </button>
                    <p className="field-hint">
                        Utilise ce raccourci après avoir signalé les prêts, les cartes de l’équipe
                        active et celles à conserver.
                    </p>
                    <ol className="vision-choice-list">
                        {tracks.map((track) => {
                            const c = choices[track.id];
                            if (!c) return null;
                            const selected = review.options.find((o) => o.id === c.card_id);
                            const sorted = [...review.options].sort(
                                (a, b) =>
                                    Number(review.suggestions[track.id]?.includes(b.id)) -
                                    Number(review.suggestions[track.id]?.includes(a.id)),
                            );
                            return (
                                <li key={track.id} data-track-id={track.id}>
                                    <strong>
                                        {track.id} · Page {track.page}
                                    </strong>
                                    <label>
                                        Version du catalogue
                                        <select
                                            aria-label={`Version ${track.id}`}
                                            value={c.card_id ?? ''}
                                            disabled={frozen}
                                            onChange={(e) =>
                                                change({
                                                    ...choices,
                                                    [track.id]: {
                                                        ...c,
                                                        card_id: e.target.value
                                                            ? Number(e.target.value)
                                                            : null,
                                                        manual: true,
                                                    },
                                                })
                                            }
                                        >
                                            <option value="">À identifier</option>
                                            {sorted.map((o) => (
                                                <option key={o.id} value={o.id}>
                                                    {o.name} · {o.rating} · {o.positions.join('/')}{' '}
                                                    · #{o.id}
                                                </option>
                                            ))}
                                        </select>
                                    </label>
                                    {selected && (
                                        <p className="field-hint">
                                            {Object.entries(selected.stats)
                                                .map(([k, v]) => `${k} ${v}`)
                                                .join(' · ')}
                                            <br />
                                            Nation {selected.nation_id} · Ligue {selected.league_id}{' '}
                                            · Club {selected.club_id}
                                            {c.manual && ' · Version choisie manuellement'}
                                        </p>
                                    )}
                                    <label>
                                        Statut
                                        <select
                                            aria-label={`Statut ${track.id}`}
                                            value={c.status}
                                            disabled={frozen}
                                            onChange={(e) =>
                                                change({
                                                    ...choices,
                                                    [track.id]: {
                                                        ...c,
                                                        status: e.target.value as Status,
                                                    },
                                                })
                                            }
                                        >
                                            <option value="review">À vérifier</option>
                                            <option value="available">
                                                Disponible pour les SBC
                                            </option>
                                            <option value="keep">À conserver</option>
                                            <option value="active">Équipe active</option>
                                            <option value="loan">Prêt — exclu des SBC</option>
                                            <option value="excluded">Ignorer cette ligne</option>
                                        </select>
                                    </label>
                                    <button
                                        type="button"
                                        className="text-button"
                                        disabled={frozen}
                                        onClick={() => inspect(track)}
                                    >
                                        Comparer la carte
                                    </button>
                                    {preview?.id === track.id &&
                                        (preview.error ? (
                                            <p role="alert">{preview.error}</p>
                                        ) : preview.image ? (
                                            <img
                                                className="vision-row-image"
                                                src={preview.image}
                                                alt={`Capture de ${track.id}, page ${track.page}`}
                                            />
                                        ) : (
                                            <p>Chargement de la capture…</p>
                                        ))}
                                </li>
                            );
                        })}
                    </ol>
                    <p>
                        {pending} ligne(s) à vérifier. Cet enregistrement remplacera le précédent
                        comptage de {review.inventory_count} cartes.
                    </p>
                    <p>
                        {owned.length} cartes dans l’inventaire · {protectedCount} protégées ·{' '}
                        {Object.values(choices).filter((c) => c.status === 'loan').length} prêt(s) ·{' '}
                        {Object.values(choices).filter((c) => c.status === 'excluded').length}{' '}
                        ligne(s) ignorée(s).
                    </p>
                    <label className="vision-confirm">
                        <input
                            type="checkbox"
                            checked={ack}
                            disabled={frozen}
                            onChange={(e) => setAck(e.target.checked)}
                        />
                        J’ai vérifié les versions, les prêts et les cartes à conserver.
                    </label>
                    <button
                        type="button"
                        className="primary-button"
                        disabled={
                            frozen ||
                            pending > 0 ||
                            !ack ||
                            !report.tracking?.complete ||
                            !report.complete
                        }
                        onClick={submit}
                    >
                        Enregistrer l’inventaire confirmé
                    </button>
                    <button
                        type="button"
                        className="text-button"
                        disabled={frozen}
                        onClick={() => {
                            const controller = new AbortController();
                            request.current = controller;
                            void load(controller.signal).catch((e) => setError(e.message));
                        }}
                    >
                        Actualiser la relecture
                    </button>
                </>
            )}
        </div>
    );
}
