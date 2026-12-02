"""Press profiles and back-side feed coordinate transforms.

The workbench keeps two coordinate frames strictly separate:

* **Proof/plate coordinates** (校对版位): top-left millimetres on the laid-flat
  unfolded sheet -- the frame the proofreading canvas draws in.  Binding slots
  and reading order always live in this frame, so switching presses never
  reorders the booklet.
* **Press back-feed coordinates** (背面进纸坐标): millimetres in the press
  registration frame used by the exported back-side PostScript and by the
  back preflight.

The ``opposite-clamp`` press is the new machine: it grips the back sheet from
the edge opposite the usual clamp.  Its back registration is the plate frame
rotated 180 degrees against the paper face and then translated toward the
clamping edge.  The transform is a rigid, invertible motion; the manifest emits
its parameters and inverse formula so press coordinates can always be restored
to the proof plate positions.
"""

from dataclasses import dataclass
from typing import Any, Iterable

PRESS_STANDARD = "standard"
PRESS_OPPOSITE_CLAMP = "opposite-clamp"

PRESS_KINDS = (PRESS_STANDARD, PRESS_OPPOSITE_CLAMP)

CLAMP_SIDES = ("left", "right", "top", "bottom")

# Accept the obvious spellings a project or test fixture might use.
KIND_ALIASES = {
    "standard": PRESS_STANDARD,
    "plate": PRESS_STANDARD,
    "identity": PRESS_STANDARD,
    "long-feed": PRESS_STANDARD,
    "opposite-clamp": PRESS_OPPOSITE_CLAMP,
    "opposite_clamp": PRESS_OPPOSITE_CLAMP,
    "opposite": PRESS_OPPOSITE_CLAMP,
    "reverse-clamp": PRESS_OPPOSITE_CLAMP,
    "reverse_clamp": PRESS_OPPOSITE_CLAMP,
    "back-clamp": PRESS_OPPOSITE_CLAMP,
    "back_clamp": PRESS_OPPOSITE_CLAMP,
    "other-side": PRESS_OPPOSITE_CLAMP,
    "other_side": PRESS_OPPOSITE_CLAMP,
    "opposite-side": PRESS_OPPOSITE_CLAMP,
    "opposite_side_clamp": PRESS_OPPOSITE_CLAMP,
    "clamp-opposite": PRESS_OPPOSITE_CLAMP,
}

PRESS_LABELS = {
    PRESS_STANDARD: "Standard plate feed",
    PRESS_OPPOSITE_CLAMP: "Opposite-side back clamp (180° + clamp shift)",
}


def clamp_translation(clamp_side: str, shift: int) -> tuple[float, float]:
    """Translation vector (mm) toward the clamped edge in feed axes.

    The vector is applied after the 180-degree central rotation.  Feed axes
    have x right and y down; the clamp edge named by ``clamp_side`` is the
    edge the back gripper holds, so the shift points at that edge.
    """
    if clamp_side == "left":
        return (-float(shift), 0.0)
    if clamp_side == "right":
        return (float(shift), 0.0)
    if clamp_side == "top":
        return (0.0, -float(shift))
    if clamp_side == "bottom":
        return (0.0, float(shift))
    raise ValueError(f"Clamp side must be one of {', '.join(CLAMP_SIDES)}")


