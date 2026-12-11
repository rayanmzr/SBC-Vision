"""Observation visuelle du défi. Les coordonnées restent dans le repère du PNG."""

from typing import Literal, Self

from pydantic import BaseModel, Field, model_validator

from .geometry import BoundingBox, ImageSize


class SbcSlot(BaseModel):
    position: str
    bbox: BoundingBox


class SbcResultRow(BaseModel):
    name: str
    stats: dict[str, int]
    candidate_ids: list[int]
    bbox: BoundingBox
    add: BoundingBox


class SbcVisionFrame(BaseModel):
    capture_id: str
    image: ImageSize
    source: Literal["vision"]
    stage: Literal["unknown", "squad", "details", "filters", "results"]
    title: str
    requirements: str
    heading: BoundingBox | None
    panel: BoundingBox | None
    controls: dict[Literal["add_player", "name", "search", "reset", "scroll", "next"], BoundingBox]
    slots: list[SbcSlot] = Field(max_length=11)
    rows: list[SbcResultRow] = Field(max_length=20)
    issues: list[str]

    @model_validator(mode="after")
    def validate_coordinates(self) -> Self:
        boxes = [
            self.heading,
            self.panel,
            *self.controls.values(),
            *(s.bbox for s in self.slots),
            *(b for r in self.rows for b in (r.bbox, r.add)),
        ]
        if any(
            b and (b.x + b.width > self.image.width or b.y + b.height > self.image.height)
            for b in boxes
        ):
            raise ValueError("Zone SBC hors de la capture.")
        return self
