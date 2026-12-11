"""Adaptateur HTTP du moteur SBC de Rayan, sans capture ni action sur EA."""

import base64
import hashlib
import importlib.util
import json
import os
import sqlite3
from collections import defaultdict
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from threading import BoundedSemaphore
from time import monotonic
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from sbc_vision.contracts.ocr import OcrAnalysisResponse, VisionFrame
from sbc_vision.sbc_engine.models import STATS_UNCERTAIN, Candidate, CardObservation, Challenge

from . import vision_inventory

router = APIRouter(prefix="/api/v1/sbc", tags=["sbc"])
solve_slot = BoundedSemaphore(1)
MAX_BUDGET = 1_000_000_000
SIMULATOR_DATABASE_ID = int.from_bytes(b"SBCS", "big")


@dataclass(frozen=True)
class SbcConfig:
    database: Path
    challenge_path: Path | None
    mode: Literal["demo", "local"]
    simulator: bool = False


class WorkspaceSnapshot(BaseModel):
    mode: Literal["demo", "local"]
    revision: str
    price_reference_at: str
    items: list[Candidate]
    challenge: Challenge | None
    challenge_issues: list[str]
    protection_policy: Literal["preserve", "active_squad"] = "preserve"
    active_squad_keys: list[str] = Field(default_factory=list)
    inventory_source: Literal["dom", "vision"] | None = None
    inventory_scan_id: str | None = None


class ProtectionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    instance_id: str = Field(min_length=1, max_length=256)
    protected: bool
    expected_revision: str = Field(pattern="^[0-9a-f]{64}$")


class SolveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    expected_revision: str = Field(pattern="^[0-9a-f]{64}$")
    budget: int | None = Field(default=None, ge=0, le=1_000_000_000)
    max_card_value: int | None = Field(default=None, gt=0, le=1_000_000_000)
    seconds: float = Field(default=3.0, gt=0, le=30)
    prefer_club: bool = False
    club_price_tolerance: int | None = Field(default=None, ge=0, le=1_000_000_000)
    automatic_limits: bool = False
    challenge: Challenge | None = None


class SbcReadingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    source: Literal["dom", "vision"]
    requirements: str = Field(min_length=1, max_length=16000)
    positions: list[str] = Field(min_length=1, max_length=11)
    market: Literal["pc", "ps"] = "pc"
    budget: int = Field(default=MAX_BUDGET, ge=0, le=MAX_BUDGET)