@dataclass(frozen=True)
class CoordinateTransform:
    """Rigid mapping between proof plate mm and press back-feed mm.

    Forward point map (plate -> feed) for a 180-degree registration::

        feed_x = width  - plate_x + offset_x
        feed_y = height - plate_y + offset_y

    For rotation 0 the map is a plain translation.  The 180-degree map is its
    own inverse (the coefficients are identical when the frames swap roles).
    """

    rotation: int
    width: int
    height: int
    offset_x: float = 0.0
    offset_y: float = 0.0

    def __post_init__(self):
        if self.rotation not in (0, 180):
            raise ValueError("Coordinate rotation must be 0 or 180 degrees")
        if type(self.width) is not int or type(self.height) is not int:
            raise ValueError("Transform frame size must be integer millimetres")

    def map_point(self, x: float, y: float) -> tuple[float, float]:
        if self.rotation == 180:
            return (self.width - x + self.offset_x, self.height - y + self.offset_y)
        return (x + self.offset_x, y + self.offset_y)

    def inverse_map_point(self, fx: float, fy: float) -> tuple[float, float]:
        return self.inverse().map_point(fx, fy)

    def inverse(self) -> "CoordinateTransform":
        # q = R p + b with R = -I for 180 (or I for 0) and the stored
        # centre/offset coefficients; applying the same rigid map again
        # returns the original point for the 180 registration.
        if self.rotation == 180:
            return CoordinateTransform(180, self.width, self.height, self.offset_x, self.offset_y)
        return CoordinateTransform(0, self.width, self.height, -self.offset_x, -self.offset_y)

    def map_rect(self, rect: Any) -> Any:
        """Map a Rect-like (``x, y, width, height``) to its feed bounding rect."""
        from .imposition import Rect

        x, y, w, h = rect.x, rect.y, rect.width, rect.height
        ax, ay = self.map_point(x, y)
        bx, by = self.map_point(x + w, y + h)
        return Rect(min(ax, bx), min(ay, by), w, h)

    def inverse_map_rect(self, feed_rect: Any) -> Any:
        """Restore a feed-frame Rect to the proof plate Rect.

        Under a 180 rotation the feed rect's top-left corner is the plate
        rect's bottom-right corner, so both opposite corners are mapped and
        the bounding box rebuilt.
        """
        from .imposition import Rect

        fx, fy, w, h = feed_rect.x, feed_rect.y, feed_rect.width, feed_rect.height
        ax, ay = self.inverse_map_point(fx, fy)
        bx, by = self.inverse_map_point(fx + w, fy + h)
        return Rect(min(ax, bx), min(ay, by), w, h)

    def contains(self, rect: Any, x: float, y: float, eps: float = 1e-9) -> bool:
        return (
            rect.x - eps <= x <= rect.x + rect.width + eps
            and rect.y - eps <= y <= rect.y + rect.height + eps
        )

    def descriptor(self) -> dict[str, Any]:
        """Manifest-ready description of the map and how to invert it."""
        if self.rotation == 180:
            forward = {
                "x": f"feed_x = width_mm - plate_x + offset_x_mm",
                "y": f"feed_y = height_mm - plate_y + offset_y_mm",
            }
            inverse = {
                "x": "plate_x = width_mm + offset_x_mm - feed_x",
                "y": "plate_y = height_mm + offset_y_mm - feed_y",
            }
            note = (
                "180-degree registration: map both opposite corners of a feed "
                "rectangle through the inverse map and rebuild the axis-aligned "
                "rectangle to recover the proof plate trim position."
            )
        else:
            forward = {"x": "feed_x = plate_x + offset_x_mm", "y": "feed_y = plate_y + offset_y_mm"}
            inverse = {"x": "plate_x = feed_x - offset_x_mm", "y": "plate_y = feed_y - offset_y_mm"}
            note = "Identity plate convention with an optional origin translation."
        return {
            "frame_units": "millimetres",
            "plate_frame": "Proof plate: top-left origin on the laid-flat unfolded sheet, x right, y down.",
            "feed_frame": "Press back-feed: registration frame of the back impression, x right, y down in feed orientation.",
            "rotation_degrees": self.rotation,
            "frame_size_mm": {"width": self.width, "height": self.height},
            "offset_mm": {"x": round(self.offset_x, 6), "y": round(self.offset_y, 6)},
            "forward_map_plate_to_feed": forward,
            "inverse_map_feed_to_plate": inverse,
            "restoration": note,
        }


