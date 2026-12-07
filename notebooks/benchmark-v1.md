# Résultats du benchmark de détection

A est la baseline OpenCV + gradient boosting. B est YOLO26s affiné sur WebUI. B adapté est le
même détecteur affiné ensuite pour reconnaître les cartes et les emplacements. Le mAP par
classe distingue les boutons des liens. Le mAP par action regroupe notamment ces deux classes
sous l'action `click`. Le F1 ci-dessous mesure la détection par classe au seuil choisi sur la
validation (IoU ≥ 0,5). Les latences couvrent le détecteur sur CPU et excluent la capture, le
réseau et l'OCR.

| Jeu | Modèle | mAP@0,5 classe | mAP@0,5 action | F1 détection | p50 |
| --- | --- | ---: | ---: | ---: | ---: |
| WebUI validation · 500 sites | A | 0,322 | 0,330 | 0,39 | 150 ms |
| WebUI validation · 500 sites | B | 0,605 | 0,631 | 0,66 | 374 ms |
| WebUI test · 1 000 sites | A | 0,283 | 0,299 | 0,38 | 166 ms |
| WebUI test · 1 000 sites | B | 0,539 | 0,620 | 0,64 | 430 ms |
| WebUI test · 1 000 sites | B adapté | 0,529 | 0,598 | — | — |
| Test manuel · 48 captures, 5 sites | A | 0,148 | 0,201 | 0,23 | 367 ms |
| Test manuel · 48 captures, 5 sites | B | 0,340 | 0,313 | 0,36 | 402 ms |
| Test manuel · 48 captures, 5 sites | B adapté | 0,323 | — | — | — |
| EasySBC · 16 pages du même site | B | 0,084 | 0,157 | — | — |
| EasySBC · 16 pages du même site | B adapté | 0,959 | 0,958 | — | — |

Les p50 proviennent des sorties enregistrées dans le [notebook d'origine au commit 5c34bee](https://github.com/rayanmzr/SBC-Vision/blob/5c34bee/notebooks/04_evaluation.ipynb).
Le [rapport de vision](../docs/VISION.md) cite aussi une mesure A en validation à 231 ms p50 et
732 ms p95. Les p95 comparables pour l'ensemble du tableau restent à récupérer dans les rapports
bruts. Les tirets indiquent les mesures absentes des résultats publiés.

| AP@0,5 sur WebUI test | Champ | Lien | Case à cocher | Bouton | Menu |
| --- | ---: | ---: | ---: | ---: | ---: |
| A | 0,56 | 0,31 | 0,37 | 0,17 | 0,01 |
| B | 0,87 | 0,63 | 0,46 | 0,39 | 0,34 |

| Test manuel · mAP@0,5 classe de B | Grafana | LDLC | Nature & Découvertes | Service Public | Airbnb |
| --- | ---: | ---: | ---: | ---: | ---: |
| Score | 0,52 | 0,51 | 0,44 | 0,42 | 0,08 |

- **Même test WebUI.** Le gain apparié de B sur A en mAP par classe est de 0,26
  (IC 95 % [0,22 ; 0,30]). Les quasi-doublons sont écartés. Les annotations WebUI, issues du
  code des pages, peuvent manquer des éléments visibles ou mélanger des classes.
- **Test manuel.** Deux pages vides ont été retirées des 50 prévues. Sur cinq sites, l'IC à
  95 % du gain par classe recouvre zéro ([−0,02 ; 0,38]). Sur Airbnb, le modèle ne retrouve
  que 12 des 240 boutons du calendrier.
- **Adaptation EasySBC.** Les 25 pages d'entraînement, 7 de validation et 16 de test partagent
  les gabarits d'un même site. La mesure concerne ce site historique. La Web App EA reste la
  cible de l'extension et demande un test indépendant.
- **Explications.** D-RISE masque des régions de l'image puis mesure lesquelles stabilisent
  une détection. Le notebook montre les cartes de chaleur d'un bouton et d'un lien. TreeSHAP
  attribue la décision de la baseline à ses caractéristiques, par exemple un fond clair et
  une zone allongée pour un bouton pris pour un champ. Le rapport détaille ces cas et la baisse
  de qualité de classification en validation pendant l'entraînement.

La comparaison reprend les mesures existantes. Les [poids publiés et leurs empreintes](https://github.com/rayanmzr/SBC-Vision/releases/tag/modeles-v1)
permettent de rejouer une inférence. Pour recalculer les scores, il faut les captures et annotations
d'origine ou les rapports JSON pour recalculer les tableaux. Le [notebook d'entraînement](03_entrainement.ipynb)
indique où chercher les runs MLflow.
