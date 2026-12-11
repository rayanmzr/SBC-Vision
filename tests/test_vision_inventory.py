"""La validation des pistes est explicite, atomique et exploitable par le solveur."""

import hashlib
import json
import runpy
from contextlib import closing
from copy import deepcopy
from io import BytesIO
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from sbc_vision.api.main import app
from sbc_vision.contracts.ocr import VisionFrame
from sbc_vision.sbc_engine.players import open_database

ROOT = Path(__file__).resolve().parents[1]
URL = "/api/v1/sbc/vision-scan/visual-test"


@pytest.fixture
def visual(tmp_path, monkeypatch):
    prepare = runpy.run_path(str(ROOT / "scripts/serve_simulator_api.py"))["prepare"]
    database, challenge = prepare(tmp_path)
    monkeypatch.setenv("SBC_ENGINE_MODE", "simulator")
    monkeypatch.setenv("SBC_ENGINE_DATABASE", str(database))
    monkeypatch.setenv("SBC_ENGINE_CHALLENGE", str(challenge))
    items = json.loads((ROOT / "simulator/catalogue.json").read_text())["items"]
    # Ici uniquement : les annotations fictives servent à construire le cas de test.
    tracks = [
        {
            "id": f"vision-{n + 1}",
            "candidate_ids": [] if n == 14 else [c["card_id"]],
            "ocr_fields": {
                "stats": {"value": c["stats"], "confidence": 0.84, "capture_id": "visual-test"}
            },
            "observations": [{"capture_id": "visual-test", "element_id": f"row-{n}"}],
        }
        for n, c in enumerate(items)
    ]
    report = {
        "source": "vision",
        "capture_ids": ["visual-test"],
        "complete": True,
        "inventory_updated": False,
        "tracking": {"tracks": tracks, "complete": True},
    }
    directory = tmp_path / "vision_proof"
    directory.mkdir()
    data = BytesIO()
    Image.new("RGB", (100, 100), "green").save(data, "PNG")
    digest = hashlib.sha256(data.getvalue()).hexdigest()
    frame = VisionFrame(
        capture_id="visual-test",
        image={"width": 100, "height": 100},
        model_name="synthetic-test",
        image_sha256=digest,
        screen_hash=digest,
        scene="players",
        list_bbox=None,
        controls={},
        rows=[],
    )
    key = hashlib.sha256(b"visual-test").hexdigest()
    (directory / f"{key}.png").write_bytes(data.getvalue())
    (directory / f"{key}.json").write_text(frame.model_dump_json())
    with closing(open_database(database)) as db, db:
        db.execute("CREATE TABLE vision_scans(id TEXT PRIMARY KEY, data TEXT NOT NULL)")
        db.execute("INSERT INTO vision_scans VALUES (?,?)", ("visual-test", json.dumps(report)))
    with TestClient(app) as client:
        choices = {
            t["id"]: {
                "card_id": c["card_id"],
                "status": "loan" if c["loan"] else "active" if c["active"] else "available",
                "manual": n == 14,
            }
            for n, (t, c) in enumerate(zip(tracks, items, strict=True))
        }
        body = {
            "expected_revision": client.get("/api/v1/sbc/workspace").json()["revision"],
            "choices": choices,
            "confirmed": True,
        }
        yield client, database, body, report


def test_visual_review_does_not_import_or_rewrite_ocr_and_suggests_exact_stats(visual):
    client, _, _, report = visual
    before = client.get("/api/v1/sbc/workspace").json()
    result = client.get(URL + "/review")
    assert result.status_code == 200, result.text
    assert result.json()["suggestions"]["vision-15"] == [920015]
    assert client.get("/api/v1/sbc/vision-scan").json() == report
    assert client.get("/api/v1/sbc/workspace").json() == before
    searched = client.get(URL + "/review", params={"q": "Hall"}).json()
    assert any(o["name"] == "Hall" for o in searched["options"])