@dataclass(frozen=True)
class Press:
    """The printing machine profile that owns the back-side feed transform."""

    kind: str = PRESS_STANDARD
    clamp_side: str = "left"
    clamp_shift: int = 0
    rotation: int = 0

    def __post_init__(self):
        kind = self.kind
        if kind not in PRESS_KINDS:
            raise ValueError(f"Unknown press kind {kind!r}; expected one of {', '.join(PRESS_KINDS)}")
        if self.clamp_side not in CLAMP_SIDES:
            raise ValueError(f"Clamp side must be one of {', '.join(CLAMP_SIDES)}")
        if type(self.clamp_shift) is not int or not 0 <= self.clamp_shift <= 400:
            raise ValueError("Clamp shift must be an integer millimetre in 0..400")
        if self.rotation not in (0, 180):
            raise ValueError("Back rotation must be 0 or 180 degrees")
        if kind == PRESS_OPPOSITE_CLAMP and self.rotation != 180:
            raise ValueError("Opposite-side clamp press registers the back at 180 degrees")

    @classmethod
    def standard(cls) -> "Press":
        return cls(kind=PRESS_STANDARD, clamp_side="left", clamp_shift=0, rotation=0)

    @classmethod
    def opposite_clamp(cls, clamp_side: str = "left", clamp_shift: int = 8) -> "Press":
        return cls(
            kind=PRESS_OPPOSITE_CLAMP,
            clamp_side=clamp_side,
            clamp_shift=clamp_shift,
            rotation=180,
        )

    @classmethod
    def read(cls, record: Any) -> "Press":
        if isinstance(record, Press):
            return record
        if record is None:
            return cls.standard()
        if isinstance(record, str):
            record = {"kind": record}
        if not isinstance(record, dict):
            raise ValueError("Invalid press configuration")
        raw_kind = record.get("kind", record.get("press", record.get("type", record.get("id", PRESS_STANDARD))))
        kind = KIND_ALIASES.get(str(raw_kind).strip().lower().replace(" ", "-"), str(raw_kind))
        if kind not in PRESS_KINDS:
            raise ValueError(f"Unknown press kind {raw_kind!r}")
        side = record.get("clamp_side", record.get("side", "left"))
        shift = record.get(
            "clamp_shift", record.get("clamp_shift_mm", record.get("shift", record.get("offset_mm", 0)))
        )
        if isinstance(shift, dict):  # tolerate {"x": .., "y": ..}
            shift = shift.get("x", 0)
        try:
            shift = int(shift)
        except (TypeError, ValueError):
            raise ValueError("Clamp shift must be an integer number of millimetres")
        rotation = record.get("rotation", record.get("rotation_degrees", record.get("back_rotation", None)))
        if rotation is None:
            rotation = 180 if kind == PRESS_OPPOSITE_CLAMP else 0
        rotation = int(rotation)
        if kind == PRESS_STANDARD:
            return cls.standard()
        return cls(kind=kind, clamp_side=str(side), clamp_shift=shift, rotation=rotation)

    def record(self) -> dict[str, Any]:
        if self.is_standard:
            return {"kind": PRESS_STANDARD}
        return {
            "kind": self.kind,
            "label": self.label,
            "clamp_side": self.clamp_side,
            "clamp_shift_mm": self.clamp_shift,
            "rotation_degrees": self.rotation,
        }

    @property
    def is_standard(self) -> bool:
        return self.kind == PRESS_STANDARD

    @property
    def label(self) -> str:
        return PRESS_LABELS[self.kind]

    def clamp_offset(self) -> tuple[float, float]:
        if self.is_standard:
            return (0.0, 0.0)
        return clamp_translation(self.clamp_side, self.clamp_shift)

    def transform_for(self, stock: Any) -> CoordinateTransform:
        """Back-feed transform for this press against a :class:`Stock`."""
        if self.is_standard:
            return CoordinateTransform(0, stock.width, stock.height, 0.0, 0.0)
        ox, oy = self.clamp_offset()
        return CoordinateTransform(self.rotation, stock.width, stock.height, ox, oy)

    def manifest_block(self, stock: Any) -> dict[str, Any]:
        """Everything the package manifest needs to reconcile feed coords."""
        transform = self.transform_for(stock)
        return {
            "profile": self.record(),
            "applies_to": "back side only; front remains the laid-flat face frame",
            "back_coordinate_transform": transform.descriptor(),
        }


# BackFeed reads as the same concept: the machine's back-side feed setup.
BackFeed = Press


def plate_point_from_feed(transform: CoordinateTransform, fx: float, fy: float) -> tuple[float, float]:
    return transform.inverse_map_point(fx, fy)


def hit_plate_placements(placements: Iterable[Any], x: float, y: float) -> Any:
    """Topmost placement whose proof-plate trim rectangle contains (x, y).

    Placements are drawn in tuple order, so later rectangles stack on top;
    iterate in reverse to match Tk canvas stacking.
    """
    for placement in reversed(tuple(placements)):
        rect = getattr(placement, "trim", None)
        if rect is not None and CoordinateTransform(0, 1, 1).contains(rect, x, y):
            return placement
    return None


def resolve_back_click(placements: Iterable[Any], transform: CoordinateTransform,
                       feed_x: float, feed_y: float,
                       violation_page_ids: Iterable[str] = ()) -> Any:
    """Resolve a click on the back-side preflight (press feed coordinates).

    The back registration rotates the plate 180 degrees and shifts it toward
    the clamp, so the transformed rectangle of the page that actually exceeds
    the printable area can sit exactly where the neighbouring page's plate
    rectangle is drawn in the proof view.  A naive hit test against plate
    coordinates at the raw feed point would select that neighbour.  This
    resolver maps the click back through the inverse transform first and then
    hit-tests the stable plate layout, which always identifies the placement
    that owns the clicked geometry.

    When several transformed rectangles overlap (oversize artwork), a
    placement whose page is in ``violation_page_ids`` wins; otherwise the
    topmost transformed candidate is used.
    """
    placements = tuple(placements)
    violating = frozenset(violation_page_ids or ())

    # 1) Inverse-map the feed point into the proof plate frame and hit-test.
    px, py = transform.inverse_map_point(feed_x, feed_y)
    owner = hit_plate_placements(placements, px, py)
    if owner is not None and owner.slot.page is not None:
        return owner

    # 2) Fallback: direct containment in transformed feed rectangles.  This
    #    also catches clicks on overflow regions whose inverse falls outside
    #    every plate trim.
    feed_candidates = []
    for placement in placements:
        rect = getattr(placement, "trim", None)
        if rect is None:
            continue
        moved = transform.map_rect(rect)
        if transform.contains(moved, feed_x, feed_y):
            feed_candidates.append(placement)
    if feed_candidates:
        for placement in feed_candidates:
            page = placement.slot.page
            if page is not None and page.id in violating:
                return placement
        return feed_candidates[-1]
    return owner
