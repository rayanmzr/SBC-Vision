# Extension Chrome SBC Vision — SBV-015

L'accueil courant est limité à **Scanner mon club** et **Calculer la composition**. La connexion
se fait lors de l'action, sans bouton intermédiaire. Options regroupe budget, plafond
par carte et configuration du serveur. Le diagnostic ouvre les vues de développement
décrites ci-dessous ; elles ne sont plus l'accueil de l'extension.

**Calculer la composition** lit le titre, les conditions et les cases ouvertes d’un SBC
vide sur une capture. Le terrain A1 affiche la proposition, ses joueurs, ses coûts et
les conditions vérifiées. **Placer cette équipe** lance ensuite la recherche visuelle du
joueur prévu pour chaque case. Le contrôleur vérifie la version avant le clic et la case
remplie sur la capture suivante. Les achats et la soumission du SBC restent manuels.
Ce parcours visuel est testé sur le simulateur de bureau en anglais.

Le choix **Vision + OCR uniquement** parcourt le club depuis les captures : contrôle
des boutons lus par OCR, défilement et nouvelles observations. Aucun lecteur HTML
de joueurs ni secours HTML n'est appelé. Images, régions OCR et actions sont conservées
côté serveur dans `vision_proof/`, à côté de la base locale. Le bilan suit les lignes
entre les captures, distingue les copies identiques et regroupe les lectures OCR.
Il présente les versions proposées, les lectures à corriger et les notes issues du catalogue.
**Voir la capture** ouvre les pixels d’une ligne à relire.
Le relevé se recharge à la réouverture du popup ; l'inventaire confirmé
reste distinct. Ce mode vise la preuve pédagogique, sans prétendre reconnaître les
exemplaires, prêts ou joueurs actifs qui ne sont pas lisibles sur l'image.

Le formulaire **Confirmer l’inventaire** permet de corriger les versions, de marquer
les prêts et les cartes de l’équipe active, puis d’enregistrer le comptage après
confirmation. **Comparer la carte** affiche les pixels de la ligne dans le formulaire.
Chaque ligne doit être classée ; une version incertaine doit être choisie ou la ligne
explicitement exclue. Les choix sont conservés dans la session Chrome après fermeture
du popup. L’enregistrement remplace le précédent comptage issu d’un scan et conserve
les protections existantes. Le solveur peut ensuite utiliser cet inventaire visuel.
Les exemplaires d’une même version restent distincts dans l’inventaire. Leur
placement est bloqué si le contrôleur ne peut pas distinguer l’exemplaire choisi.

**HTML rapide** rejoint automatiquement Club → Players depuis l'écran EA courant et
revient à la première page. Utiliser le vrai popup depuis l'icône de l'extension pour la
capture visuelle. Une capture native bloquée est annulable et expire après huit secondes ;
seul ce mode permet de continuer en HTML, avec l'absence d'OCR indiquée explicitement.

Le scan HTML protège l'équipe active. Dans **Options de l'extension → Équipe**, les
protections individuelles se règlent depuis l'inventaire. Le popup indique si aucune
équipe n'a pu être trouvée.

L'espace **Analyser** permet d'envoyer une image à l'API et d'examiner son JSON.
L'espace **Équipe** charge l'inventaire de l'API, enregistre les protections,
lance le solveur et ouvre aussi des rapports JSON locaux.

Le contrôleur, accessible depuis **Réglages → Contrôleur local**, prépare le deuxième lot de #16. Il propose observation,
simulation et clics vérifiés sur une page locale dédiée : [guide du laboratoire](../docs/LOCAL_CONTROLLER.md).
Cette page se teste aussi sans API sur <http://127.0.0.1:5173/controller-lab.html>.
Son sélecteur **Analyse des images** permet aussi le parcours par la vraie API Python,
activée explicitement avec `SBC_PERCEPTION_MODE=lab-colors` : [guide HTTP du laboratoire](../docs/LAB_PERCEPTION_API.md).
Ce mode reste limité aux repères colorés du test ; il n'active pas la reconnaissance EA.

## Comprendre ce premier lot

React construit les champs, boutons et résultats. TypeScript vérifie les types pendant
le développement. Vite sert l'aperçu et produit les fichiers installables. Manifest V3
décrit l'extension à Chrome. Le modèle de vision restera dans l'API Python.