class InventoryChoice(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    instance_id: str = Field(min_length=1, max_length=256)
    card_id: int = Field(gt=0)
    protected: bool = True


class InventoryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision: str = Field(pattern="^[0-9a-f]{64}$")
    report: OcrAnalysisResponse
    choices: dict[str, InventoryChoice]
    confirmed: Literal[True]


class DomCard(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    reading: CardObservation
    visible: bool
    loan: bool
    active: bool | None = None
    rarity: str | None = Field(default=None, max_length=100)


class ClubPage(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    cards: list[DomCard] = Field(min_length=1, max_length=100)
    has_previous: bool
    has_next: bool
    ocr: OcrAnalysisResponse | None = None
    ocr_error: str | None = Field(default=None, max_length=500)


class ClubScanRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    capture_id: str = Field(min_length=1, max_length=128)
    pages: list[ClubPage] = Field(min_length=1, max_length=500)
    complete: bool
    confirmed: bool = False
    protection_policy: Literal["preserve", "active_squad"] = "preserve"
    expected_revision: str = Field(pattern="^[0-9a-f]{64}$")


class VisionMove(BaseModel):
    model_config = ConfigDict(extra="forbid")
    capture_id: str = Field(min_length=1, max_length=128)
    action: Literal["club", "players", "previous", "next", "up", "down"]


class VisionScanRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    capture_ids: list[str] = Field(min_length=1, max_length=500)
    complete: bool
    actions: list[VisionMove] = Field(default_factory=list, max_length=1000)


class PlacementCard(BaseModel):
    slot: int = Field(ge=0, le=10)
    candidate_key: str
    card_id: int = Field(gt=0)
    reading: CardObservation


class PlacementPlan(BaseModel):
    cards: list[PlacementCard] = Field(max_length=11)
    issues: list[str]


class SolveResponse(BaseModel):
    mode: Literal["demo", "local"]
    revision: str
    report: dict
    placement: PlacementPlan | None = None


def fail(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message})


def get_sbc_config() -> SbcConfig | None:
    mode, database = os.getenv("SBC_ENGINE_MODE"), os.getenv("SBC_ENGINE_DATABASE")
    if mode not in {"demo", "local", "simulator"} or not database:
        return None
    challenge = os.getenv("SBC_ENGINE_CHALLENGE")
    return SbcConfig(
        database=Path(database).expanduser().resolve(),
        challenge_path=Path(challenge).expanduser().resolve() if challenge else None,
        mode="demo" if mode == "simulator" else mode,
        simulator=mode == "simulator",
    )


def sbc_available(config: SbcConfig | None) -> bool:
    if config and config.simulator:
        # Les preuves et les scans doivent rester attachés à la base du scénario.
        try:
            with closing(sqlite3.connect(config.database.as_uri() + "?mode=ro", uri=True)) as db:
                if db.execute("PRAGMA application_id").fetchone()[0] != SIMULATOR_DATABASE_ID:
                    return False
        except sqlite3.Error:
            return False
    return bool(
        config
        and config.database.is_file()
        and all(importlib.util.find_spec(name) for name in ("httpx", "bs4", "ortools"))
    )


class SbcWorkspace:
    def __init__(self, config: SbcConfig):
        if not sbc_available(config):
            raise fail(
                503, "sbc_unavailable", "Configurer la base et installer les options data,solver."
            )
        from sbc_vision.sbc_engine import players, solver

        self.config, self.players, self.solver = config, players, solver

    def challenge_document(self) -> tuple[dict, Challenge | None, list[str]]:
        path = self.config.challenge_path
        if path is None or not path.is_file():
            return {}, None, ["Aucun fichier de conditions n'est configuré."]
        try:
            if path.stat().st_size > 2 * 1024 * 1024:
                raise ValueError("size")
            document = json.loads(path.read_text())
            if not isinstance(document, dict):
                raise ValueError("object expected")
            if document.get("ready") is False:
                return document, None, ["Les conditions OCR doivent être confirmées."]
            challenge = Challenge.model_validate(document.get("challenge", document))
            return document, challenge, []
        except (OSError, ValueError, ValidationError) as exc:
            raise fail(
                503, "invalid_sbc_configuration", "Le fichier de conditions est invalide."
            ) from exc

    def reference_time(self, document: dict) -> datetime:
        if self.config.mode == "local":
            return datetime.now(UTC)
        try:
            if document.get("data_kind") != "synthetic":
                raise ValueError("synthetic marker missing")
            reference = datetime.fromisoformat(document["price_reference_at"])
            if reference.tzinfo is None:
                raise ValueError("timezone missing")
            return reference
        except (ValueError, KeyError, TypeError) as exc:
            raise fail(
                503,
                "invalid_demo",
                "La démo exige des conditions et une date fictives identifiées.",
            ) from exc

    def read_state(self, db, document, challenge, reference):
        cards = [
            dict(row) for row in db.execute("SELECT id,data,observed_at FROM cards ORDER BY id")
        ]
        items = self.players.list_items(db)
        synthetic = [
            json.loads(card["data"])["source_url"].startswith("urn:sbc-vision:synthetic:")
            for card in cards
        ]
        if (self.config.mode == "demo" and (not synthetic or not all(synthetic))) or (
            self.config.mode == "local" and any(synthetic)
        ):
            raise fail(
                503,
                "data_mode_mismatch",
                "La provenance de la base ne correspond pas au mode configuré.",
            )
        pool = self.load_pool(db, challenge.market if challenge else "pc", reference)
        # La péremption d'un prix change aussi la révision, sans recopier les règles du moteur.
        serialized = json.dumps(
            {
                "cards": cards,
                "items": items,
                "challenge": document,
                "values": [(card.key, card.value) for card in pool],
                "scan": self.scan_document(db),
            },
            sort_keys=True,
        )
        return hashlib.sha256(serialized.encode()).hexdigest(), pool

    def load_pool(self, db, market, reference):
        return self.players.load_pool(
            db, market, now=reference, keep_owned_estimates=self.config.mode == "local"
        )

    @staticmethod
    def scan_document(db):
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='inventory_state'").fetchone():
            row = db.execute("SELECT data FROM inventory_state WHERE id=1").fetchone()
            if row:
                return json.loads(row[0])
        exists = db.execute("SELECT 1 FROM sqlite_master WHERE name='club_scans'").fetchone()
        row = (
            db.execute("SELECT data FROM club_scans ORDER BY rowid DESC LIMIT 1").fetchone()
            if exists
            else None
        )
        return json.loads(row[0]) if row else None

    def placement_plan(self, db, report):
        """Fournir les empreintes du dernier scan, jamais une autorisation d'échange."""
        if report["solution"]["status"] not in {"optimal", "feasible"}:
            return None
        if report["challenge"]["mode"] != "squad":
            return {
                "cards": [],
                "issues": ["Le placement prend uniquement en charge une composition d'équipe."],
            }
        issues, cards = [], []
        selected = {c["key"]: c for c in report["selected_candidates"]}
        scan = self.scan_document(db)
        if (self.config.mode != "local" and not self.config.simulator) or not (
            scan and scan["report"]["inventory_updated"] and not scan.get("placement_pending")
        ):
            return {
                "cards": [],
                "issues": ["Scanner et confirmer le club réel avant le placement."],
            }
        observed = scan["report"]["cards"]
        source = f"{scan['report'].get('source', 'dom')}:{scan['observation']['capture_id']}:"
        for assignment in report["solution"]["assignments"]:
            candidate = selected[assignment["candidate_key"]]
            if not candidate["owned"]:
                issues.append(f"À acheter manuellement : {candidate['name']}.")
                continue
            item = db.execute(
                "SELECT * FROM club_items WHERE instance_id=?", (candidate["key"][5:],)
            ).fetchone()
            copies = db.execute(
                "SELECT COUNT(*) FROM club_items WHERE card_id=?", (candidate["card_id"],)
            ).fetchone()[0]
            match = [
                c
                for c in observed
                if item and item["source_observation"] == source + c["reading"]["element_id"]
            ]
            reading = match[0]["reading"] if len(match) == 1 else None
            if (
                not item
                or item["protected"]
                or (match and match[0].get("active"))
                or copies != 1
                or not reading
                or match[0]["loan"]
                or match[0]["candidate_ids"] != [candidate["card_id"]]
                or len(reading.get("stats", {})) != 6
                or not all(
                    reading.get(k) for k in ("position", "nation_id", "league_id", "club_id")
                )
                or [
                    c["id"]
                    for c in self.players.find_dom_candidates(
                        db, CardObservation.model_validate(reading), match[0].get("rarity")
                    )
                ]
                != [candidate["card_id"]]
            ):
                issues.append(f"Exemplaire à vérifier : {candidate['name']}.")
                continue
            cards.append({**assignment, "card_id": candidate["card_id"], "reading": reading})
        # Un plan partiel ne démarre jamais un remplissage partiel silencieux.
        return {"cards": [] if issues else cards, "issues": issues}

    @staticmethod
    def require_revision(actual: str, expected: str):
        if actual != expected:
            raise fail(
                409,
                "workspace_changed",
                "L'inventaire, les prix ou les conditions ont changé. Recharger et recalculer.",
            )

    def snapshot(self) -> WorkspaceSnapshot:
        document, challenge, issues = self.challenge_document()
        reference = self.reference_time(document)
        with closing(self.players.open_database(self.config.database)) as db:
            db.execute("BEGIN")
            revision, pool = self.read_state(db, document, challenge, reference)
            scan = self.scan_document(db)
        active_versions = {
            version
            for c in (scan or {}).get("report", {}).get("cards", [])
            if c.get("active")
            for version in c["candidate_ids"]
        }
        return WorkspaceSnapshot(
            mode=self.config.mode,
            revision=revision,
            price_reference_at=reference.isoformat(),
            items=[card for card in pool if card.owned],
            challenge=challenge,
            challenge_issues=issues,
            protection_policy=(scan or {}).get("report", {}).get("protection_policy", "preserve"),
            active_squad_keys=[c.key for c in pool if c.owned and c.card_id in active_versions],
            inventory_source=(scan or {}).get("report", {}).get("source"),
            inventory_scan_id=(scan or {}).get("observation", {}).get("capture_id"),
        )

    def protect(self, request: ProtectionRequest) -> WorkspaceSnapshot:
        document, challenge, _ = self.challenge_document()
        reference = self.reference_time(document)
        with closing(self.players.open_database(self.config.database)) as db:
            db.execute("BEGIN IMMEDIATE")
            revision, _ = self.read_state(db, document, challenge, reference)
            self.require_revision(revision, request.expected_revision)
            scan = self.scan_document(db)
            active_versions = {
                version
                for c in (scan or {}).get("report", {}).get("cards", [])
                if c.get("active")
                for version in c["candidate_ids"]
            }
            item = db.execute(
                "SELECT card_id FROM club_items WHERE instance_id=?", (request.instance_id,)
            ).fetchone()
            if not request.protected and item and item["card_id"] in active_versions:
                raise fail(
                    409,
                    "active_squad_card",
                    "Ce joueur appartient à ton équipe active ; il reste protégé.",
                )
            if not db.execute(
                "SELECT 1 FROM club_items WHERE instance_id=?", (request.instance_id,)
            ).fetchone():
                raise fail(
                    404, "item_not_found", "Cet exemplaire n'est pas présent dans l'inventaire."
                )
            self.players.set_protected(db, request.instance_id, request.protected)
        return self.snapshot()

    def record(self, request: InventoryRequest) -> WorkspaceSnapshot:
        document, challenge, _ = self.challenge_document()
        reference = self.reference_time(document)
        with closing(self.players.open_database(self.config.database)) as db:
            db.execute("BEGIN IMMEDIATE")
            revision, _ = self.read_state(db, document, challenge, reference)
            self.require_revision(revision, request.expected_revision)
            try:
                self.players.confirm_readings(
                    db,
                    request.report.model_dump(),
                    {k: v.model_dump() for k, v in request.choices.items()},
                    confirmed=True,
                )
            except (ValueError, KeyError, TypeError) as exc:
                raise fail(
                    422,
                    "invalid_inventory_choice",
                    "Relire la carte, sa version et son identifiant d'exemplaire.",
                ) from exc
        return self.snapshot()

    def solve(self, request: SolveRequest) -> SolveResponse:
        if not solve_slot.acquire(blocking=False):
            raise fail(429, "solver_busy", "Un calcul est déjà en cours. Réessayer après sa fin.")
        try:
            document, configured, _ = self.challenge_document()
            challenge = request.challenge or configured
            if challenge is None:
                raise fail(
                    409,
                    "challenge_uncertain",
                    "Les conditions du SBC doivent être relues avant le calcul.",
                )
            preferences = {
                key: getattr(request, key)
                for key in ("budget", "max_card_value")
                if getattr(request, key) is not None
            }
            if request.automatic_limits:
                preferences = {"budget": MAX_BUDGET, "max_card_value": None}
            challenge = Challenge.model_validate({**challenge.model_dump(), **preferences})
            reference = self.reference_time(document)
            with closing(self.players.open_database(self.config.database)) as db:
                db.execute("BEGIN")
                revision, _ = self.read_state(db, document, configured, reference)
                self.require_revision(revision, request.expected_revision)
                pool = self.load_pool(db, challenge.market, reference)
            started = monotonic()
            # Chercher d'abord un remplissage sans achat, sous les mêmes limites de valeur.
            club = [c for c in pool if c.owned and not c.protected]
            outcome = (
                self.solver.solve(
                    challenge, club, seconds=request.seconds / 2, prefer_low_rating=True
                )
                if request.prefer_club and club and not request.automatic_limits
                else None
            )
            club_only = outcome is not None and outcome.status in {"optimal", "feasible"}
            tolerance = request.club_price_tolerance
            market_keys = (
                {
                    c.key
                    for c in self.solver.eligible(challenge, pool)
                    if not c.owned and c.value <= challenge.budget
                }
                if club_only and tolerance is not None
                else set()
            )
            if not club_only or market_keys:
                mixed = self.solver.solve(
                    challenge,
                    pool,
                    seconds=max(0.001, request.seconds - (monotonic() - started)),
                    club_price_tolerance=tolerance or 0,
                    minimize_card_ceiling=request.automatic_limits,
                )
                if not club_only or (
                    mixed.total_cost is not None
                    and self.solver.priority_cost(
                        mixed.total_cost,
                        sum(a.candidate_key in market_keys for a in mixed.assignments),
                        tolerance or 0,
                    )
                    < self.solver.priority_cost(outcome.total_cost, 0, tolerance or 0)
                ):
                    outcome, club_only = mixed, False
            outcome = outcome.model_copy(update={"elapsed_seconds": monotonic() - started})
            selected_keys = {a.candidate_key for a in outcome.assignments}
            selected = [card for card in pool if card.key in selected_keys]
            if request.automatic_limits and outcome.purchase_cost is not None:
                # Ces valeurs décrivent l'équipe retenue, sans imposer des plafonds à la recherche.
                challenge = challenge.model_copy(
                    update={
                        "budget": outcome.purchase_cost,
                        "max_card_value": max((card.value for card in selected), default=None),
                    }
                )
            report = {
                "challenge": challenge.model_dump(),
                "price_reference_at": reference.isoformat(),
                "solution": outcome.model_dump(),
                "selected_candidates": [card.model_dump() for card in selected],
                "verification": self.solver.verification(challenge, pool, outcome),
                "shopping_list": self.solver.shopping_list(challenge, pool, outcome),
                "data_kind": "synthetic" if self.config.mode == "demo" else "local",
                "selection_scope": "club" if club_only else "club_and_market",
                "selection_priority": "rating_then_value"
                if club_only and challenge.position_mode == "any"
                else "value",
            }
            latest_document, latest_challenge, _ = self.challenge_document()
            latest_reference = self.reference_time(latest_document)
            with closing(self.players.open_database(self.config.database)) as db:
                db.execute("BEGIN")
                latest_revision, current = self.read_state(
                    db, latest_document, latest_challenge, latest_reference
                )
                self.require_revision(latest_revision, revision)
                current = self.load_pool(db, challenge.market, latest_reference)
                placement = self.placement_plan(db, report)
            if (
                outcome.status in {"optimal", "feasible"}
                and not self.solver.recheck(report, current)["valid"]
            ):
                raise fail(
                    409,
                    "proposal_expired",
                    "Les données de la proposition ont expiré pendant le calcul.",
                )
            return SolveResponse(
                mode=self.config.mode, revision=revision, report=report, placement=placement
            )
        finally:
            solve_slot.release()

    def record_scan(self, request: ClubScanRequest) -> dict:
        if self.config.mode != "local" and not self.config.simulator:
            raise fail(409, "local_inventory_required", "Le scan EA exige une base en mode local.")
        document, challenge, _ = self.challenge_document()
        observation = request.model_dump(exclude={"expected_revision", "confirmed"})
        with closing(self.players.open_database(self.config.database)) as db:
            if request.complete and not request.confirmed:
                # Charger les preuves publiques avant la transaction qui confirme l'inventaire.
                revision, _ = self.read_state(
                    db, document, challenge, self.reference_time(document)
                )
                self.require_revision(revision, request.expected_revision)
                self.players.refresh_dom_rosters(db, observation)
            db.execute("BEGIN IMMEDIATE")
            revision, _ = self.read_state(db, document, challenge, self.reference_time(document))
            self.require_revision(revision, request.expected_revision)
            try:
                report = self.players.save_dom_scan(
                    db,
                    observation,
                    confirmed=request.confirmed,
                )
            except ValueError as exc:
                raise fail(422, "invalid_club_scan", str(exc)) from exc
        return {**report, "expected_revision": self.snapshot().revision}

    def record_vision(self, request: VisionScanRequest):
        if self.config.mode != "local" and not self.config.simulator:
            raise fail(409, "vision_local_only", "Les preuves vision utilisent une base locale.")
        if len(set(request.capture_ids)) != len(request.capture_ids):
            raise fail(422, "vision_replayed", "Une capture ne peut pas servir deux fois.")
        with closing(self.players.open_database(self.config.database)) as db:
            exists = db.execute("SELECT 1 FROM sqlite_master WHERE name='vision_scans'").fetchone()
            row = (
                db.execute(
                    "SELECT data FROM vision_scans WHERE id=?", (request.capture_ids[0],)
                ).fetchone()
                if exists
                else None
            )
            if row and json.loads(row[0]).get("inventory_updated"):
                raise fail(
                    409,
                    "vision_already_imported",
                    "Ce relevé est déjà enregistré. Effectuer un nouveau scan.",
                )
        frames, cards, uncertain = {}, {}, 0
        directory = self.config.database.parent / "vision_proof"
        for identifier in request.capture_ids:
            key = hashlib.sha256(identifier.encode()).hexdigest()
            try:
                frame = VisionFrame.model_validate_json((directory / f"{key}.json").read_text())
                data = (directory / f"{key}.png").read_bytes()
            except (OSError, ValueError) as error:
                raise fail(
                    422, "vision_proof_missing", "Une capture vision vérifiable est absente."
                ) from error
            if (
                frame.capture_id != identifier
                or hashlib.sha256(data).hexdigest() != frame.image_sha256
            ):
                raise fail(
                    422, "vision_proof_changed", "La preuve image ne correspond plus au relevé."
                )
            frames[identifier] = frame
            for card in frame.ocr.cards if frame.ocr else []:
                reading = card.reading
                if not reading or (card.issues and card.issues != [STATS_UNCERTAIN]):
                    uncertain += 1
                    continue
                # Une lecture sans statistiques ne duplique pas la lecture plus complète.
                key = self.players.normalize_name(reading.name), reading.rating
                versions = cards.setdefault(key, {})
                stats = tuple(sorted(reading.stats.items()))
                current = versions.get(stats)
                if current is None or (len(card.candidate_ids) == 1, reading.confidence) > (
                    len(current.candidate_ids) == 1,
                    current.reading.confidence,
                ):
                    versions[stats] = card
        for action in request.actions:
            frame = frames.get(action.capture_id)
            if (
                not frame
                or (action.action in {"up", "down"} and not frame.list_bbox)
                or (action.action not in {"up", "down"} and action.action not in frame.controls)
            ):
                raise fail(
                    422, "vision_action_unproven", "Une action n'est pas justifiée par la capture."
                )
        if request.complete:
            tail = list(frames.values())[-2:]
            if (
                len(tail) != 2
                or any(f.scene != "players" for f in tail)
                or tail[-1].screen_hash != tail[0].screen_hash
                or "next" in tail[-1].controls
                or not request.actions
                or request.actions[-1].capture_id != tail[0].capture_id
                or request.actions[-1].action != "down"
            ):
                raise fail(
                    422, "vision_end_unproven", "La fin du parcours vision n'est pas vérifiée."
                )
        readings = [
            card.model_dump()
            for versions in cards.values()
            for stats, card in versions.items()
            if stats or len(versions) == 1
        ]

        tracking = None
        if any(frame.rows for frame in frames.values()):
            from sbc_vision.perception.club_tracking import track_club

            with closing(self.players.open_database(self.config.database)) as db:
                catalogue = [
                    json.loads(row["data"]) for row in db.execute("SELECT data FROM cards")
                ]
            try:
                tracking = track_club(
                    list(frames.values()),
                    lambda frame: (
                        directory / (hashlib.sha256(frame.capture_id.encode()).hexdigest() + ".png")
                    ).read_bytes(),
                    [action.model_dump() for action in request.actions],
                    catalogue,
                )
                tracking["complete"] = tracking["complete"] and request.complete
            except (OSError, ValueError) as error:
                raise fail(
                    422, "vision_tracking_failed", "Les preuves du suivi visuel sont incohérentes."
                ) from error
        report = {
            "source": "vision",
            "tracking": tracking,
            "captures": len(frames),
            "readings": len(readings),
            "uncertain": uncertain,
            "identified": sum(len(c["candidate_ids"]) == 1 for c in readings),
            "complete": request.complete,
            "inventory_updated": False,
            "cards": readings,
            "actions": [a.model_dump() for a in request.actions],
            "capture_ids": request.capture_ids,
        }
        indexed = self.vision_rows(frames, request.actions)
        with closing(self.players.open_database(self.config.database)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if indexed is not None:
                from sbc_vision.perception.club_badges import identify_badges

                readings, pending, coverage = indexed
                identify_badges(db, readings, frames, directory)
                report.update(
                    cards=readings,
                    readings=len(readings),
                    identified=sum(len(card["candidate_ids"]) == 1 for card in readings),
                    cards_observed=len(readings) + len(pending),
                    coverage_complete=request.complete and coverage,
                    unread_rows=pending,
                )
            db.execute(
                "CREATE TABLE IF NOT EXISTS vision_scans (id TEXT PRIMARY KEY,data TEXT NOT NULL)"
            )
            existing = db.execute(
                "SELECT data FROM vision_scans WHERE id=?", (request.capture_ids[0],)
            ).fetchone()
            if existing and json.loads(existing[0]).get("inventory_updated"):
                raise fail(
                    409,
                    "vision_already_imported",
                    "Ce relevé a déjà été confirmé pendant le suivi. Effectuer un nouveau scan.",
                )
            db.execute(
                "INSERT OR REPLACE INTO vision_scans VALUES (?,?)",
                (request.capture_ids[0], json.dumps(report)),
            )
        (
            directory / f"scan-{hashlib.sha256(request.capture_ids[0].encode()).hexdigest()}.json"
        ).write_text(json.dumps(report, ensure_ascii=False, indent=2))
        return report

    @staticmethod
    def vision_rows(frames, actions):
        order = {identifier: index for index, identifier in enumerate(frames)}
        first = max(
            (order[action.capture_id] + 1 for action in actions if action.action == "previous"),
            default=0,
        )
        forward = {action.capture_id for action in actions if action.action == "next"}
        pages, page = defaultdict(dict), 1
        for frame in list(frames.values())[first:]:
            if frame.scene != "players":
                continue
            cards = {card.element_id: card for card in frame.ocr.cards} if frame.ocr else {}
            for row in frame.rows:
                if row.list_index is None:
                    return None  # Les anciens relevés n'avaient pas d'indice visuel de ligne.
                versions = pages[page].setdefault(row.list_index + 1, [])
                if card := cards.get(row.element_id):
                    if card.reading and (not card.issues or card.issues == [STATS_UNCERTAIN]):
                        versions.append(card)
            if frame.capture_id in forward:
                page += 1
        if not pages:
            return None
        coverage = len(pages) == page and all(
            sorted(rows) == list(range(1, max(rows) + 1)) for rows in pages.values()
        )
        readings, pending = [], []
        for number, rows in pages.items():
            for position, cards in sorted(rows.items()):
                location = {"page": number, "row": position}
                if cards:
                    best = max(
                        cards,
                        key=lambda card: (
                            len(card.candidate_ids) == 1,
                            bool(card.reading.stats),
                            card.reading.confidence,
                        ),
                    )
                    readings.append({**best.model_dump(), **location})
                else:
                    pending.append(location)
        return readings, pending, coverage

    def vision_row(self, scan_id: str, track_id: str) -> dict:
        """Afficher les pixels d'une piste pour permettre sa vérification dans l'extension."""
        if len(scan_id) > 128 or len(track_id) > 128:
            raise fail(422, "invalid_vision_id", "Identifiant visuel invalide.")
        with closing(self.players.open_database(self.config.database)) as db:
            exists = db.execute("SELECT 1 FROM sqlite_master WHERE name='vision_scans'").fetchone()
            row = (
                db.execute("SELECT data FROM vision_scans WHERE id=?", (scan_id,)).fetchone()
                if exists
                else None
            )
        document = json.loads(row[0]) if row else {}
        track = next(
            (t for t in (document.get("tracking") or {}).get("tracks", []) if t["id"] == track_id),
            None,
        )
        if not track or not track["observations"]:
            raise fail(404, "vision_track_missing", "Cette lecture visuelle est absente.")
        sources = [v["capture_id"] for v in track.get("ocr_fields", {}).values()]
        identifier = (
            max(dict.fromkeys(sources), key=sources.count)
            if sources
            else track["observations"][0]["capture_id"]
        )
        observation = next(o for o in track["observations"] if o["capture_id"] == identifier)
        directory = self.config.database.parent / "vision_proof"
        key = hashlib.sha256(identifier.encode()).hexdigest()
        try:
            from PIL import Image

            frame = VisionFrame.model_validate_json((directory / f"{key}.json").read_text())
            data = (directory / f"{key}.png").read_bytes()
            if (
                frame.capture_id != identifier
                or hashlib.sha256(data).hexdigest() != frame.image_sha256
            ):
                raise ValueError("Preuve modifiée.")
            detected = next(r for r in frame.rows if r.element_id == observation["element_id"])
            boxes = (
                [detected.bbox]
                + [r.bbox for r in frame.ocr.regions if r.element_id == detected.element_id]
                if frame.ocr
                else [detected.bbox]
            )
            bounds = (
                max(0, min(b.x for b in boxes) - 4),
                max(0, min(b.y for b in boxes) - 4),
                min(frame.image.width, max(b.x + b.width for b in boxes) + 4),
                min(frame.image.height, max(b.y + b.height for b in boxes) + 4),
            )
            output = BytesIO()
            with Image.open(BytesIO(data)) as image:
                image.crop(bounds).save(output, "PNG")
        except (OSError, ValueError, StopIteration) as error:
            raise fail(
                422, "vision_proof_changed", "La capture de cette lecture est absente ou modifiée."
            ) from error
        return {
            "capture_id": identifier,
            "element_id": detected.element_id,
            "image_data_url": "data:image/png;base64,"
            + base64.b64encode(output.getvalue()).decode("ascii"),
        }

    def latest_vision(self) -> dict:
        with closing(self.players.open_database(self.config.database)) as db:
            exists = db.execute("SELECT 1 FROM sqlite_master WHERE name='vision_scans'").fetchone()
            row = (
                db.execute("SELECT data FROM vision_scans ORDER BY rowid DESC LIMIT 1").fetchone()
                if exists
                else None
            )
        if not row:
            raise fail(404, "vision_scan_missing", "Aucun relevé visuel n'est enregistré.")
        return json.loads(row[0])

    def latest_scan(self) -> dict:
        revision = self.snapshot().revision
        with closing(self.players.open_database(self.config.database)) as db:
            exists = db.execute("SELECT 1 FROM sqlite_master WHERE name='club_scans'").fetchone()
            row = (
                db.execute("SELECT data FROM club_scans ORDER BY rowid DESC LIMIT 1").fetchone()
                if exists
                else None
            )
        if not row:
            raise fail(404, "club_scan_missing", "Aucun relevé du club n'est enregistré.")
        return {**json.loads(row[0]), "expected_revision": revision}


def get_workspace(config: Annotated[SbcConfig | None, Depends(get_sbc_config)]) -> SbcWorkspace:
    if config is None:
        raise fail(503, "sbc_unavailable", "L'espace SBC n'est pas configuré sur ce serveur.")
    return SbcWorkspace(config)


def database_call(operation, *args):
    try:
        return operation(*args)
    except sqlite3.Error as exc:
        raise fail(
            503,
            "inventory_unavailable",
            "L'inventaire local est indisponible. Réessayer après vérification du serveur.",
        ) from exc
    except (ValueError, KeyError, TypeError) as exc:
        raise fail(
            503,
            "invalid_workspace_data",
            "Les données locales doivent être vérifiées avant de continuer.",
        ) from exc


@router.get("/workspace", response_model=WorkspaceSnapshot)
def workspace_snapshot(service: Annotated[SbcWorkspace, Depends(get_workspace)]):
    """Lire l'inventaire confirmé, sa révision et les conditions configurées sur le serveur."""
    return database_call(service.snapshot)


@router.put("/protections", response_model=WorkspaceSnapshot)
def update_protection(
    body: ProtectionRequest, service: Annotated[SbcWorkspace, Depends(get_workspace)]
):
    """Enregistrer une protection si les données correspondent toujours à la révision affichée."""
    return database_call(service.protect, body)


@router.post("/solve", response_model=SolveResponse)
def solve_workspace(body: SolveRequest, service: Annotated[SbcWorkspace, Depends(get_workspace)]):
    """Appeler le vrai solveur CP-SAT ; le corps contient uniquement du JSON."""
    return database_call(service.solve, body)


@router.post("/read")
def read_sbc(body: SbcReadingRequest, service: Annotated[SbcWorkspace, Depends(get_workspace)]):
    """Transformer les conditions déjà lues en contraintes, sans recevoir de capture."""
    from sbc_vision.sbc_engine.ocr import parse_requirements

    with closing(service.players.open_database(service.config.database)) as db:
        return {
            "source": body.source,
            **parse_requirements(
                body.requirements,
                db,
                positions=body.positions,
                market=body.market,
                budget=body.budget,
            ),
        }


@router.post("/inventory", response_model=WorkspaceSnapshot)
def record_readings(
    body: InventoryRequest, service: Annotated[SbcWorkspace, Depends(get_workspace)]
):
    """Enregistrer les versions et exemplaires explicitement confirmés ; aucun clic EA."""
    return database_call(service.record, body)


@router.post("/club-scan")
def record_club_scan(
    body: ClubScanRequest, service: Annotated[SbcWorkspace, Depends(get_workspace)]
):
    """Sauver le scan hybride ; la confirmation remplace seulement le comptage local DOM."""
    return database_call(service.record_scan, body)


@router.post("/vision-scan")
def save_vision_scan(
    body: VisionScanRequest, service: Annotated[SbcWorkspace, Depends(get_workspace)]
):
    return database_call(service.record_vision, body)


@router.get("/vision-scan/{scan_id}/rows/{track_id}")
def vision_row_image(
    scan_id: str, track_id: str, service: Annotated[SbcWorkspace, Depends(get_workspace)]
):
    return database_call(service.vision_row, scan_id, track_id)


@router.get("/vision-scan/{scan_id}/review")
def review_vision_inventory(
    scan_id: str, service: Annotated[SbcWorkspace, Depends(get_workspace)], q: str = ""
):
    return database_call(vision_inventory.review, service, scan_id, q[:100])


@router.post("/vision-scan/{scan_id}/confirm")
def confirm_vision_inventory(
    scan_id: str,
    body: vision_inventory.VisionConfirmation,
    service: Annotated[SbcWorkspace, Depends(get_workspace)],
):
    return database_call(vision_inventory.confirm, service, scan_id, body)


@router.get("/vision-scan")
def latest_vision_scan(service: Annotated[SbcWorkspace, Depends(get_workspace)]):
    """Rouvrir le suivi visuel et ses lectures proposées, sans modifier le club."""
    return database_call(service.latest_vision)


@router.get("/club-scan")
def latest_club_scan(service: Annotated[SbcWorkspace, Depends(get_workspace)]):
    """Rouvrir le dernier relevé privé après fermeture du popup."""
    return database_call(service.latest_scan)
