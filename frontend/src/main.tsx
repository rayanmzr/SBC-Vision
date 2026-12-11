import { lazy, StrictMode, Suspense } from 'react';
import { createRoot } from 'react-dom/client';
import App from './App';
import { isExtension } from './lib/platform';
import './style.css';
import './design-a1/application.css';
import './design-a1/workspaces.css';

const Diagnostics = lazy(() => import('./Diagnostics'));
const showOptions = location.hash === '#connection-title';

// Le popup Chrome a une largeur fixe ; l'onglet de travail reste responsive.
if (isExtension() && new URL(location.href).searchParams.get('view') === 'popup') {
    document.documentElement.classList.add('popup');
}

createRoot(document.getElementById('root')!).render(
    <StrictMode>
        {showOptions ? (
            <Suspense fallback={<p>Chargement…</p>}>
                <Diagnostics />
            </Suspense>
        ) : (
            <App />
        )}
    </StrictMode>,
);
