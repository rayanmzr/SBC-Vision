# Démonstration SBC Vision

Exécuter depuis la racine du dépôt après la [configuration locale](../README.md). Les démos utilisent Tesseract avec la langue `eng`. Les fichiers produits vont dans `data/processed/` et restent locaux.

## Démontrer le parcours visuel dans Chrome

Préparer Python 3.11, Tesseract avec la langue `eng`, Node.js 24 et pnpm 11.25.0.
Placer le modèle ONNX `yolo26s-easysbc-ft-s0.onnx` de la
[release de Saber](https://github.com/rayanmzr/SBC-Vision/releases/tag/modeles-v1)
dans `models/releases/modeles-v1/`. Le lanceur vérifie son empreinte.

```sh
python3.11 -m venv .venv
.venv/bin/python -m pip install -c requirements.lock -e '.[vision,ocr,data,solver,capture,dev]'
(cd frontend && pnpm install --frozen-lockfile && pnpm build)
```

Lancer les deux services dans des terminaux séparés. Utiliser un nouveau dossier
`--directory` pour chaque validation qui doit repartir d’un inventaire vide.

```sh
.venv/bin/python simulator/serve.py
```

```sh
.venv/bin/python scripts/serve_simulator_api.py --directory data/processed/soutenance-neuve
```

Charger `frontend/dist` comme extension non empaquetée dans `chrome://extensions`.
Ouvrir le [simulateur](http://127.0.0.1:4317/) dans Chrome avec la disposition de
bureau en anglais. Le test utilise une fenêtre de 1 512 × 861 pixels.

1. Ouvrir **Club → Players**. Dans le popup, choisir **Simulateur local** et
   **Vision + OCR uniquement**, puis **Scanner mon club**.
2. Comparer les lignes incertaines avec leurs recadrages. Marquer le prêt et
   les deux joueurs de l’équipe active, puis **Enregistrer l’inventaire confirmé**.
3. Ouvrir un SBC vide. **Calculer la composition** affiche le terrain A1, les
   joueurs, le coût et les règles lues. Après relecture, **Placer cette équipe**
   remplit le terrain. La validation finale reste manuelle.

Pour rejouer les vérifications sur une base neuve, installer Chromium de
Playwright ou fournir le chemin de Chrome for Testing avec `--chrome`.

```sh
.venv/bin/python -m playwright install chromium
.venv/bin/python scripts/smoke_vision_inventory.py --output artifacts/soutenance-validation
```

Le test ouvre le vrai popup dans un profil temporaire. Les annotations fictives
servent uniquement à simuler les choix humains dans le formulaire et à contrôler
les versions effectivement placées. Le rapport vérifie les 43 observations,
les 42 exemplaires enregistrés, les trois SBC, la reprise après fermeture et
l’arrêt sans clic si le défi a changé. Les captures de l’aperçu et du résultat
se trouvent dans le dossier de sortie.

Pour présenter la chaîne, montrer une capture, son recadrage et la proposition
A1. Le détecteur de Saber repère les zones. L’OCR et le catalogue de Rayan
identifient les cartes, puis CP-SAT résout les règles à partir du JSON et de
l’inventaire confirmé. L’extension de Samy relie les étapes, affiche le résultat
et vérifie les actions de placement par recapture.

La démonstration valide le simulateur. Sur un compte EA autorisé, il reste à
vérifier la couverture du club, la lecture des prêts, les conditions et les
cases du SBC, puis la recherche et le placement sur une composition vide.

## Montrer le JSON de perception

Dans **Options de l'extension → Analyser**, envoyer la
[capture de démonstration](../data/fixtures/perception.synthetic.png) à l'API avec le
modèle chargé. Montrer les boîtes, les classes et les actions dans la réponse JSON.
Le [guide de déploiement](DEPLOYMENT.md#8-mesure-sur-cloud-run) donne les latences
observées avec cette capture sur Cloud Run.

Pour montrer le parcours sur EA, partir de l'accueil ou d'un SBC et lancer
**Scanner mon club** en mode **Vision + OCR uniquement**. Le scan ouvre Club → Players,
puis lit les cartes à partir des captures. Le [bilan d'évaluation](EVALUATION.md#sortie-json-sur-cinq-écrans-ea-rejoués)
donne les résultats et le périmètre des essais.

## Rejouer les SBC fictifs

```bash
python -m sbc_vision.sbc_engine demo
python -m sbc_vision.sbc_engine demo --complex
```

| Cas fictif | Composition | Achats | Valeur sacrifiée | Contrôle à montrer |
| --- | --- | ---: | ---: | --- |
| Simple | 3 joueurs, 5 conditions | 1 300 crédits | 800 crédits | Un exemplaire du club est retenu et deux achats sont suggérés. La seconde copie d’Alex reste protégée. |
| Complexe | 11 joueurs, 9 contraintes et une qualité minimale | 200 crédits | 900 crédits | 11 cartes or, 3 rares, 2 nationalités, 2 ligues et 3 clubs. Le vérificateur calcule 83 de note et 33 de collectif standard pour des minima de 83 et 30. |

Les deux démos partent d'images fictives avec régions annotées. L'OCR lit les régions, les choix simulés alimentent SQLite et CP-SAT construit une équipe dans le pool connu. Dans le cas complexe, la sélection simple ne renvoie pas d'équipe et CP-SAT prouve l'optimalité à 1 100 crédits. La note et le collectif sont calculés localement. Une comparaison avec EA exige une composition de référence observée dans la Web App.

Ouvrir `data/processed/pipeline_complex_demo/solution.json` et montrer `solution`, `shopping_list` et `verification`. L'orateur peut ensuite rejouer le contrôle sur la proposition sauvegardée.

```bash
python -m sbc_vision.sbc_engine check data/processed/pipeline_complex_demo/solution.json \
  --demo --db data/processed/pipeline_complex_demo/club.sqlite3
```

### Rejouer un refus de la proposition

Copier la base fictive du cas simple avant de protéger l'exemplaire qu'il avait sélectionné.

```bash
demo_dir=data/processed/pipeline_demo
cp "$demo_dir/club.sqlite3" "$demo_dir/club-protection-demo.sqlite3"
python -m sbc_vision.sbc_engine club --db "$demo_dir/club-protection-demo.sqlite3" protect demo-002
python -m sbc_vision.sbc_engine check "$demo_dir/solution.json" --demo \
  --db "$demo_dir/club-protection-demo.sqlite3" --output "$demo_dir/protection-check.json"
```

Le contrôle sort avec le code 2 et demande de recalculer la proposition, avec `club:demo-002` dans le détail. Cette vérification agit sur des fichiers de démonstration. La soumission dans la Web App reste une action manuelle.

## Mesurer l'OCR sur un lot indépendant

Le [test indépendant du 7 décembre](https://github.com/rayanmzr/SBC-Vision/issues/20)
couvre six captures de la Web App EA et 31 champs, avec des régions annotées à la main.
Le CER est de 1,5 %. Le test compte 26 champs exacts et quatre champs inconnus.
Les étapes ci-dessous permettent de refaire la mesure sur une autre session.

1. Figer le commit, la version de Tesseract, la langue `eng` et le seuil 0,75 avant de lire les résultats.
2. Préparer une nouvelle session de capture en lecture seule. Consigner le zoom, le viewport et la date. Prendre deux pages du club, deux fiches de carte et deux écrans de conditions de SBC, dont un avec plusieurs contraintes. Employer des écrans distincts des exemples de développement. Garder les captures et annotations hors de Git. Les fenêtres des deux fiches doivent permettre d'annoter la note, le nom et le poste.
3. Délimiter les régions puis transcrire tous les champs visibles du périmètre avant d'exécuter l'OCR. Inclure les notes de petite taille, les noms accentués et les conditions sur plusieurs lignes lorsqu'ils sont présents. Les fichiers de régions et de référence partagent les mêmes `capture_id`, `element_id` et `field`. Suivre les [formats du moteur](../src/sbc_vision/sbc_engine/README.md#mesurer-locr).
4. Exécuter la commande OCR pour chaque capture, réunir les rapports dans un tableau JSON, puis comparer ce tableau au tableau des annotations. Indiquer « régions manuelles » dans le bilan. Une mesure avec régions détectées exige un bilan séparé qui compte les régions manquées.
5. Présenter le nombre de captures, le nombre de champs, le CER, la proportion de champs exacts et la proportion de champs inconnus, ainsi que les erreurs par type de champ. Si les erreurs servent à modifier le pipeline, conserver ces chiffres comme diagnostic et réserver une nouvelle session pour le test.

```bash
lot=data/processed/ocr-test-ea
python -m sbc_vision.sbc_engine ocr "$lot/01.png" "$lot/01.regions.json" \
  --db "$lot/catalogue.sqlite3" --lang eng --min-confidence 0.75 --output "$lot/01.reading.json"
# Répéter pour chaque capture et écrire les rapports dans *.reading.json.
jq -s . "$lot"/*.reading.json > "$lot/readings.json"
python -m sbc_vision.sbc_engine evaluate --reading "$lot/readings.json" \
  --expected "$lot/expected.json" --min-confidence 0.75 --output "$lot/metrics.json"
```

Le [benchmark de détection](../notebooks/benchmark-v1.md) et les [rôles de l'équipe](TEAM.md) complètent la démonstration.
