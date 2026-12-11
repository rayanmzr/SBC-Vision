import { isExtension } from './platform';

const key = 'activityLog';
const analysisKey = 'lastClubAnalysis';
const limit = 80;
export type LogEntry = { time: number; message: string };
export type ClubAnalysis = { time: number; mode: 'vision' | 'html'; complete?: boolean };
let pending = Promise.resolve();

export async function readActivity(): Promise<LogEntry[]> {
    const stored = isExtension()
        ? (await chrome.storage.local.get(key))[key]
        : JSON.parse(localStorage.getItem(key) ?? 'null');
    return Array.isArray(stored) ? stored : [];
}

export async function readLastClubAnalysis(): Promise<ClubAnalysis | null> {
    const stored = isExtension()
        ? (await chrome.storage.local.get(analysisKey))[analysisKey]
        : JSON.parse(localStorage.getItem(analysisKey) ?? 'null');
    if (
        stored &&
        Number.isFinite(stored.time) &&
        (stored.mode === 'vision' || stored.mode === 'html')
    )
        return stored;

    // Les analyses déjà sauvegardées dans les versions précédentes figurent dans le journal.
    const entry = (await readActivity())
        .reverse()
        .find(
            ({ time, message }) =>
                Number.isFinite(time) &&
                typeof message === 'string' &&
                (message.startsWith('Scan vision · ') || message.startsWith('Scan du club · ')),
        );
    return entry
        ? { time: entry.time, mode: entry.message.startsWith('Scan vision') ? 'vision' : 'html' }
        : null;
}

export function recordActivity(message: string, analysis?: ClubAnalysis): Promise<LogEntry[]> {
    const entry = { time: Date.now(), message: message.slice(0, 1000) };
    async function write() {
        const entries = [...(await readActivity()), entry].slice(-limit);
        if (isExtension()) {
            await chrome.storage.local.set({
                [key]: entries,
                ...(analysis ? { [analysisKey]: analysis } : {}),
            });
        } else {
            localStorage.setItem(key, JSON.stringify(entries));
            if (analysis) localStorage.setItem(analysisKey, JSON.stringify(analysis));
        }
        return entries;
    }
    const operation = pending.then(() =>
        navigator.locks ? navigator.locks.request(key, write) : write(),
    );
    pending = operation.then(
        () => {},
        () => {},
    );
    return operation;
}
