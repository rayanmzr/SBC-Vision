# Simulation interactive des SBC

Depuis la racine du dépôt, lancer le serveur avec Python 3.11 ou plus récent.

```sh
python3 simulator/serve.py
```

Ouvrir <http://127.0.0.1:4317/>. Le serveur écoute sur la boucle locale. Il sert le simulateur et les ressources du kit conservé dans `simulations/`. Le club se recharge à son état initial quand l’onglet est actualisé. Chaque onglet a son propre club en mémoire.

## Jouer le scénario

1. Dans **Club → Players**, parcourir les 43 exemplaires fictifs sur trois pages, sélectionner un joueur ou ouvrir **Player Bio**. **Search** permet de rechercher par nom et de filtrer par qualité, rareté, poste, pays, ligue ou club. Les trois derniers filtres utilisent leurs identifiants dans le catalogue.
2. Dans **SBC**, ouvrir **Daily Login Upgrade** (une case), **2x 80+ Upgrade** (cinq cartes or) ou **10x 82+ Upgrade** (onze joueurs, une carte TOTW et une note d’équipe d’au moins 81).
3. Cliquer sur une case déverrouillée puis **Add Player**. Effacer le poste dans le filtre pour autoriser les cartes hors poste, lancer **Search** et utiliser le **+**. Le joueur rejoint la case sélectionnée. Cliquer à nouveau sur la case pour le retirer. **Clear Squad** vide la composition.
4. **Work Area** affiche des emplacements supplémentaires, exclus du décompte des conditions et de l’échange. Les prêts, les joueurs actifs et les doubles d’un joueur déjà sur le terrain sont bloqués.
5. **Submit** se débloque lorsque toutes les conditions sont remplies. L’échange demande une confirmation dans le navigateur et consomme uniquement les exemplaires de ce club fictif. L’annulation conserve les cartes. Après un échange, relancer le scan de l’extension pour actualiser son inventaire.
6. Le groupe **LALIGA & Liga F → Start Challenge** permet de tester manuellement le défi par score. Sélectionner des cartes ou utiliser **Auto-Select**, puis **Review Selection** pour confirmer localement.

## Raccordement

L’extension conserve le même onglet, la même URL et le même document pendant le scan et le placement. Elle lit les cartes et les conditions rendues à l’écran. Les lectures visuelles et le calcul de la composition passent par l’API du projet. Le simulateur et la base de démonstration partagent les identités de `catalogue.json` ; les 40 premiers exemplaires reprennent les attributs publics du kit, et trois cartes supplémentaires représentent des cas bronze, argent et TOTW. Les restrictions, valeurs et scores appartiennent au scénario local.

Le serveur traduit les noms hachés des logos du kit en URL locales contenant les identifiants. Le navigateur décode les canvas à partir de leurs PNG locaux. L’HTML, les styles et les visuels des écrans viennent des références ; la navigation, les filtres, l’état des cartes, les trois compositions et le mode par score sont implémentés dans `app.js`. Les autres menus et les achats sont hors du périmètre de ce démonstrateur.

Le kit figé de Rayan reste accessible à <http://127.0.0.1:4317/kit/index.html>. Son intégrité peut être contrôlée avec `python3 simulations/verify.py`.