Le parcours principal est **Scanner mon club → ouvrir un SBC → Calculer la composition → vérifier l’équipe → Placer cette équipe**. Les filtres du club sont réinitialisés avant le scan pour parcourir toutes les pages. SQLite conserve le relevé complet, les versions identifiées et les protections. Les observations ambiguës restent consultables dans le diagnostic.

Le rapport et le contexte du SBC sont conservés dans la session Chrome après fermeture du popup. Lors du placement, le contrôleur revérifie l’onglet, le document, les conditions, les cases vides et la révision de l’inventaire. Modifier le budget, le plafond, le serveur ou les protections nécessite un nouveau calcul. Une proposition confirmée est consommée avant les clics, et la validation finale du défi reste manuelle.

Le parcours d’analyse est image choisie → requête HTTP → API Python → JSON → affichage.

Dans **Réglages**, saisir l'adresse du serveur et, pour un serveur partagé,
**Clé API (si demandée)**, puis vérifier la connexion. La clé reste uniquement en mémoire pour l'adresse exacte de l'API ;
changer de serveur ou fermer la page l'efface. La modifier invalide aussi la connexion
et l'inventaire affiché. Les routes métier la reçoivent dans l'en-tête `Authorization`.
Voir le [guide Docker et partage](../docs/DEPLOYMENT.md).

