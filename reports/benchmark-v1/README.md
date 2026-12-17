# Rapports bruts du benchmark de détection (v1)

Sorties d'origine de `sbc_vision.perception.evaluation`, produites les 19 et 20/11/2026 avec les
modèles de la release [`modeles-v1`](https://github.com/rayanmzr/SBC-Vision/releases/tag/modeles-v1) :
`evaluate` écrit `<modèle>/<jeu>/report.json`, `compare` écrit `compare/<a>-vs-<b>-<jeu>.json`
(écart apparié par bootstrap). Les tableaux de [`notebooks/benchmark-v1.md`](../../notebooks/benchmark-v1.md)
en sont tirés, et le notebook `04_evaluation.ipynb` les relit avec `SBC_REPORTS=reports/benchmark-v1`.

## Runs MLflow

Expérience `sbc-vision-detector`. La base, les artefacts des runs et leurs exports (paramètres,
tags, historique des métriques) sont dans la release
[`benchmark-v1`](https://github.com/rayanmzr/SBC-Vision/releases/tag/benchmark-v1).

| Modèle | Run MLflow | ID | Commit | Matériel | Durée |
| --- | --- | --- | --- | --- | --- |
| B · YOLO26s affiné sur WebUI | `yolo26s-webui-1280-s0` | `0826d0127009499abc79b6c9ae86e9ec` | `c2f5fa9` | L40S (Modal) | 3,9 h |
| B adapté (EasySBC) | `yolo26s-easysbc-ft-s0` | `d32526407d6743fcb8706e034b691ecc` | `c96a668` | L40S (Modal) | 0,5 h |

A (OpenCV + gradient boosting) a été entraînée sur CPU, hors MLflow : sa trace est
`opencv-gbdt-v1.train.json` dans la même release. Les deux runs portent `git_dirty=True` ; chacun
joint l'archive exacte de ses sources (`source/source.tar.gz`).

## Rapports

| Modèle | Jeu | Images | Seuil | mAP@0,5 classe | p50 | p95 |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| A | `val` | 500 | 0,81 | 0,322 | 150 ms | 447 ms |
| A | `val-with-duplicates` | 500 | 0,81 | 0,390 | 164 ms | 803 ms |
| A | `test` | 1000 | 0,81 | 0,283 | 166 ms | 496 ms |
| A | `ood` | 48 | 0,81 | 0,148 | 367 ms | 1029 ms |
| B | `val` | 500 | 0,30 | 0,605 | 374 ms | 761 ms |
| B | `val-with-duplicates` | 500 | 0,30 | 0,643 | 437 ms | 741 ms |
| B | `test` | 1000 | 0,30 | 0,539 | 430 ms | 1032 ms |
| B | `ood` | 48 | 0,30 | 0,340 | 402 ms | 654 ms |
| B | `near-val` | 7 | 0,23 | 0,255 | 346 ms | 483 ms |
| B | `near-test` | 16 | 0,23 | 0,084 | 551 ms | 776 ms |
| B adapté | `val` | 500 | 0,34 | 0,599 | 358 ms | 618 ms |
| B adapté | `test` | 1000 | 0,34 | 0,529 | 382 ms | 810 ms |
| B adapté | `ood` | 48 | 0,34 | 0,323 | 621 ms | 1175 ms |
| B adapté | `near-val` | 7 | 0,61 | 0,983 | 369 ms | 587 ms |
| B adapté | `near-test` | 16 | 0,61 | 0,959 | 389 ms | 578 ms |

- `val`, `test` : WebUI desktop, 500 et 1 000 sites, quasi-doublons retirés (dHash ≤ 18 bits).
  `val-with-duplicates` garde les quasi-doublons : il montre leur effet sur le score.
- `ood` : test manuel, 48 captures de 5 sites, annotations vérifiées à la main.
- `near-val`, `near-test` : pages EasySBC, du même site que l'adaptation (mesure optimiste).
- Seuil : meilleur F1 sur la validation du modèle (`val`, ou `near-val` pour les jeux EasySBC),
  repris tel quel sur les autres jeux. Il fixe les F1 et la matrice de confusion, pas le mAP.
- Latences : détecteur seul, sur CPU (AMD Ryzen 5 3600, machine partagée avec d'autres services),
  hors capture, réseau et OCR. Elles sont indicatives.

## Écarts avec les fichiers d'origine

Seul `detector.spec` change : le chemin du modèle sur la machine d'évaluation devient
`data/processed/models/<fichier>`, dossier par défaut des notebooks. Les fichiers sont ceux de
`modeles-v1` (mêmes SHA-256). Les prédictions image par image (`predictions.jsonl`, jusqu'à 13 Mo
par jeu) et les cartes D-RISE (314 Mo) ne sont pas publiées.
