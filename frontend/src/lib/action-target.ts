export const SIMULATOR_URL = 'http://127.0.0.1:4317/';
export const SIMULATOR_API = 'http://127.0.0.1:8027';

export type ActionTarget = 'ea' | 'simulator';

export function requireActionPage(href: string, target: ActionTarget) {
    const page = new URL(href);
    if (target === 'simulator') {
        if (page.href !== SIMULATOR_URL)
            throw new Error('Ouvre le simulateur local sur ' + SIMULATOR_URL);
    } else if (
        page.protocol !== 'https:' ||
        !['ea.com', 'www.ea.com'].includes(page.hostname) ||
        !page.pathname.includes('/ultimate-team/web-app/')
    ) {
        throw new Error(
            'Ouvre la Web App EA, ou choisis « Simulateur local » pour la démonstration.',
        );
    }
}

export function requireActionApi(base: string, target: ActionTarget, simulator: boolean) {
    if (
        (target === 'simulator') !== simulator ||
        (target === 'simulator') !== (base === SIMULATOR_API)
    )
        throw new Error('Le serveur connecté ne correspond pas à l’environnement choisi.');
}