La direction [A1 — Stade](../docs/design/ASSETS_A1.md) est appliquée aux trois pages :
**Analyser**, **Équipe** et **Réglages**. Les textures et les polices sont locales.
Le catalogue des assets et sa maquette de onze cartes restent disponibles sur
<http://127.0.0.1:5173/design-assets.html> avec des données exclusivement fictives.
Le terrain de l'application affiche les cartes retenues du rapport reçu, sans remplir
les emplacements avec les onze joueurs de la maquette. La liste des postes reste
accessible pour les rapports qui ne se prêtent pas à un affichage sur le terrain.
Après calcul, **Sources et inventaire**, sous la proposition, retrouve le club et le budget. Le terrain,
les coûts et **Voir les achats** passent au premier plan ; conditions, protections et
vérification restent dépliables. Le scénario **Maquette A1 · 11 cartes** compare le rendu
au croquis avec un rapport graphique préparé à la main, sans exécution du solveur.
Les détails de la carte sélectionnée se déplient sous l'action principale. Le panneau
des achats présente les mini-cartes, leurs versions, les quantités et les coûts du rapport.
Le [compte rendu de l'audit A1](../docs/design/ASSETS_A1.md#audit-de-fidélité-a1)
décrit les écarts corrigés et les cas vérifiés.
La [passe de fidélité](../docs/design/ASSETS_A1.md#passe-de-fidélité--proportions-et-matières)
resserre les proportions du terrain et reprend les cartes, les hachures et les cadres
en SVG. Les décalages visuels des cartes ne modifient pas les affectations du rapport.

Dans **Analyser**, le choix d'une image met son aperçu au premier plan. **Changer de capture**
rouvre les sources et **Retirer** rétablit l'import. Après analyse, la liste et les rectangles
partagent une sélection locale ; les coordonnées du repère et le JSON se déplient à la demande.
L'envoi reste manuel. **Réglages** regroupe la connexion dans un formulaire validable avec
Entrée ; **Effacer la clé** invalide la session sans appel réseau. Les informations de session
et le laboratoire du contrôleur restent accessibles dans des panneaux dépliables.

Sans pipeline configuré, un PNG valide provoque une erreur `503 perception_unavailable`.
Ce retour vérifie le transport de la capture et la gestion des erreurs, pas la vision.

## Lancer l'aperçu local

Prérequis : Node.js **24.15 ou plus récent dans la série 24**, pnpm **11.25.0**, et
l'environnement Python du README principal. Les paquets sont verrouillés dans
`pnpm-lock.yaml`.

Depuis la racine du dépôt, dans un premier terminal :

```bash
source .venv/bin/activate
uvicorn sbc_vision.api.main:app --host 127.0.0.1 --port 8000
```

Dans un second terminal :

```bash
cd frontend
pnpm install --frozen-lockfile
pnpm run dev
```

Ouvrir <http://127.0.0.1:5173>. Cet aperçu navigateur utilise l'API
`http://127.0.0.1:8000` via le proxy Vite `/__api`, sans modifier la politique CORS du
serveur. Une autre adresse API se teste dans l'extension installée.

## Charger l'extension Chrome

```bash
cd frontend
pnpm run build
```

1. Ouvrir `chrome://extensions` dans Chrome et activer le mode développeur.
2. Choisir **Charger l'extension non empaquetée**, puis le dossier `frontend/dist`.
3. Ouvrir SBC Vision depuis le menu des extensions.
4. Pour les réglages et le diagnostic, ouvrir **Options de l'extension** depuis Chrome.

Après modification, reconstruire puis recharger l'extension dans `chrome://extensions`.
L'analyse d'une image importée se teste sans compte EA.

## Rôle des fichiers

| Fichier                                 | Rôle                                                        |
| --------------------------------------- | ----------------------------------------------------------- |
| `public/manifest.json`                  | Déclaration MV3, popup et permissions                       |
| `src/main.tsx`                          | Démarrage de React et taille propre au popup                |
| `src/App.tsx`                           | Interface et déroulement des opérations                     |
| `src/PerceptionWorkspace.tsx`           | Capture, aperçu et inspection locale des éléments détectés  |
| `src/ApiSettings.tsx`                   | Formulaire de connexion et informations de session          |
| `src/SbcWorkspace.tsx`                  | Lecture des propositions et états du solveur                |
| `src/SbcApiPanel.tsx`                   | Inventaire serveur, protections et calcul                   |
| `src/lib/sbc-api.ts`                    | Contrats et appels JSON du moteur SBC                       |
| `src/lib/sbc-report.ts`                 | Validation des rapports locaux et présentation des coûts    |
| `src/lib/platform.ts`                   | Adresse, stockage et permissions Chrome                     |
| `src/lib/tab-capture.ts`                | Capture, contexte de l'onglet et conversion des coordonnées |
| `src/lib/api.ts`                        | HTTP, délais, image et validation des réponses              |
| `scripts/generate-contract.mjs`         | Compilation du schéma Python partagé                        |
| `src/generated/perception-validator.js` | Validateur généré, à ne pas modifier à la main              |
| `src/style.css`, `src/tokens.css`       | Mise en page et couleurs                                    |
| `src/*.test.ts*`, `src/lib/api.test.ts` | Tests de l'interface et du transport                        |

Dans React, `connection` décrit le serveur, `selection` décrit le fichier et `result`
associe un JSON à son image et sa source. Modifier l'adresse ou le fichier retire
l'ancien résultat. Chaque analyse possède un identifiant neuf ; l'identifiant et les
dimensions de la réponse doivent correspondre à la demande.

## Vérifier le parcours

1. Avant de lancer Python, ouvrir **Réglages** : **Vérifier la connexion** doit afficher un échec.
2. Après lancement, **Serveur joignable** apparaît. **Vision à raccorder** indique que
   le serveur n'annonce pas de modèle prêt : ces états restent distincts.
3. Choisir `data/fixtures/perception.synthetic.png` depuis la racine du dépôt.
4. **Envoyer à l'API** produit actuellement `503`, puisque le pipeline reste à brancher.
5. **Voir un exemple synthétique** affiche deux éléments et leurs rectangles avec le
   bandeau **Données fictives**. L'image et le JSON sont préparés à la main ; ce bouton
   n'appelle pas le serveur et n'effectue aucune inférence.
6. Déplier le JSON pour retrouver identifiants, types, textes, boîtes, scores et actions.

Dans Analyser et Équipe, les actions du JSON sont seulement décrites.
Les clics synthétiques sont réservés à **Contrôleur local** et à sa page de test.
Aucun achat ou soumission n'est exécuté. La capture d'onglet est le premier lot de #16 : le [guide de capture](../docs/TAB_CAPTURE.md)
explique le popup, les permissions et la vérification manuelle dans Chrome.

## Stockage et permissions

`storage` mémorise seulement l'adresse API. Images et résultats restent en mémoire.
Fermer le popup ou l'onglet perd donc la sélection. L'envoi se produit uniquement après
le clic sur **Envoyer à l'API**, avec `credentials: omit` et redirections refusées.

Les accès HTTP requis se limitent à `localhost` et `127.0.0.1`. Pour une API HTTPS,
l'extension demande l'accès au seul hôte choisi au moment de vérifier la connexion.
Les permissions Chrome couvrent le schéma et l'hôte, pas seulement un port ou un chemin.
Le motif optionnel `https://*/*` permet de choisir un futur fournisseur cloud ; aucun
accès global n'est accordé automatiquement.

`activeTab` donne un accès temporaire à la page depuis laquelle l'utilisateur invoque
l'extension. `scripting` sert à relever les dimensions et le défilement du cadre principal,
sans lire le contenu des cartes ou les textes de l'interface. Ces mesures encadrent
la capture ; elles ne remplacent pas la vision. Le laboratoire utilise aussi `scripting`
pour envoyer un clic au canevas local à partir des coordonnées observées, dans le
document précis de la capture. Aucune nouvelle permission et aucun script de contenu permanent.

Aucune permission `tabs`, `debugger` ou `cookies` n'est déclarée. Ouvrir la page propre
à l'extension dans un onglet ne lit pas les autres onglets ; la capture s'effectue depuis
le popup sur la page cible. L'aperçu Vite affiche ce bouton désactivé.

## Contrôles et limites

```bash
pnpm run check
```

Cette commande vérifie le schéma partagé, le formatage, les types, les tests et le build.
Depuis la racine : `make extension-check`. `make check` conserve les contrôles Python.
La CI ajoute un job pour l'extension.

Ajv compile le schéma au développement. Le bundle contient le validateur obtenu, sans
`eval` ou `new Function` dans Chrome. Après une évolution du contrat Python, exécuter
`pnpm run schema`. Des contrôles supplémentaires rejettent boîtes hors image, identifiants
dupliqués et réponses associées à une autre capture.

Limites : PNG/JPEG, 5 Mio, 8 192 px par côté, 20 millions de pixels. Les requêtes de
connexion attendent au plus 5 secondes chacune, l'analyse 30 secondes côté client.
**Annuler** abandonne l'attente et empêche d'afficher une réponse tardive ; cela ne garantit
pas l'arrêt immédiat d'un calcul déjà commencé sur le serveur.

## Espace Équipe

Cet espace utilise le moteur intégré depuis la branche de Rayan, en conservant son
historique. Cette intégration sur nos branches ne fusionne pas sa PR #23 dans `main`.
Trois sources sont proposées : **Depuis l'API**, **Rapport local** et **Exemple fictif**.

### Inventaire et calcul par l'API

Activer d'abord les routes SBC selon le [guide API SBC](../docs/SBC_API.md). Un serveur
lancé sans configuration reste joignable mais renvoie `503 sbc_unavailable` pour ces routes.
Pour tester sans compte EA, utiliser la base de démonstration du guide : cartes fictives,
véritable calcul et protections réellement enregistrées dans une base distincte.

1. Ouvrir **Équipe → Depuis l'API → Charger l'inventaire**. La connexion et,
   dans Chrome, les permissions de l'hôte sont vérifiées si nécessaire.
2. Les lignes représentent tous les exemplaires possédés. `club:demo-001` et
   `club:demo-002` sont deux copies de la même version : leur protection est indépendante.
3. Cliquer une protection envoie `PUT /api/v1/sbc/protections`. La case change uniquement
   après confirmation du serveur. Toute ancienne proposition est retirée dès la demande.
4. Régler le **budget d'achat**, puis **Calculer une proposition**. Le navigateur envoie
   `POST /api/v1/sbc/solve` avec un JSON contenant seulement `expected_revision` et `budget`.
   Le solveur reçoit les cartes et conditions structurées depuis la base ; aucune image.
5. Lire la composition, les conditions, les achats et les coûts du rapport retourné.
   Avec la démo initiale : 1 300 d'achats + 800 sacrifiés = 2 100 crédits au total.
6. Protéger `club:demo-002`, puis recalculer avec 2 000 de budget : aucune solution sur
   ce pool. Porter le budget à 3 000 : une équipe à 2 100, entièrement en achats, est proposée.
7. Recharger la page puis l'inventaire pour constater que la protection est conservée.
   La décocher permet de retrouver le scénario initial.

La **révision** est une empreinte des données du serveur. Elle évite de calculer ou
modifier une protection sur un état dépassé. Si les données changent (`409`), l'interface
retire l'ancien résultat et exige de recharger l'inventaire. Changer le budget, la source
ou l'adresse retire aussi la proposition concernée ; une réponse tardive est ignorée.

Le plafond par carte provient des conditions configurées sur le serveur et est affiché.
L'interface n'édite pas encore ces conditions ni ce plafond. Elle affiche au plus 50
exemplaires à la fois, avec un bouton pour en afficher davantage.

### Rapports locaux et exemples

Choisir **Rapport local → Ouvrir un rapport JSON**. Le fichier est lu
dans le navigateur, sans être envoyé au serveur ni enregistré dans le stockage Chrome.
Taille maximale : 2 Mio. Un fichier invalide retire l'ancien résultat et affiche une erreur.

Sur la branche du moteur, `python -m sbc_vision.sbc_engine solve --demo` écrit normalement
`data/processed/solution.json`. Choisir ce rapport dans l'extension.
Un rapport OCR avec `ready: false` et une liste `issues` affiche une lecture à confirmer,
sans réutiliser une éventuelle ancienne proposition.

L'interface distingue :

- les candidats retenus du rapport et l'inventaire complet chargé depuis l'API ;
- un exemplaire du club et une version proposée à l'achat ;
- les achats, la valeur sacrifiée et leur somme économique ;
- un prix inconnu et un prix nul ;
- une solution faisable, optimale sur le pool connu, impossible sur ce pool ou inconnue ;
- une vérification annoncée dans un fichier et une vérification actuelle par EA.

Le schéma `contracts/sbc-report.schema.json` reprend `Challenge`, `SolverResult` et
`Candidate` du commit `e244b8ecfa6bdbd8ad4a64f7a50929aa3c2ca75d` de Rayan. Une enveloppe
de lecture décrit les champs de `run_solver` utilisés dans l'interface. Les métadonnées
supplémentaires restent autorisées, mais ne sont pas exécutées. Le moteur Python n'est
pas copié dans l'extension. Le validateur est compilé, comme celui de perception.

Les contrôles frontend refusent notamment les cartes affectées absentes, protégées ou
sans prix, les emplacements dupliqués, les quantités dépassées, les postes incompatibles
et les coûts incohérents. Ils protègent l'affichage ; ils ne remplacent ni le vérificateur
Python, ni les règles complètes, ni la relecture de la Web App.

Le scénario fictif est préparé à la main depuis les fixtures de Rayan : **aucun solveur
n'est exécuté dans le navigateur**. Il comprend des cartes supplémentaires pour montrer
une protection et un prix inconnu. Une case de protection dans cet exemple ne modifie
que sa copie en mémoire ; tout changement retire la composition et les coûts.
Recharger l'exemple réinitialise ces choix. Les cartes du rapport restent en lecture seule
quand il est importé ou reçu de l'API. Pour modifier la base, utiliser les cases de
l'inventaire **Depuis l'API**.

La fixture `data/fixtures/workspace-api.synthetic.json` enregistre de vraies réponses de
l'adaptateur et de CP-SAT sur les cartes fictives. Dates et durée sont normalisées pour
les tests ; ce fichier ne constitue pas une mesure de performance. Les tests vérifient
aussi les échecs d'enregistrement, les révisions incompatibles et les réponses tardives.

À terminer pour #15 : validation du placement avec le contrôleur #16 sur EA. Le scan
et les conditions courantes sont raccordés. Le contrôleur DOM n'appelle aucune API
privée EA et ne contient aucune action d'achat ou de soumission. Les cartes en prêt,
les copies ambiguës et les cartes de l'équipe active sont refusées.

Références : [réseau des extensions](https://developer.chrome.com/docs/extensions/develop/concepts/network-requests),
[permissions optionnelles](https://developer.chrome.com/docs/extensions/reference/api/permissions).

### Tester avec le simulateur FC 27

Charger `dist/` comme extension non empaquetée, ouvrir <http://127.0.0.1:4317/> et
cliquer sur l’icône SBC Vision. Dans **Environnement**, choisir **Simulateur local**.
L’extension utilise alors le serveur de démonstration sur <http://127.0.0.1:8027/> ;
celui-ci doit annoncer la capacité `simulator` et retourner un inventaire `demo`.
Le choix de l’environnement est mémorisé sur cet appareil.

1. Choisir **Vision + OCR uniquement** et scanner le club. Vérifier les lignes
   incertaines, les prêts et les protections, puis confirmer l’inventaire.
2. Ouvrir une composition vide dans le simulateur et cliquer sur **Calculer la composition**.
3. Contrôler les joueurs, le coût et les conditions lues dans l’aperçu. Cliquer sur
   **Placer cette équipe** et vérifier les cases remplies dans le simulateur.
