"""Project state, current proofs and V1 workbench persistence."""

from dataclasses import asdict
import json
import os
from pathlib import Path
import tempfile

from .imposition import Stock, plan, placement_fits
from .manuscript import identifier, read_pages, substitute
from .press import Press
from .proofs import Approval, current_approval, fingerprint


def atomic_write(path, payload):
    path = Path(path)
    pending = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            pending = Path(stream.name)
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        pending.replace(path)
    finally:
        if pending is not None:
            pending.unlink(missing_ok=True)


class Job:
    def __init__(self, name, pages, stock, capacity, history=(), active=(), press=None):
        self.name = identifier(name, "job name")
        self.pages, self.stock, self.capacity = pages, stock, capacity
        self.press = press if isinstance(press, Press) else Press.read(press)
        self.layout = plan(pages, stock, capacity, self.press)
        self.history = tuple(history)
        self.active = frozenset(active)
        evidence = {approval.digest for approval in self.history}
        available = {fingerprint(signature) for signature in self.layout}
        if not self.active <= evidence & available:
            raise ValueError("Active approvals must match the current layout and its history")

    @classmethod
    def read(cls, path):
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        if type(data["format"]) is not int or data["format"] != 1:
            raise ValueError("Unsupported FolioImpose project format")
        press = Press.read(data["press"]) if "press" in data else Press.standard()
        return cls(
            data["name"], read_pages(data["pages"]), Stock.read(data["stock"]),
            data["capacity"], (Approval.read(item) for item in data["history"]), data["active"],
            press,
        )

    def record(self):
        record = {
            "format": 1, "name": self.name, "pages": [page.record() for page in self.pages],
            "stock": asdict(self.stock), "capacity": self.capacity,
            "history": [approval.record() for approval in self.history], "active": sorted(self.active),
        }
        # The default plate press serializes away so V1 projects stay byte
        # shape compatible; any back-feed press is persisted explicitly.
        if not self.press.is_standard:
            record["press"] = self.press.record()
        return record

    def save(self, path):
        atomic_write(path, (json.dumps(self.record(), ensure_ascii=False, indent=2) + "\n").encode("utf-8"))

    def replan(self, pages, stock, capacity, press=None):
        effective_press = self.press if press is None else press
        layout = plan(pages, stock, capacity, effective_press)
        active = self.active & {fingerprint(signature) for signature in layout}
        self.pages, self.stock, self.capacity, self.layout, self.active = pages, stock, capacity, layout, active
        self.press = effective_press

    def replace_page(self, target, replacement):
        self.replan(substitute(self.pages, target, replacement), self.stock, self.capacity)

    def configure(self, stock, capacity):
        # Paper/fold changes keep the selected press and its back-feed setup.
        self.replan(self.pages, stock, capacity)

    def configure_press(self, press):
        self.replan(self.pages, self.stock, self.capacity, Press.read(press))

    def sign(self, number, signer):
        if not 1 <= number <= len(self.layout):
            raise ValueError("Unknown signature number")
        signature = self.layout[number - 1]
        for sheet in signature.sheets:
            for side, placements in (("front", sheet.front), ("back", sheet.back)):
                press = signature.press if side == "back" else None
                if any(not placement_fits(p, signature.stock, press) for p in placements):
                    raise ValueError("Resolve trim violations before signing")
        approval = Approval.sign(signature, signer)
        self.history += (approval,)
        self.active |= {approval.digest}
        return approval

    def approval_for(self, signature):
        if fingerprint(signature) in self.active:
            return current_approval(signature, self.history)
        return None