def test_confirmed_visual_inventory_preserves_copies_loans_and_active_protections(visual):
    client, _, body, report = visual
    result = client.post(URL + "/confirm", json=body)
    assert result.status_code == 200, result.text
    data = result.json()
    assert data["tracking"] == report["tracking"]
    assert data["confirmation"]["items"] == 42
    assert data["confirmation"]["protected"] == 2
    assert data["confirmation"]["loans"] == 1
    workspace = client.get("/api/v1/sbc/workspace").json()
    assert len(workspace["items"]) == 42
    assert sum(c["card_id"] == 920022 for c in workspace["items"]) == 2
    assert all(c["key"].startswith("club:vision:") for c in workspace["items"])
    assert len(workspace["active_squad_keys"]) == 2
    protected = client.put(
        "/api/v1/sbc/protections",
        json={
            "expected_revision": workspace["revision"],
            "instance_id": workspace["active_squad_keys"][0][5:],
            "protected": False,
        },
    )
    assert protected.status_code == 409
    solved = client.post(
        "/api/v1/sbc/solve",
        json={
            "expected_revision": workspace["revision"],
            "prefer_club": True,
            "challenge": {
                "positions": ["ST"],
                "position_mode": "any",
                "market": "pc",
                "conditions": [],
                "budget": 0,
            },
        },
    )
    assert solved.status_code == 200, solved.text
    assert solved.json()["report"]["verification"]["valid"]
    assert len(solved.json()["placement"]["cards"]) == 1, solved.json()["placement"]
    assert client.post(URL + "/confirm", json=body).json() == data
    assert client.get("/api/v1/sbc/workspace").json() == workspace
    changed = deepcopy(body)
    changed["choices"]["vision-15"]["status"] = "keep"
    assert client.post(URL + "/confirm", json=changed).status_code == 409


@pytest.mark.parametrize(
    "fault",
    [
        "partial",
        "missing",
        "extra",
        "version",
        "correction",
        "stale",
        "proof",
        "unconfirmed",
        "manual",
    ],
)
def test_invalid_confirmation_never_changes_inventory_or_report(visual, fault):
    client, database, body, report = visual
    if fault == "partial":
        report["tracking"]["complete"] = False
        with closing(open_database(database)) as db, db:
            db.execute("UPDATE vision_scans SET data=?", (json.dumps(report),))
    if fault == "missing":
        del body["choices"]["vision-43"]
    if fault == "extra":
        body["choices"]["other"] = body["choices"]["vision-1"]
    if fault == "version":
        body["choices"]["vision-43"]["card_id"] = 999999
    if fault == "correction":
        body["choices"]["vision-15"]["manual"] = False
    if fault == "stale":
        body["expected_revision"] = "0" * 64
    if fault == "proof":
        next((database.parent / "vision_proof").glob("*.png")).write_bytes(b"changed")
    if fault == "unconfirmed":
        body["confirmed"] = False
    if fault == "manual":
        with closing(open_database(database)) as db, db:
            db.execute(
                "INSERT INTO club_items VALUES ('manual',920001,1,NULL,'manual','today',NULL)"
            )
        body["expected_revision"] = client.get("/api/v1/sbc/workspace").json()["revision"]
    before = client.get("/api/v1/sbc/workspace").json()
    result = client.post(URL + "/confirm", json=body)
    assert result.status_code in {409, 422}, result.text
    assert client.get("/api/v1/sbc/workspace").json() == before
    assert client.get("/api/v1/sbc/vision-scan").json() == report


def test_replacing_dom_inventory_preserves_user_protections_without_double_counting(visual):
    client, database, body, _ = visual
    with closing(open_database(database)) as db, db:
        db.execute(
            "INSERT INTO club_items VALUES ('dom:920015:1',920015,1,NULL,'old','today',NULL)"
        )
    body["expected_revision"] = client.get("/api/v1/sbc/workspace").json()["revision"]
    result = client.post(URL + "/confirm", json=body)
    assert result.status_code == 200, result.text
    items = client.get("/api/v1/sbc/workspace").json()["items"]
    assert len(items) == 42
    assert next(c for c in items if c["card_id"] == 920015)["protected"]


def test_database_failure_rolls_back_both_the_count_and_confirmation(visual):
    client, database, body, report = visual
    with closing(open_database(database)) as db, db:
        db.execute(
            "INSERT INTO club_items VALUES ('dom:920015:1',920015,1,NULL,'old','today',NULL)"
        )
        db.execute(
            "CREATE TRIGGER stop_import BEFORE INSERT ON club_items "
            "WHEN NEW.instance_id='vision:920043:1' "
            "BEGIN SELECT RAISE(ABORT, 'synthetic failure'); END"
        )
    before = client.get("/api/v1/sbc/workspace").json()
    body["expected_revision"] = before["revision"]
    result = client.post(URL + "/confirm", json=body)
    assert result.status_code == 503, result.text
    assert client.get("/api/v1/sbc/workspace").json() == before
    assert client.get("/api/v1/sbc/vision-scan").json() == report


def test_retry_never_resets_a_protection_added_after_import(visual):
    client, _, body, _ = visual
    assert client.post(URL + "/confirm", json=body).status_code == 200
    state = client.get("/api/v1/sbc/workspace").json()
    changed = client.put(
        "/api/v1/sbc/protections",
        json={
            "instance_id": "vision:920015:1",
            "protected": True,
            "expected_revision": state["revision"],
        },
    )
    assert changed.status_code == 200
    assert client.post(URL + "/confirm", json=body).status_code == 200
    assert client.get("/api/v1/sbc/workspace").json() == changed.json()
