"""Le suivi utilise le déplacement des pixels, y compris avec deux lignes identiques."""

import hashlib
from io import BytesIO
from types import SimpleNamespace as NS

import numpy as np
import pytest
from PIL import Image

from sbc_vision.perception.club_tracking import template_shift, track_club, vertical_shift
from sbc_vision.sbc_engine.players import BASE_STATS


def sequence(missing=None, rating_missing=None):
    height, width = 340, 300
    world = np.zeros((920, width), dtype=np.uint8)
    catalogue, names = [], []
    for i in range(9):
        version = 2 if i == 3 else i
        name = f"Joueur {chr(65 + version)}"
        names.append((version, name))
        patch = np.random.default_rng(version).integers(0, 256, (80, width), dtype=np.uint8)
        world[20 + i * 100 : 100 + i * 100] = patch
        if version != 2 or i != 3:
            catalogue.append(
                {
                    "id": version + 100,
                    "name": name,
                    "rating": 80 + version,
                    "positions": ["CM"],
                    "stats": {BASE_STATS[k]: 70 + j for j, k in enumerate(list(BASE_STATS)[:6])},
                }
            )
    frames, images, actions = [], {}, []
    positions = [0, 140, 280, 420, 580, 580]
    for n, top in enumerate(positions):
        image = Image.fromarray(world[top : top + height])
        data = BytesIO()
        image.save(data, "PNG")
        identifier = f"frame-{n}"
        images[identifier] = data.getvalue()
        rows, cards, fields = [], [], []
        for i, (version, name) in enumerate(names):
            y = 20 + i * 100 - top
            if i == missing or y < 0 or y + 80 > height:
                continue
            element = f"row-{i}"
            rows.append(NS(element_id=element, bbox=NS(x=0, y=y, width=60, height=80)))
            cards.append(NS(element_id=element))
            texts = {
                "name": name,
                "rating": str(80 + version),
                "stats": "PAC SHO PAS DRI DEF PHY 70 71 72 73 74 75",
            }
            if i == rating_missing:
                del texts["rating"]
            fields.extend(
                NS(element_id=element, field=k, text=v, confidence=0.92) for k, v in texts.items()
            )
        frames.append(
            NS(
                capture_id=identifier,
                image=NS(width=width, height=height),
                image_sha256=hashlib.sha256(data.getvalue()).hexdigest(),
                screen_hash=hashlib.sha256(data.getvalue()).hexdigest(),
                scene="players",
                list_bbox=NS(x=0, y=0, width=width, height=height),
                controls={},
                rows=rows,
                ocr=NS(cards=cards, regions=fields),
            )
        )
        if n < len(positions) - 1:
            actions.append({"capture_id": identifier, "action": "down"})
    return frames, images, actions, catalogue


def run_sequence(**kwargs):
    frames, images, actions, catalogue = sequence(**kwargs)
    return track_club(frames, lambda f: images[f.capture_id], actions, catalogue)


def test_scroll_reuses_a_track_and_preserves_two_identical_copies():
    report = run_sequence()
    assert report["complete"], report["issues"]
    assert report["instances"] == report["identified"] == 9
    assert report["copies"]["102"] == 2
    assert len(report["copies"]) == 8
    assert report["pending"] == 0
    assert all(t["needs_confirmation"] for t in report["tracks"])


def test_catalogue_rating_keeps_its_source_and_measured_ocr_confidence():
    report = run_sequence(rating_missing=1)
    assert report["complete"]
    card = next(t for t in report["tracks"] if t["candidate_ids"] == [101])
    assert card["rating_source"] == "catalogue"
    assert card["catalogue"]["rating"] == 81
    assert "rating" not in card["ocr_fields"]
    assert card["ocr_fields"]["stats"]["confidence"] == 0.92


def test_missing_detection_creates_a_gap_and_blocks_complete_count():
    report = run_sequence(missing=4)
    assert not report["complete"]
    assert any("manquer" in issue for issue in report["issues"])


def test_changed_pixels_need_an_observed_action():
    frames, images, _, catalogue = sequence()
    report = track_club(frames, lambda f: images[f.capture_id], [], catalogue)
    assert not report["complete"]
    assert "Déplacement sans action enregistrée." in report["issues"]


def test_conflicting_ocr_values_stay_pending():
    frames, images, actions, catalogue = sequence()
    changed = False
    for frame in frames[1:]:
        for field in frame.ocr.regions:
            if field.element_id == "row-2" and field.field == "rating":
                field.text = "99"
                changed = True
    assert changed
    report = track_club(frames, lambda f: images[f.capture_id], actions, catalogue)
    conflict = [t for t in report["tracks"] if "Lectures contradictoires : rating." in t["issues"]]
    assert len(conflict) == 1
    assert conflict[0]["candidate_ids"] == []


def test_a_name_without_six_stats_cannot_match_a_version():
    frames, images, actions, catalogue = sequence()
    for frame in frames:
        frame.ocr.regions = [r for r in frame.ocr.regions if r.field != "stats"]
    report = track_club(frames, lambda f: images[f.capture_id], actions, catalogue)
    assert report["identified"] == 0


def test_same_name_and_stats_on_two_versions_remain_ambiguous():
    frames, images, actions, catalogue = sequence()
    catalogue.append({**catalogue[0], "id": 999, "rating": 99})
    for frame in frames:
        frame.ocr.regions = [
            r for r in frame.ocr.regions if not (r.element_id == "row-0" and r.field == "rating")
        ]
    report = track_club(frames, lambda f: images[f.capture_id], actions, catalogue)
    row = report["tracks"][0]
    assert row["candidate_ids"] == [100, 999]
    assert row["catalogue"] is None


def test_unrelated_images_do_not_prove_a_scroll():
    a = np.random.default_rng(1).integers(0, 256, (340, 300), dtype=np.uint8)
    b = np.random.default_rng(2).integers(0, 256, (340, 300), dtype=np.uint8)
    assert vertical_shift(a, b) is None


def test_proof_bytes_cannot_be_replaced():
    frames, _, actions, catalogue = sequence()
    with pytest.raises(ValueError, match="changé"):
        track_club(frames, lambda f: b"changed", actions, catalogue)


def test_template_fallback_confirms_shift_with_duplicate_rows():
    frames, images, _, _ = sequence()
    from sbc_vision.perception.club_tracking import list_pixels

    before = list_pixels(frames[0], images[frames[0].capture_id])
    after = list_pixels(frames[1], images[frames[1].capture_id])
    assert template_shift(before, after) == -140


def test_periodic_pixels_do_not_prove_how_many_identical_rows_were_scrolled():
    tile = np.random.default_rng(10).integers(0, 256, (40, 300), dtype=np.uint8)
    before = np.tile(tile, (9, 1))[:340]
    after = np.roll(before, -80, axis=0)
    assert template_shift(before, after) is None


def test_viewport_resize_cannot_prove_a_translation():
    a = np.zeros((100, 150), dtype=np.uint8)
    b = np.zeros((120, 170), dtype=np.uint8)
    assert template_shift(a, b) is None
    assert vertical_shift(a, b) is None


def test_tracking_respects_the_confidence_requested_for_the_frame():
    frames, images, actions, catalogue = sequence()
    for frame in frames:
        frame.ocr.minimum_confidence = 0.95
    report = track_club(frames, lambda f: images[f.capture_id], actions, catalogue)
    assert report["identified"] == 0
    assert all(not t["ocr_fields"] for t in report["tracks"])
