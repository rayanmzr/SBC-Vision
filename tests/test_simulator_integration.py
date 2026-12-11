"""La simulation utilise le scan, les contraintes et les empreintes du vrai moteur SBC."""

import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient

from sbc_vision.api.main import app
from sbc_vision.api.sbc_workspace import SbcConfig, sbc_available

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def prepared(tmp_path, monkeypatch):
    # Le script est aussi le point d'entrée utilisé pour lancer l'API en local.
    import runpy

    prepare = runpy.run_path(str(ROOT / "scripts/serve_simulator_api.py"))["prepare"]
    database, challenge = prepare(tmp_path)
    monkeypatch.setenv("SBC_ENGINE_MODE", "simulator")
    monkeypatch.setenv("SBC_ENGINE_DATABASE", str(database))
    monkeypatch.setenv("SBC_ENGINE_CHALLENGE", str(challenge))
    return database, challenge


def test_simulator_rejects_foreign_database(tmp_path):
    database = tmp_path / "other.sqlite3"
    with closing(sqlite3.connect(database)) as db:
        db.execute("CREATE TABLE existing(id int)")
    assert not sbc_available(SbcConfig(database, None, "demo", simulator=True))


def test_scan_resolves_all_three_rendered_challenges(prepared):
    items = json.loads((ROOT / "simulator/catalogue.json").read_text())["items"]
    cards = [
        {
            "reading": {
                **{
                    k: item[k]
                    for k in (
                        "name",
                        "rating",
                        "position",
                        "stats",
                        "nation_id",
                        "league_id",
                        "club_id",
                    )
                },
                "capture_id": "simulation",
                "element_id": item["id"],
            },
            "visible": True,
            "loan": item["loan"],
            "active": item["active"],
            "rarity": item["rarity"],
        }
        for item in items
    ]
    pages = [
        {"cards": cards[i : i + 20], "has_previous": i > 0, "has_next": i + 20 < len(cards)}
        for i in range(0, len(cards), 20)
    ]
    with TestClient(app) as client:
        assert client.get("/api/v1/capabilities").json()["simulator"] is True
        revision = client.get("/api/v1/sbc/workspace").json()["revision"]
        response = client.post(
            "/api/v1/sbc/club-scan",
            json={
                "capture_id": "simulation",
                "pages": pages,
                "complete": True,
                "confirmed": True,
                "expected_revision": revision,
                "protection_policy": "active_squad",
            },
        )
        assert response.status_code == 200, response.text
        scan = response.json()
        assert scan["identified"] == 42 and scan["loans"] == 1 and scan["protected"] == 2
        for label, slots in (("quotidien", 1), ("cinq-joueurs", 5), ("onze-joueurs", 11)):
            page = BeautifulSoup(
                (ROOT / f"simulations/pages/sbc-{label}.html").read_text(), "html.parser"
            )
            checklist = page.select_one(".sbc-requirements-checklist")
            requirements = "\n".join(
                li.get_text(strip=True) for li in checklist.find_all(recursive=False)
            )
            positions = [
                s.select_one(".ut-squad-slot-pedestal-view .label").get_text(strip=True)
                for s in page.select(".ut-squad-slot-view[index]:not(.locked)")
                if int(s["index"]) <= 10
            ]
            assert len(positions) == slots
            read = client.post(
                "/api/v1/sbc/read",
                json={
                    "source": "dom",
                    "requirements": requirements,
                    "positions": positions,
                    "budget": 0,
                },
            ).json()
            assert read["ready"], read
            response = client.post(
                "/api/v1/sbc/solve",
                json={
                    "challenge": read["challenge"],
                    "max_card_value": 1000,
                    "seconds": 10,
                    "prefer_club": True,
                    "expected_revision": scan["expected_revision"],
                },
            )
            assert response.status_code == 200, response.text
            result = response.json()
            assert result["report"]["verification"]["valid"], result["report"]["solution"]
            assert result["report"]["data_kind"] == "synthetic"
            assert len(result["placement"]["cards"]) == slots, result["placement"]
            if slots == 11:
                checks = result["report"]["verification"]["checks"]
                assert next(r["actual"] for r in checks if r["metric"] == "totw") == 1
