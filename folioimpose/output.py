"""Preflight and deterministic two-sided PostScript production packages."""

from dataclasses import asdict, dataclass
import io
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from .imposition import placement_record, placement_fits
from .job import atomic_write
from .proofs import fingerprint


@dataclass(frozen=True)
class Finding:
    signature: int
    message: str
    sheet: int | None = None
    side: str | None = None
    panel: str | None = None
    page: int | None = None
    page_id: str | None = None
    feed_coordinates: dict | None = None


def preflight(job):
    issues = []
    for signature in job.layout:
        if job.approval_for(signature) is None:
            issues.append(Finding(signature.number, "Current layout needs a signed proof"))
        for sheet in signature.sheets:
            for side in ("front", "back"):
                press = signature.press if side == "back" else None
                for placement in getattr(sheet, side):
                    if not placement_fits(placement, signature.stock, press):
                        page = placement.slot.number
                        base = (
                            f"Sheet {sheet.number} {side} {placement.panel}: "
                            f"page {page} trim exceeds the printable panel"
                        )
                        if press is not None and not press.is_standard:
                            transform = press.transform_for(signature.stock)
                            feed_rect = transform.map_rect(placement.trim) if placement.trim else None
                            message = f"{base} (blocked by the transformed back-feed printable area)"
                            feed_coordinates = (
                                {"x": feed_rect.x, "y": feed_rect.y,
                                 "width": feed_rect.width, "height": feed_rect.height}
                                if feed_rect is not None else None
                            )
                        else:
                            message = base
                            feed_coordinates = None
                        issues.append(Finding(
                            signature.number, message, sheet.number, side, placement.panel,
                            page, placement.slot.page.id if placement.slot.page else None,
                            feed_coordinates,
                        ))
    return tuple(issues)


def ps_string(value):
    escaped = value.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    return f"({escaped})"


def render_panel(placement, sheet_height, rect=None, rotation=None):
    rect = placement.trim if rect is None else rect
    if rect is None:
        return []
    artwork_rotation = placement.rotation if rotation is None else rotation
    page = placement.slot.page
    bottom = sheet_height - rect.y - rect.height
    w, h = rect.width, rect.height
    inset = min(w, h) * 0.08
    return [
        "gsave", f"{rect.x:g} {bottom:g} translate",
        *([f"{w:g} {h:g} translate 180 rotate"] if artwork_rotation == 180 else []),
        f"0 0 {w} {h} rectclip",
        "0.96 setgray", f"0 0 {w} {h} rectfill",
        "0.22 0.38 0.32 setrgbcolor", f"0 {h * 0.82:g} {w} {h * 0.18:g} rectfill",
        "1 setgray", f"/Helvetica-Bold findfont {min(w, h) * 0.065:g} scalefont setfont",
        f"{inset:g} {h * 0.89:g} moveto {ps_string(page.title)} show",
        "0 setgray", f"/Helvetica findfont {min(w, h) * 0.041:g} scalefont setfont",
        *[f"{inset:g} {h * (0.73 - idx * 0.063):g} moveto {ps_string(line)} show"
          for idx, line in enumerate(page.lines)],
        f"{inset:g} {inset:g} moveto {ps_string(str(placement.slot.number))} show",
        "grestore",
        f"0 setgray 0.18 setlinewidth {rect.x:g} {bottom:g} {w} {h} rectstroke",
    ]


def postscript(layout):
    sheet_count = sum(len(signature.sheets) for signature in layout)
    lines = ["%!PS-Adobe-3.0", "%%Creator: FolioImpose", f"%%Pages: {sheet_count * 2}", "%%EndComments"]
    ordinal = 0
    for signature in layout:
        stock = signature.stock
        for sheet in signature.sheets:
            for side in ("front", "back"):
                ordinal += 1
                points = 72 / 25.4
                lines.extend([
                    f"%%Page: S{signature.number}-{sheet.number}-{side} {ordinal}",
                    f"<< /PageSize [{stock.width * points:.6f} {stock.height * points:.6f}] >> setpagedevice",
                    "gsave", f"{points:.12f} dup scale",
                ])
                feed_transform = (
                    signature.press.transform_for(stock)
                    if side == "back" and not signature.press.is_standard
                    else None
                )
                for placement in getattr(sheet, side):
                    if feed_transform is not None and placement.trim is not None:
                        # Product coordinates are the press back-feed frame:
                        # the rect is transformed and the artwork carries the
                        # registration rotation on top of its plate rotation.
                        feed_rect = feed_transform.map_rect(placement.trim)
                        feed_rotation = (placement.rotation + feed_transform.rotation) % 360
                        lines.extend(render_panel(
                            placement, stock.height, rect=feed_rect, rotation=feed_rotation,
                        ))
                    else:
                        lines.extend(render_panel(placement, stock.height))
                lines.extend(["grestore", "showpage"])
    return ("\n".join([*lines, "%%EOF"]) + "\n").encode("ascii")


def manifest(job):
    signatures = []
    for signature in job.layout:
        approval = job.approval_for(signature)
        press = signature.press
        feed_transform = (
            press.transform_for(signature.stock) if not press.is_standard else None
        )
        sheet_records = []
        for sheet in signature.sheets:
            record = {"number": sheet.number}
            for side in ("front", "back"):
                placements = getattr(sheet, side)
                records = [placement_record(p) for p in placements]
                if side == "back" and feed_transform is not None:
                    for item, placement in zip(records, placements):
                        if placement.trim is None:
                            continue
                        feed_rect = feed_transform.map_rect(placement.trim)
                        item["feed_trim"] = {
                            "x": feed_rect.x, "y": feed_rect.y,
                            "width": feed_rect.width, "height": feed_rect.height,
                        }
                        item["feed_rotation"] = (placement.rotation + feed_transform.rotation) % 360
                record[side] = records
            sheet_records.append(record)
        signatures.append({
            "number": signature.number, "first_logical_page": signature.first,
            "stock": asdict(signature.stock),
            "layout_sha256": fingerprint(signature), "signed_by": approval.signer,
            "press": press.record(),
            "sheets": sheet_records,
        })
    payload = {"format": 1, "job": job.name, "coordinates": "top-left millimetres", "signatures": signatures}
    if not job.press.is_standard:
        payload["press"] = job.press.manifest_block(job.stock)
    return payload


def export_job(job, target):
    findings = preflight(job)
    if findings:
        raise ValueError("\n".join(f"Signature {item.signature}: {item.message}" for item in findings))
    target = Path(target)
    package = io.BytesIO()
    with ZipFile(package, "w", compression=ZIP_DEFLATED) as archive:
        for name, data in (
            ("imposed.ps", postscript(job.layout)),
            ("manifest.json", json.dumps(manifest(job), ensure_ascii=False, indent=2).encode("utf-8") + b"\n"),
        ):
            archive.writestr(ZipInfo(name), data, compress_type=ZIP_DEFLATED)
    atomic_write(target, package.getvalue())
    return target
