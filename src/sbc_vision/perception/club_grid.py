"""Reconstitue les lignes visibles à partir de la liste et de sa barre de défilement."""

from typing import NamedTuple

import cv2
import numpy as np


class ClubRow(NamedTuple):
    index: int
    left: int
    top: int
    height: int


def pixel_runs(mask):
    edges = np.flatnonzero(np.diff(np.r_[False, mask, False]))
    return list(zip(edges[::2], edges[1::2], strict=True))


def club_grid(pixels) -> list[ClubRow]:
    height, width = pixels.shape[:2]
    left, top = round(width * 0.665), round(height * 0.23)
    border = pixels[top : round(height * 0.94), left : round(width * 0.699), :3]
    _, _, components, _ = cv2.connectedComponentsWithStats(np.uint8(np.min(border, axis=2) > 230))
    tracks = [
        row for row in components[1:] if row[3] >= 0.28 * height and 3 <= row[2] < width * 0.025
    ]
    if not tracks:
        return []
    x, y, track_width, track_height, _ = max(tracks, key=lambda row: row[3])
    x, y = x + left, y + top
    scrollbar = pixels[y : y + track_height, x + track_width // 3 : x + 2 * track_width // 3]
    brightness = np.mean(scrollbar, axis=(1, 2))
    thumb = max(
        pixel_runs((brightness > 145) & (brightness < 225)),
        key=lambda segment: segment[1] - segment[0],
        default=None,
    )
    if thumb is None or thumb[1] - thumb[0] < track_height * 0.025:
        return []
    # Le curseur a des extrémités arrondies. Corriger la longueur de sa partie centrale grise.
    padding = round(track_width * 0.22)
    offset = max(0, thumb[0] - padding) * track_height / (thumb[1] - thumb[0] + 2 * padding)

    profile = np.median(pixels[:, round(width * 0.43) : round(width * 0.55), :3], axis=1)
    gutter = np.median(profile[max(0, y - 6) : y], axis=0)
    contrast = np.max(np.abs(profile - gutter), axis=1)
    stripes = [
        (start + y, end + y) for start, end in pixel_runs(contrast[y : y + track_height] > 7)
    ]
    full = [
        (start, end)
        for start, end in stripes
        if y < start < end < y + track_height and 0.08 * height <= end - start <= 0.28 * height
    ]
    if not full:
        return []
    row_height = int(np.median([end - start for start, end in full]))
    full = [
        (start, end) for start, end in full if abs(end - start - row_height) <= row_height * 0.03
    ]
    origins = []
    x0 = round(width * 0.12)
    for start, end in full:
        center = (start + end) // 2
        colors = pixels[center, x0 : round(width * 0.21), :3]
        same = np.max(np.abs(colors - profile[center]), axis=1) < 4
        origins.extend(
            [x0 + start for start, end in pixel_runs(same) if end - start > row_height * 0.065][:1]
        )
    if not origins:
        return []

    # La sélection peut rendre le fond d'une ligne identique à celui des séparateurs.
    outlines = [(a, b) for a, b in stripes if b - a < row_height * 0.04 and contrast[a] > 30]
    full.extend(
        (a, d)
        for a, _ in outlines
        for _, d in outlines
        if abs(d - a - row_height) <= row_height * 0.03
    )
    stride = row_height * 1.129  # Même espacement relatif au zoom pour les lignes de la liste.
    rows = []
    for start, end in sorted(full):
        rank = (start - y + offset - (stride - row_height)) / stride
        index = round(rank)
        if index < 0 or abs(rank - index) > 0.32 or (rows and rows[-1].index >= index):
            return []
        rows.append(ClubRow(index, min(origins), start, end - start))
    return rows
