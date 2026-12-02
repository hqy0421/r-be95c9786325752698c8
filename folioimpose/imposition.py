"""Planning for nested, single-fold signatures with millimetre trim geometry."""

from dataclasses import asdict, dataclass, field

from .manuscript import Page, dimension, identifier
from .press import Press


@dataclass(frozen=True)
class Stock:
    name: str
    width: int
    height: int
    margin: int
    turn: str

    @classmethod
    def read(cls, record):
        stock = cls(
            identifier(record["name"], "stock name"),
            dimension(record["width"], "Stock width"),
            dimension(record["height"], "Stock height"),
            dimension(record["margin"], "Stock edge allowance"),
            record["turn"],
        )
        if stock.turn not in ("long", "short"):
            raise ValueError("Sheet turnover must be long or short")
        if 2 * stock.margin >= min(stock.width, stock.height):
            raise ValueError("Allowance leaves no printable area")
        return stock


@dataclass(frozen=True)
class Rect:
    x: float
    y: float
    width: int
    height: int


@dataclass(frozen=True)
class Slot:
    binding: int
    number: int
    page: Page | None


@dataclass(frozen=True)
class Placement:
    panel: str
    slot: Slot
    trim: Rect | None
    rotation: int


@dataclass(frozen=True)
class Sheet:
    number: int
    front: tuple[Placement, ...]
    back: tuple[Placement, ...]


@dataclass(frozen=True)
class Signature:
    number: int
    first: int
    capacity: int
    stock: Stock
    slots: tuple[Slot, ...]
    sheets: tuple[Sheet, ...]
    press: Press = field(default_factory=Press.standard)

    def snapshot(self):
        snapshot = {
            "number": self.number, "first": self.first, "capacity": self.capacity,
            "stock": asdict(self.stock),
            "pages": [slot.page.record() for slot in self.slots if slot.page is not None],
            "sheets": [
                {"number": sheet.number, "front": [placement_record(p) for p in sheet.front],
                 "back": [placement_record(p) for p in sheet.back]}
                for sheet in self.sheets
            ],
        }
        # The legacy/default press has no feed transform and serializes exactly
        # like the V1 snapshots, so old signed proofs keep their fingerprints.
        if not self.press.is_standard:
            snapshot["press"] = self.press.record()
        return snapshot


def placement_record(placement):
    slot = placement.slot
    return {
        "panel": placement.panel, "binding": slot.binding,
        "logical_page": slot.number if slot.page is not None else None,
        "page_id": slot.page.id if slot.page is not None else None,
        "revision": slot.page.revision if slot.page is not None else None,
        "trim": asdict(placement.trim) if placement.trim is not None else None,
        "rotation": placement.rotation,
    }


def validate_capacity(capacity):
    if type(capacity) is not int or capacity not in (4, 8, 12, 16):
        raise ValueError("Signature capacity must be 4, 8, 12 or 16")
    return capacity


def plan(pages, stock, capacity, press=None):
    validate_capacity(capacity)
    press = press or Press.standard()
    return tuple(
        impose_signature(index // capacity + 1, index + 1, pages[index:index + capacity], stock, capacity, press)
        for index in range(0, len(pages), capacity)
    )


def impose_signature(number, first, pages, stock, capacity, press=None):
    press = press or Press.standard()
    slots = tuple(
        Slot(index + 1, first + index, pages[index] if index < len(pages) else None)
        for index in range(capacity)
    )
    sheets = []
    for layer in range(capacity // 4):
        low, high = 2 * layer, capacity - 1 - 2 * layer
        front = build_side((slots[high], slots[low]), stock, rotation=0)
        back_slots = (slots[low + 1], slots[high - 1])
        rotation = 0
        if stock.turn == "short":
            back_slots = back_slots[::-1]
            rotation = 180
        sheets.append(Sheet(layer + 1, front, build_side(back_slots, stock, rotation)))
    return Signature(number, first, capacity, stock, slots, tuple(sheets), press)


def build_side(slots, stock, rotation):
    return tuple(
        Placement(panel, slot, trim_rect(panel, slot.page, stock), rotation)
        for panel, slot in zip(("left", "right"), slots)
    )


def trim_rect(panel, page, stock):
    if page is None:
        return None
    fold = stock.width / 2
    if panel == "left":
        center = (stock.margin + fold) / 2
    else:
        center = (fold + stock.width - stock.margin) / 2
    return Rect(center - page.width / 2, (stock.height - page.height) / 2, page.width, page.height)


def panel_region(placement, stock):
    """Printable panel rectangle in proof plate top-left millimetres.

    Each side has two panels split by the fold; the outer edge keeps the
    stock allowance and the fold is the inner hard boundary.
    """
    fold = stock.width / 2
    if placement.panel == "left":
        return Rect(stock.margin, stock.margin, fold - stock.margin, stock.height - 2 * stock.margin)
    return Rect(fold, stock.margin, stock.width - stock.margin - fold, stock.height - 2 * stock.margin)


def trim_fits(placement, stock):
    rect = placement.trim
    if rect is None:
        return True
    region = panel_region(placement, stock)
    return (
        region.x <= rect.x and rect.x + rect.width <= region.x + region.width
        and region.y <= rect.y and rect.y + rect.height <= region.y + region.height
    )


def placement_fits(placement, stock, press=None):
    """Crop preflight predicate for one placement.

    Front sides and the standard press use the proof-plate panel bounds.
    A non-standard press's back side is checked in back-feed coordinates:
    both the trim and its printable panel region are mapped through the
    press transform, so interception follows the transformed printable area.
    """
    rect = placement.trim
    if rect is None:
        return True
    if press is None or press.is_standard:
        return trim_fits(placement, stock)
    transform = press.transform_for(stock)
    moved = transform.map_rect(rect)
    area = transform.map_rect(panel_region(placement, stock))
    eps = 1e-9
    return (
        area.x - eps <= moved.x and moved.x + moved.width <= area.x + area.width + eps
        and area.y - eps <= moved.y and moved.y + moved.height <= area.y + area.height + eps
    )
