"""Lancer l'API du club fictif sur 127.0.0.1:8027 avec YOLO, Tesseract et CP-SAT."""

import argparse
import hashlib
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path

import uvicorn

from sbc_vision.api.sbc_workspace import SIMULATOR_DATABASE_ID
from sbc_vision.sbc_engine.players import BASE_STATS, open_database, save_cards

ROOT = Path(__file__).resolve().parents[1]
MODEL = "yolo26s-easysbc-ft-s0.onnx"
MODEL_SHA256 = "ca7328d36a63f11c20c01ea6547cd388d3153e6f146fd9f5dc9a8b9257d25167"
SCENARIO_TIME = "2026-11-21T12:00:00+00:00"


def prepare(directory: Path):
    """Initialiser le catalogue, en laissant l'extension recenser les exemplaires possédés."""
    directory.mkdir(parents=True, exist_ok=True)
    database = directory / "simulator.sqlite3"
    challenge = directory / "simulator-challenge.json"
    items = json.loads((ROOT / "simulator/catalogue.json").read_text())["items"]
    versions = {}
    for item in items:
        key = item["card_id"]
        versions[key] = {
            "id": key,
            "base_id": item["base_id"],
            "name": item["name"],
            "rating": item["rating"],
            "positions": [item["position"]],
            "stats": {BASE_STATS[k]: v for k, v in item["stats"].items()},
            "nation_id": item["nation_id"],
            "league_id": item["league_id"],
            "club_id": item["club_id"],
            "card_level": item["quality"],
            "item_score": item["item_score"],
            "chemistry_kind": "standard" if item["rarity"] == "Base" else "unsupported",
            "is_rare": item["rarity"] != "Base",
            "is_totw": item["rarity"] == "Team of the Week",
            "prices": {"pc": item["value"], "ps": item["value"]},
            "source_url": f"urn:sbc-vision:synthetic:simulator:{key}",
            "observed_at": SCENARIO_TIME,
            # Ce scénario ne contient que les exemplaires identifiés par le scan du club.
            "untradeable": True,
        }

    if database.exists():
        # Contrôler l'identité de la base en lecture seule avant toute migration ou écriture.
        with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            if db.execute("PRAGMA application_id").fetchone()[0] != SIMULATOR_DATABASE_ID:
                raise ValueError(
                    "Cette base appartient à un autre espace. Choisir un autre dossier."
                )
    with closing(open_database(database)) as db:
        db.execute(f"PRAGMA application_id = {SIMULATOR_DATABASE_ID}")
        save_cards(db, list(versions.values()))
    # La règle ici est uniquement le défaut de l’espace. Le bouton SBC lit le défi affiché.
    challenge.write_text(
        json.dumps(
            {
                "data_kind": "synthetic",
                "price_reference_at": SCENARIO_TIME,
                "challenge": {
                    "positions": ["ST"],
                    "position_mode": "any",
                    "conditions": [{"metric": "players", "op": "exact", "value": 1}],
                    "card_level": "BRONZE",
                    "card_level_op": "min",
                    "market": "pc",
                    "budget": 0,
                },
            },
            indent=2,
        )
        + "\n"
    )
    return database.resolve(), challenge.resolve()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", type=Path, default=ROOT / "models/releases/modeles-v1" / MODEL)
    parser.add_argument("--directory", type=Path, default=ROOT / "data/processed/simulator")
    args = parser.parse_args()
    if not args.model.is_file():
        parser.error(f"Modèle introuvable. Passer --model avec le chemin de {MODEL}.")
    with args.model.open("rb") as model:
        if hashlib.file_digest(model, "sha256").hexdigest() != MODEL_SHA256:
            parser.error(f"Le modèle doit correspondre à {MODEL} de la release modeles-v1.")
    database, challenge = prepare(args.directory)
    os.environ.update(
        SBC_ENGINE_MODE="simulator",
        SBC_ENGINE_DATABASE=str(database),
        SBC_ENGINE_CHALLENGE=str(challenge),
        SBC_PERCEPTION_MODE="detector",
        SBC_DETECTOR=f"yolo:{args.model.resolve()}",
        SBC_DETECTION_THRESHOLD="0.61",
        SBC_OCR_MODE="tesseract-regions",
        SBC_OCR_LANG="eng",
        SBC_CARD_LAYOUT="club-list",
    )
    uvicorn.run("sbc_vision.api.main:app", host="127.0.0.1", port=8027)


if __name__ == "__main__":
    main()
