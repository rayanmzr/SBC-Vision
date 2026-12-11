"""Compare les logos des miniatures entre les lignes d'un relevé vision."""

import hashlib
import json
from collections import defaultdict

import cv2
import numpy as np
from PIL import Image

from sbc_vision.sbc_engine.players import normalize_name

LOGO_COLUMNS = {"club_id": (66, 92), "league_id": (39, 62), "nation_id": (12, 34)}


def card_pixels(image, box):
    thumbnail = image.crop((box.x, box.y, box.x + box.width, box.y + box.height))
    return np.asarray(thumbnail.convert("RGB").resize((100, 135)))


def badges(pixels):
    output = {}
    for field, (left, right) in LOGO_COLUMNS.items():
        logo = pixels[91:115, left:right]
        lab = cv2.cvtColor(logo, cv2.COLOR_RGB2LAB).astype(np.float32)
        output[field] = lab - cv2.GaussianBlur(lab, (0, 0), 3)
    return output


def logo_similarity(reference, observed):
    return float(np.max(cv2.matchTemplate(reference, observed[2:-2, 2:-2], cv2.TM_CCOEFF_NORMED)))


def identify_badges(db, readings, frames, directory):
    versions = {value for card in readings for value in card["candidate_ids"]}
    if not versions:
        return
    variants = {
        row[0]: json.loads(row[1])
        for row in db.execute(
            "SELECT id, data FROM cards WHERE id IN (SELECT value FROM json_each(?))",
            (json.dumps(sorted(versions)),),
        )
    }
    references, backgrounds, pending = defaultdict(dict), defaultdict(dict), []
    by_frame = defaultdict(list)
    for card in readings:
        reading = card["reading"]
        if card["candidate_ids"]:
            by_frame[reading["capture_id"]].append(card)
    for capture_id, cards in by_frame.items():
        rows = {row.element_id: row for row in frames[capture_id].rows}
        name = hashlib.sha256(capture_id.encode()).hexdigest()
        with Image.open(directory / f"{name}.png") as image:
            for entry in cards:
                row = rows.get(entry["element_id"])
                if not row or row.list_index is None:
                    continue
                candidates = [variants[i] for i in entry["candidate_ids"] if i in variants]
                if len(candidates) > 1:
                    pending.append((entry, candidates, card_pixels(image, row.bbox)))
                if len(candidates) != 1:
                    continue
                card = candidates[0]
                reading = entry["reading"]
                if (
                    len(reading["stats"]) != 6
                    or reading["rating"] != card["rating"]
                    or card.get("rare_type") not in (0, 1)
                    or normalize_name(reading["name"])
                    not in {normalize_name(n) for n in [card["name"], *card.get("aliases", [])]}
                ):
                    continue
                # Deux joueurs du même club peuvent servir de références indépendantes.
                pixels = card_pixels(image, row.bbox)
                backgrounds[card["card_level"]][card["base_id"]] = pixels[113:121, 25:75]
                for field, logo in badges(pixels).items():
                    if card.get(field) is not None:
                        references[field, card[field]][card["base_id"]] = logo
    for entry, candidates, pixels in pending:
        # Le bord inférieur du fond standard est commun à plusieurs joueurs du même niveau.
        basic = [card for card in candidates if card.get("rare_type") in (0, 1)]
        if basic and len(basic) != len(candidates):
            tile = pixels[113:121, 25:75].astype(np.int16)
            if (
                sum(
                    np.mean(np.abs(ref - tile)) <= 1
                    for ref in backgrounds.get(basic[0].get("card_level"), {}).values()
                )
                >= 2
            ):
                candidates = basic
        # Le fond standard rend les logos comparables aux références du relevé.
        if not all(card.get("rare_type") in (0, 1) for card in candidates):
            continue
        retained = candidates
        for field, logo in badges(pixels).items():
            values = {card.get(field) for card in candidates}
            if len(values) < 2:
                continue
            scores = [
                (sum(value >= 0.94 for value in likenesses), max(likenesses, default=0), identifier)
                for identifier in values
                for likenesses in [
                    [
                        logo_similarity(reference, logo)
                        for reference in references[field, identifier].values()
                    ]
                ]
            ]
            scores.sort(key=lambda result: result[:2], reverse=True)
            (hits, score, chosen), (_, second, _) = scores[:2]
            if (
                hits >= 2 or (hits == 1 and score >= 0.985 and second > 0)
            ) and score - second >= 0.12:
                retained = [card for card in retained if card.get(field) == chosen]
        if retained:
            entry["candidate_ids"] = [card["id"] for card in retained]
    for entry in readings:
        if len(entry["candidate_ids"]) == 1 and (card := variants.get(entry["candidate_ids"][0])):
            entry["catalogue_rating"] = card["rating"]
