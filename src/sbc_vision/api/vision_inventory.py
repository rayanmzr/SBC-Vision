"""Validation humaine des pistes visuelles ; aucune image ne part au solveur."""

import hashlib
import json
from collections import Counter
from contextlib import closing
from datetime import UTC, datetime
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from sbc_vision.contracts.ocr import VisionFrame
from sbc_vision.sbc_engine.models import CardObservation
from sbc_vision.sbc_engine.players import BASE_STATS


class VisionChoice(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    card_id: int | None = Field(default=None, gt=0)
    status: Literal["available", "keep", "active", "loan", "excluded"]
    manual: bool = False


class VisionConfirmation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    expected_revision: str = Field(pattern="^[0-9a-f]{64}$")
    choices: dict[str, VisionChoice] = Field(min_length=1, max_length=10000)
    confirmed: Literal[True]


def error(status, code, message):
    return HTTPException(status, detail={"code": code, "message": message})


def load_scan(db, scan_id):
    exists = db.execute("SELECT 1 FROM sqlite_master WHERE name='vision_scans'").fetchone()
    row = (
        db.execute("SELECT data FROM vision_scans WHERE id=?", (scan_id,)).fetchone()
        if exists
        else None
    )
    if not row:
        raise error(404, "vision_scan_missing", "Ce relevé visuel est absent.")
    return json.loads(row[0])


def stats_for(card):
    keys = list(BASE_STATS)[6:] if card["positions"][0] == "GK" else list(BASE_STATS)[:6]
    return {k: card.get("stats", {}).get(BASE_STATS[k]) for k in keys}


def option(card):
    return {
        k: card.get(k)
        for k in ("id", "name", "rating", "positions", "nation_id", "league_id", "club_id")
    } | {"stats": stats_for(card)}


def review(service, scan_id, query=""):
    document, challenge, _ = service.challenge_document()
    with closing(service.players.open_database(service.config.database)) as db:
        db.execute("BEGIN")
        report = load_scan(db, scan_id)
        revision, _ = service.read_state(db, document, challenge, service.reference_time(document))
        catalogue = [json.loads(r[0]) for r in db.execute("SELECT data FROM cards ORDER BY id")]
        known = service.players.list_items(db)
    suggestions, selected = {}, set()
    for track in (report.get("tracking") or {}).get("tracks", []):
        stats = track.get("ocr_fields", {}).get("stats", {}).get("value")
        ids = list(track["candidate_ids"])
        if isinstance(stats, dict) and len(stats) == 6:
            ids += [c["id"] for c in catalogue if stats_for(c) == stats]
        suggestions[track["id"]] = list(dict.fromkeys(ids))
        selected.update(ids)
    normalized = service.players.normalize_name(query)
    if normalized:
        selected.update(
            c["id"]
            for c in [
                c
                for c in catalogue
                if any(
                    normalized in service.players.normalize_name(n)
                    for n in [c["name"], *c.get("aliases", [])]
                )
                or str(c["id"]) == query.strip()
            ][:30]
        )
    return {
        "revision": revision,
        "inventory_count": len(known),
        "protected_ids": sorted({c["card_id"] for c in known if c["protected"]}),
        "options": [option(c) for c in catalogue if c["id"] in selected],
        "suggestions": suggestions,
        "confirmation": report.get("confirmation"),
    }


def confirm(service, scan_id, request: VisionConfirmation):
    if service.config.mode != "local" and not service.config.simulator:
        raise error(409, "vision_local_only", "La confirmation exige une base locale.")
    document, challenge, _ = service.challenge_document()
    choices = {k: v.model_dump() for k, v in request.choices.items()}
    with closing(service.players.open_database(service.config.database)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        report = load_scan(db, scan_id)
        revision, _ = service.read_state(db, document, challenge, service.reference_time(document))
        if report.get("inventory_updated"):
            # Un nouvel envoi après fermeture du popup ne réimporte pas des cartes utilisées.
            if report["confirmation"]["choices"] == choices:
                return report
            raise error(
                409,
                "vision_already_imported",
                "Ce relevé est déjà enregistré. Effectuer un nouveau scan.",
            )
        service.require_revision(revision, request.expected_revision)
        tracking = report.get("tracking") or {}
        tracks = tracking.get("tracks", [])
        if not report.get("complete") or not tracking.get("complete") or not tracks:
            raise error(422, "vision_incomplete", "Un parcours visuel complet est nécessaire.")
        if set(choices) != {t["id"] for t in tracks} or len(tracks) != len(choices):
            raise error(
                422,
                "vision_choices_incomplete",
                "Vérifier chaque ligne, y compris les prêts et les exclusions.",
            )
        if db.execute(
            "SELECT 1 FROM club_items WHERE instance_id NOT LIKE 'dom:%' "
            "AND instance_id NOT LIKE 'vision:%' LIMIT 1"
        ).fetchone():
            raise error(
                409,
                "manual_inventory_present",
                "Rapprocher les exemplaires ajoutés manuellement avant de remplacer le comptage.",
            )
        directory = service.config.database.parent / "vision_proof"
        try:
            for identifier in report["capture_ids"]:
                key = hashlib.sha256(identifier.encode()).hexdigest()
                frame = VisionFrame.model_validate_json((directory / f"{key}.json").read_text())
                if (
                    frame.capture_id != identifier
                    or hashlib.sha256((directory / f"{key}.png").read_bytes()).hexdigest()
                    != frame.image_sha256
                ):
                    raise ValueError("Preuve modifiée")
        except (OSError, ValueError) as exc:
            raise error(
                422,
                "vision_proof_changed",
                "Une capture du relevé est absente ou modifiée. Relancer le scan.",
            ) from exc
        catalogue = {
            r["id"]: json.loads(r["data"]) for r in db.execute("SELECT id,data FROM cards")
        }
        protected = {c["card_id"] for c in service.players.list_items(db) if c["protected"]}
        counts, cards, items = Counter(), [], []
        now = datetime.now(UTC).isoformat()
        for track in tracks:
            choice = request.choices[track["id"]]
            if choice.card_id is not None and choice.card_id not in catalogue:
                raise error(
                    422, "vision_card_missing", "La version sélectionnée est absente du catalogue."
                )
            if choice.status in {"loan", "excluded"}:
                continue
            if choice.card_id is None:
                raise error(
                    422,
                    "vision_card_required",
                    "Choisir une version pour chaque carte conservée dans l'inventaire.",
                )
            if track["candidate_ids"] != [choice.card_id] and not choice.manual:
                raise error(
                    422,
                    "vision_correction_required",
                    "Confirmer manuellement la correction de cette version.",
                )
            card = catalogue[choice.card_id]
            # Identité de catalogue confirmée par l'utilisateur ; les mesures OCR restent intactes.
            reading = CardObservation(
                capture_id=scan_id,
                element_id=track["id"],
                name=card["name"],
                rating=card["rating"],
                position=card["positions"][0],
                stats={k: v for k, v in stats_for(card).items() if v is not None},
                **{
                    k: card.get(k)
                    for k in ("club_id", "league_id", "nation_id", "rare_type", "is_rare")
                },
            ).model_dump()
            counts[choice.card_id] += 1
            items.append(
                (
                    f"vision:{choice.card_id}:{counts[choice.card_id]}",
                    choice.card_id,
                    choice.status in {"keep", "active"} or choice.card_id in protected,
                    None,
                    f"vision:{scan_id}:{track['id']}",
                    now,
                    None,
                )
            )
            cards.append(
                {
                    "reading": reading,
                    "candidate_ids": [choice.card_id],
                    "loan": False,
                    "active": choice.status == "active",
                    "identity_source": "human_catalogue",
                }
            )
        if not items:
            raise error(
                422,
                "vision_inventory_empty",
                "Aucune carte disponible ou protégée n'a été confirmée.",
            )
        receipt = {
            "choices": choices,
            "recorded_at": now,
            "items": len(items),
            "protected": sum(bool(i[2]) for i in items),
            "loans": sum(c.status == "loan" for c in request.choices.values()),
            "excluded": sum(c.status == "excluded" for c in request.choices.values()),
        }
        canonical = {
            "observation": {"capture_id": scan_id},
            "report": {
                "source": "vision",
                "inventory_updated": True,
                "cards": cards,
                "protection_policy": "active_squad",
            },
        }
        service.players.save_inventory_snapshot(db, canonical)
        db.execute(
            "DELETE FROM club_items WHERE instance_id LIKE 'dom:%' OR instance_id LIKE 'vision:%'"
        )
        db.executemany("INSERT INTO club_items VALUES (?, ?, ?, ?, ?, ?, ?)", items)
        report.update(inventory_updated=True, confirmation=receipt)
        db.execute("UPDATE vision_scans SET data=? WHERE id=?", (json.dumps(report), scan_id))
    return report
