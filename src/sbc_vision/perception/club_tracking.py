"""Suivre les lignes entre captures en mesurant leur déplacement dans les pixels."""

import hashlib
import json
from collections import Counter, defaultdict
from io import BytesIO

import cv2
import numpy as np
from PIL import Image

from sbc_vision.sbc_engine.ocr import valid_stats_text
from sbc_vision.sbc_engine.players import BASE_STATS, normalize_name


def list_pixels(frame, data):
    if hashlib.sha256(data).hexdigest() != frame.image_sha256:
        raise ValueError("Une image du parcours a changé.")
    with Image.open(BytesIO(data)) as image:
        b = frame.list_bbox
        if image.size != (frame.image.width, frame.image.height):
            raise ValueError("Dimensions de la preuve incohérentes.")
        return np.asarray(image.convert("L").crop((b.x, b.y, b.x + b.width, b.y + b.height))).copy()


def template_shift(before, after):
    """Départager les motifs répétés avec l'accord des contours sur tout le chevauchement."""
    if before.shape != after.shape:
        return None
    height = before.shape[0]
    strip = min(96, height // 4)
    if strip < 16:
        return None
    candidates = set()
    for top in range(0, height - strip, max(1, strip // 2)):
        patch = before[top : top + strip]
        if patch.std() < 2:
            continue
        scores = cv2.matchTemplate(after, patch, cv2.TM_CCOEFF_NORMED).ravel()
        for _ in range(3):
            y = int(scores.argmax())
            if scores[y] > 0.75 and abs(y - top) < height * 0.85:
                candidates.add(y - top)
            scores[max(0, y - 5) : y + 6] = -1
    scored = []
    for shift in candidates:
        a = before[max(0, -shift) : min(height, height - shift)]
        b = after[max(0, shift) : min(height, height + shift)]
        if a.shape[0] < max(64, height * 0.25):
            continue
        ea, eb = cv2.Canny(a, 40, 120), cv2.Canny(b, 40, 120)
        mass = float(ea.sum() + eb.sum())
        if mass < 255 * 50:
            continue
        agreement = 1 - float(cv2.absdiff(ea, eb).sum()) / mass
        scored.append((agreement, shift))
    scored.sort(reverse=True)
    if not scored or scored[0][0] < 0.80:
        return None
    rivals = [score for score, dy in scored if abs(dy - scored[0][1]) > 4]
    if rivals and scored[0][0] - max(rivals) < 0.10:
        return None
    return float(scored[0][1])


def vertical_shift(before, after):
    """Translation verticale appuyée par plusieurs points SIFT indépendants."""
    if before.shape != after.shape:
        return None
    if np.mean(cv2.absdiff(before, after)) < 0.25:
        return 0.0
    detector = cv2.SIFT_create(nfeatures=1200)
    old_keys, old = detector.detectAndCompute(before, None)
    new_keys, new = detector.detectAndCompute(after, None)
    if old is None or new is None or len(new) < 2:
        return None
    pairs = cv2.BFMatcher().knnMatch(old, new, k=2)
    shifts = []
    for pair in pairs:
        if len(pair) != 2 or pair[0].distance >= 0.70 * pair[1].distance:
            continue
        a, b = old_keys[pair[0].queryIdx].pt, new_keys[pair[0].trainIdx].pt
        if abs(a[0] - b[0]) <= 2 and abs(a[1] - b[1]) < before.shape[0] * 0.85:
            shifts.append((a[0], a[1], b[1] - a[1]))
    if len(shifts) < 8:
        return None
    histogram = Counter(round(dy / 3) for _, _, dy in shifts)
    peak = histogram.most_common(1)[0][0] * 3
    support = [(x, y, dy) for x, y, dy in shifts if abs(dy - peak) <= 3]
    # Les points à plusieurs échelles d'un même détail ne comptent qu'une fois.
    positions = {(round(x / 4), round(y / 4)) for x, y, _ in support}
    others = [dy for _, _, dy in shifts if abs(dy - peak) > 6]
    competitor = Counter(round(dy / 3) for dy in others).most_common(1)
    if (
        len(positions) < 6
        or len(support) < len(shifts) * 0.5
        or (competitor and competitor[0][1] >= len(support) * 0.5)
    ):
        return None
    return float(np.median([dy for _, _, dy in support]))


def merge_fields(track, card, regions, minimum):
    for field in regions:
        if field.element_id != card.element_id or field.confidence < minimum:
            continue
        text = field.text.strip()
        if field.field == "name":
            while text and not text[-1].isalpha():
                text = text[:-1]
            if not text or not normalize_name(text):
                continue
            value = text
            key = normalize_name(text)
        elif field.field == "rating":
            if not text.isdigit() or not 1 <= int(text) <= 99:
                continue
            value, key = int(text), int(text)
        elif field.field == "stats" and valid_stats_text(text):
            tokens = text.upper().split()
            value = dict(zip(tokens[:6], map(int, tokens[6:]), strict=True))
            key = json.dumps(value, sort_keys=True)
        else:
            continue
        values = track["fields"].setdefault(field.field, {})
        prior = values.get(key)
        if prior is None or field.confidence > prior["confidence"]:
            values[key] = {
                "value": value,
                "confidence": field.confidence,
                "capture_id": track["observations"][-1]["capture_id"],
            }


def resolve(track, catalogue):
    fields, issues = {}, []
    for name, variants in track["fields"].items():
        if len(variants) != 1:
            issues.append(f"Lectures contradictoires : {name}.")
        else:
            fields[name] = next(iter(variants.values()))
    name = fields.get("name", {}).get("value")
    rating = fields.get("rating", {}).get("value")
    stats = fields.get("stats", {}).get("value", {})
    candidates = []
    # Le rapprochement partiel exige nom exact et six statistiques, lus avec confiance.
    if name and len(stats) == 6 and not issues:
        for card in catalogue:
            if normalize_name(name) not in {
                normalize_name(n) for n in [card["name"], *card.get("aliases", [])]
            }:
                continue
            if rating is not None and rating != card["rating"]:
                continue
            if all((card.get("stats") or {}).get(BASE_STATS[k]) == n for k, n in stats.items()):
                candidates.append(card)
    if not name or len(stats) != 6:
        issues.append("Nom et six statistiques à relire.")
    if len(candidates) != 1:
        issues.append("Version absente ou ambiguë dans le catalogue.")
    candidate = candidates[0] if len(candidates) == 1 else None
    return {
        "id": track["id"],
        "page": track["page"],
        "observations": track["observations"],
        "ocr_fields": fields,
        "candidate_ids": [c["id"] for c in candidates],
        "catalogue": {
            "name": candidate["name"],
            "rating": candidate["rating"],
            "positions": candidate["positions"],
        }
        if candidate
        else None,
        "rating_source": "ocr" if rating is not None else "catalogue" if candidate else None,
        "issues": issues,
        "needs_confirmation": True,
    }


def track_club(frames, read_image, actions, catalogue=()):
    moves = defaultdict(list)
    for action in actions:
        moves[action["capture_id"]].append(action["action"])
    start = 0
    for index, frame in enumerate(frames[:-1]):
        if (
            "up" in moves[frame.capture_id]
            and frame.scene == "players"
            and not frame.controls.get("previous")
        ):
            start = index + 1
            break
    frames = frames[start:]
    tracks, issues, transitions = [], [], []
    page, offset = 1, 0.0
    previous, pixels = None, None
    coverage = {}
    if frames and frames[0].controls.get("previous"):
        issues.append("Le début du club n'est pas établi.")
    for frame in frames:
        if frame.scene != "players" or not frame.list_bbox:
            issues.append("La liste du club disparaît pendant le parcours.")
            previous, pixels = None, None
            continue
        current = list_pixels(frame, read_image(frame))
        if previous is not None:
            commands = moves[previous.capture_id]
            if len(commands) > 1:
                issues.append("Plusieurs actions pour une même observation.")
            command = commands[0] if len(commands) == 1 else None
            if command == "next":
                if (
                    previous.screen_hash == frame.screen_hash
                    and previous.controls == frame.controls
                ):
                    issues.append("Le changement de page n'est pas établi.")
                page, offset = page + 1, 0.0
                shift = None
            else:
                shift = vertical_shift(pixels, current)
                if shift is None:
                    shift = template_shift(pixels, current)
                if (
                    shift is None
                    or (command == "down" and shift > 2)
                    or (command == "up" and shift < -2)
                ):
                    issues.append("Chevauchement des captures insuffisant ou ambigu.")
                    # Un nouveau segment reste explicitement incertain.
                    page, offset = page + 1, 0.0
                elif command not in {None, "up", "down"}:
                    issues.append("Navigation interrompue pendant le comptage.")
                else:
                    if command is None and abs(shift) > 2:
                        issues.append("Déplacement sans action enregistrée.")
                    offset -= shift
            transitions.append(
                {
                    "from": previous.capture_id,
                    "to": frame.capture_id,
                    "action": command,
                    "shift_y": shift,
                }
            )
        bounds = coverage.setdefault(page, {"top": float("inf"), "bottom": 0})
        bounds["top"] = min(bounds["top"], frame.list_bbox.y + offset)
        bounds["bottom"] = max(
            bounds["bottom"], frame.list_bbox.y + frame.list_bbox.height + offset
        )
        cards = {c.element_id: c for c in frame.ocr.cards} if frame.ocr else {}
        seen = set()
        for row in frame.rows:
            y = row.bbox.y + row.bbox.height / 2 + offset
            matches = [
                t
                for t in tracks
                if t["page"] == page
                and t["id"] not in seen
                and abs(t["y"] - y) < max(5, row.bbox.height * 0.25)
            ]
            if len(matches) == 1:
                track = matches[0]
            else:
                track = {
                    "id": f"vision-{len(tracks) + 1}",
                    "page": page,
                    "y": y,
                    "heights": [],
                    "observations": [],
                    "fields": {},
                }
                tracks.append(track)
            seen.add(track["id"])
            track["heights"].append(row.bbox.height)
            track["observations"].append(
                {"capture_id": frame.capture_id, "element_id": row.element_id}
            )
            card = cards.get(row.element_id)
            if card and frame.ocr:
                merge_fields(
                    track, card, frame.ocr.regions, getattr(frame.ocr, "minimum_confidence", 0.75)
                )
        previous, pixels = frame, current
    for number, bounds in coverage.items():
        members = sorted((t for t in tracks if t["page"] == number), key=lambda t: t["y"])
        if not members:
            issues.append("Aucune ligne reconnue sur une page du club.")
            continue
        height = float(np.median([h for t in members for h in t["heights"]]))
        gaps = [b["y"] - a["y"] for a, b in zip(members, members[1:], strict=False)]
        if (
            members[0]["y"] - bounds["top"] > height * 2
            or bounds["bottom"] - members[-1]["y"] > height * 2
            or any(gap > height * 1.8 for gap in gaps)
        ):
            issues.append("Des lignes du club peuvent manquer entre les captures.")
    resolved = [resolve(t, catalogue) for t in tracks]
    identified = [t for t in resolved if not t["issues"] and len(t["candidate_ids"]) == 1]
    return {
        "complete": bool(tracks) and not issues,
        "instances": len(tracks),
        "pages": len({t["page"] for t in tracks}),
        "identified": len(identified),
        "pending": len(tracks) - len(identified),
        "copies": dict(Counter(str(t["candidate_ids"][0]) for t in identified)),
        "issues": list(dict.fromkeys(issues)),
        "tracks": resolved,
        "transitions": transitions,
    }
