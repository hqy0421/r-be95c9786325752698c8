"""Tests for the opposite-side back-clamp press and its feed coordinates.

Covers the feature contract:

* the new press is selectable and carries a 180-degree + clamp-shift back
  transform;
* the proofreading layout and binding reading order stay in the unfolded
  plate orientation regardless of press;
* preflight intercepts back trim against the transformed printable area;
* the manifest records enough of the transform (forward + inverse) to restore
  press coordinates to proof plate positions;
* changing back-feed parameters invalidates signed proofs;
* a back-preflight click resolves to the actually violating page even when the
  180 rotation puts the neighbour on the clicked plate position.
"""

import json
from pathlib import Path
import tempfile
import unittest
from zipfile import ZipFile

from folioimpose.imposition import Rect
from folioimpose.job import Job
from folioimpose.manuscript import Page
from folioimpose.output import export_job, manifest, preflight
from folioimpose.press import (
    CLAMP_SIDES,
    PRESS_OPPOSITE_CLAMP,
    PRESS_STANDARD,
    Press,
    hit_plate_placements,
    resolve_back_click,
)
from folioimpose.proofs import fingerprint

SAMPLES = Path(__file__).resolve().parent.parent / "samples"


def load_job(name="field-notes.json"):
    return Job.read(SAMPLES / name)


def wide_back_page():
    return Page.read(json.loads((SAMPLES / "back-wide-survey-r2.json").read_text(encoding="utf-8-sig")))


def page_numbers(placements):
    return tuple(p.slot.number if p.slot.page else None for p in placements)


class PressProfileTests(unittest.TestCase):
    def test_default_job_uses_standard_identity_press(self):
        job = load_job()
        self.assertTrue(job.press.is_standard)
        transform = job.press.transform_for(job.stock)
        self.assertEqual(transform.rotation, 0)
        self.assertEqual(transform.map_point(12.5, 33.0), (12.5, 33.0))
        self.assertNotIn("press", job.record())

    def test_opposite_clamp_profile_defaults_and_record_round_trip(self):
        press = Press.opposite_clamp()
        self.assertEqual(press.kind, PRESS_OPPOSITE_CLAMP)
        self.assertEqual(press.rotation, 180)
        self.assertEqual((press.clamp_side, press.clamp_shift), ("left", 8))
        record = press.record()
        self.assertEqual(record["kind"], "opposite-clamp")
        self.assertEqual(record["clamp_shift_mm"], 8)
        self.assertEqual(record["rotation_degrees"], 180)
        restored = Press.read(record)
        self.assertEqual(restored, press)

    def test_reader_accepts_aliases_and_string(self):
        for alias in ("opposite", "reverse-clamp", "back-clamp", "other-side"):
            press = Press.read(alias)
            self.assertEqual(press.kind, PRESS_OPPOSITE_CLAMP)
            self.assertEqual(press.rotation, 180)
        press = Press.read({"kind": "opposite_clamp", "clamp_side": "top", "clamp_shift_mm": 20})
        self.assertEqual((press.clamp_side, press.clamp_shift), ("top", 20))

    def test_invalid_press_parameters_are_rejected(self):
        with self.assertRaises(ValueError):
            Press.read({"kind": "unknown-machine"})
        with self.assertRaises(ValueError):
            Press(kind=PRESS_OPPOSITE_CLAMP, clamp_side="north", clamp_shift=1, rotation=180)
        with self.assertRaises(ValueError):
            Press(kind=PRESS_OPPOSITE_CLAMP, clamp_side="left", clamp_shift=-1, rotation=180)
        with self.assertRaises(ValueError):
            Press(kind=PRESS_OPPOSITE_CLAMP, clamp_side="left", clamp_shift=1.5, rotation=180)
        with self.assertRaises(ValueError):
            Press(kind=PRESS_OPPOSITE_CLAMP, clamp_side="left", clamp_shift=0, rotation=0)
        for side in CLAMP_SIDES:
            self.assertEqual(Press.opposite_clamp(side, 4).clamp_side, side)


class ProofOrderInvariantTests(unittest.TestCase):
    def test_switching_press_never_changes_slot_order_or_back_orientation(self):
        baseline = load_job()
        baseline_order = tuple(
            (sheet.number, side, page_numbers(getattr(sheet, side)))
            for signature in baseline.layout for sheet in signature.sheets
            for side in ("front", "back")
        )
        baseline_rotations = tuple(
            p.rotation for signature in baseline.layout for sheet in signature.sheets
            for side in ("front", "back") for p in getattr(sheet, side)
        )

        job = load_job()
        job.configure_press(Press.opposite_clamp("left", 8))
        order = tuple(
            (sheet.number, side, page_numbers(getattr(sheet, side)))
            for signature in job.layout for sheet in signature.sheets
            for side in ("front", "back")
        )
        rotations = tuple(
            p.rotation for signature in job.layout for sheet in signature.sheets
            for side in ("front", "back") for p in getattr(sheet, side)
        )
        self.assertEqual(order, baseline_order)
        # Long stock: the proof plate back stays canonical (2, 7) upright.
        outer_back = job.layout[0].sheets[0].back
        self.assertEqual(page_numbers(outer_back), (2, 7))
        self.assertEqual([p.rotation for p in outer_back], [0, 0])
        self.assertEqual(rotations, baseline_rotations)
        # Binding slots and folded reading order are untouched.
        self.assertEqual([slot.number for slot in job.layout[0].slots], list(range(1, 9)))
        self.assertEqual(
            {p.slot.binding for sheet in job.layout[0].sheets for side in ("front", "back")
             for p in getattr(sheet, side)},
            set(range(1, 9)),
        )

    def test_press_sample_fixture_loads_with_canonical_order(self):
        job = load_job("opposite-clamp-press.json")
        self.assertEqual(job.press.kind, PRESS_OPPOSITE_CLAMP)
        outer = job.layout[0].sheets[0]
        self.assertEqual(page_numbers(outer.front), (8, 1))
        self.assertEqual(page_numbers(outer.back), (2, 7))

    def test_press_is_carried_into_each_signature_snapshot_and_fingerprint(self):
        job = load_job()
        job.configure_press(Press.opposite_clamp("left", 8))
        signature = job.layout[0]
        self.assertEqual(signature.press, job.press)
        snapshot = signature.snapshot()
        self.assertIn("press", snapshot)
        self.assertEqual(snapshot["press"]["clamp_shift_mm"], 8)
        # The feed parameters are part of the signed identity.
        self.assertNotEqual(fingerprint(signature), fingerprint(load_job().layout[0]))


class BackFeedTransformTests(unittest.TestCase):
    def setUp(self):
        self.job = load_job()
        self.press = Press.opposite_clamp("left", 8)
        self.job.configure_press(self.press)
        self.stock = self.job.stock
        self.outer_back = self.job.layout[0].sheets[0].back
        self.transform = self.press.transform_for(self.stock)

    def test_known_180_plus_clamp_shift_mapping(self):
        p02, p07 = self.outer_back
        self.assertEqual((p02.slot.number, p07.slot.number), (2, 7))
        feed_p02 = self.transform.map_rect(p02.trim)
        self.assertEqual((feed_p02.x, feed_p02.y, feed_p02.width, feed_p02.height),
                         (237.25, 50.5, 135, 200))
        feed_p07 = self.transform.map_rect(p07.trim)
        self.assertEqual((feed_p07.x, feed_p07.y, feed_p07.width, feed_p07.height),
                         (36.75, 50.5, 135, 200))
        # The rotation swaps the panels: p02's feed rect occupies p07's
        # canonical plate x-range shifted by the clamp offset.
        self.assertAlmostEqual(feed_p02.x, p07.trim.x - 8)

    def test_clamp_side_controls_translation_direction(self):
        from folioimpose.press import clamp_translation
        self.assertEqual(clamp_translation("left", 8), (-8.0, 0.0))
        self.assertEqual(clamp_translation("right", 8), (8.0, 0.0))
        self.assertEqual(clamp_translation("top", 8), (0.0, -8.0))
        self.assertEqual(clamp_translation("bottom", 8), (0.0, 8.0))
        # The clamp vector is applied after the central 180 registration:
        # plate (0,0) first maps to (W, H), then shifts toward the clamp edge.
        top = Press.opposite_clamp("top", 8).transform_for(self.stock)
        self.assertEqual(top.map_point(0, 0), (425.0, 293.0))
        right = Press.opposite_clamp("right", 8).transform_for(self.stock)
        self.assertEqual(right.map_point(0, 0), (433.0, 301.0))
        bottom = Press.opposite_clamp("bottom", 8).transform_for(self.stock)
        self.assertEqual(bottom.map_point(0, 0), (425.0, 309.0))
        left = Press.opposite_clamp("left", 8).transform_for(self.stock)
        self.assertEqual(left.map_point(0, 0), (417.0, 301.0))

    def test_inverse_round_trips_points_and_rects(self):
        for x, y in ((0.0, 0.0), (425.0, 301.0), (44.75, 50.5), (300.0, 150.0), (-8.0, 250.5)):
            fx, fy = self.transform.map_point(x, y)
            rx, ry = self.transform.inverse_map_point(fx, fy)
            self.assertAlmostEqual(rx, x, places=9)
            self.assertAlmostEqual(ry, y, places=9)
        for placement in self.outer_back:
            feed = self.transform.map_rect(placement.trim)
            restored = self.transform.inverse_map_rect(feed)
            self.assertAlmostEqual(restored.x, placement.trim.x, places=9)
            self.assertAlmostEqual(restored.y, placement.trim.y, places=9)
            self.assertEqual(restored.width, placement.trim.width)
            self.assertEqual(restored.height, placement.trim.height)

    def test_descriptor_is_manifest_basis_with_inverse(self):
        descriptor = self.transform.descriptor()
        self.assertEqual(descriptor["rotation_degrees"], 180)
        self.assertEqual(descriptor["offset_mm"], {"x": -8.0, "y": 0.0})
        self.assertIn("feed_x = width_mm - plate_x + offset_x_mm",
                      descriptor["forward_map_plate_to_feed"]["x"])
        self.assertIn("plate_x = width_mm + offset_x_mm - feed_x",
                      descriptor["inverse_map_feed_to_plate"]["x"])
        block = self.press.manifest_block(self.stock)
        self.assertEqual(block["applies_to"], "back side only; front remains the laid-flat face frame")
        self.assertIn("back_coordinate_transform", block)


class TransformedPreflightTests(unittest.TestCase):
    def test_clean_opposite_job_signs_and_passes(self):
        job = load_job()
        job.configure_press(Press.opposite_clamp("left", 8))
        for number in (1, 2):
            job.sign(number, f"Proofreader {number}")
        self.assertEqual(preflight(job), ())

    def test_back_oversize_page_blocked_by_transformed_area_with_identity(self):
        job = load_job()
        job.configure_press(Press.opposite_clamp("left", 8))
        job.replace_page("p02", wide_back_page())
        issues = preflight(job)
        back_findings = [f for f in issues if f.side == "back" and f.page_id == "p02"]
        self.assertEqual(len(back_findings), 1)
        finding = back_findings[0]
        self.assertEqual((finding.signature, finding.sheet, finding.panel, finding.page), (1, 1, "left", 2))
        self.assertIn("transformed back-feed printable area", finding.message)
        self.assertEqual(finding.feed_coordinates,
                         {"x": 189.75, "y": 50.5, "width": 230, "height": 200})
        with self.assertRaisesRegex(ValueError, "trim"):
            job.sign(1, "Proofreader")
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "press.zip"
            target.write_bytes(b"previous package")
            with self.assertRaisesRegex(ValueError, "page 2"):
                export_job(job, target)
            self.assertEqual(target.read_bytes(), b"previous package")

    def test_front_preflight_remains_plate_coordinates_under_press(self):
        job = load_job()
        job.configure_press(Press.opposite_clamp("left", 8))
        oversize = Page.read(json.loads((SAMPLES / "wide-tide-map-r3.json").read_text(encoding="utf-8-sig")))
        job.replace_page("p03", oversize)
        issues = preflight(job)
        front = [f for f in issues if f.page_id == "p03"]
        self.assertEqual(len(front), 1)
        self.assertEqual((front[0].sheet, front[0].side, front[0].panel), (2, "front", "right"))
        self.assertIsNone(front[0].feed_coordinates)
        self.assertIn("Sheet 2 front right", front[0].message)

    def test_transformed_fit_matches_shared_rigid_area(self):
        # The transformed trim and transformed panel area move together, so a
        # page that fits the plate panel still fits the transformed panel.
        job = load_job()
        job.configure_press(Press.opposite_clamp("top", 12))
        signature = job.layout[0]
        for sheet in signature.sheets:
            for placement in sheet.back:
                from folioimpose.imposition import placement_fits
                self.assertTrue(placement_fits(placement, signature.stock, signature.press))


class FeedChangeInvalidationTests(unittest.TestCase):
    def _signed_opposite_job(self, side="left", shift=8):
        job = load_job()
        job.configure_press(Press.opposite_clamp(side, shift))
        for number in (1, 2):
            job.sign(number, f"Proofreader {number}")
        return job

    def test_signed_proofs_release_under_matching_feed(self):
        job = self._signed_opposite_job()
        self.assertTrue(all(job.approval_for(s) is not None for s in job.layout))
        with tempfile.TemporaryDirectory() as folder:
            target = export_job(job, Path(folder) / "press.zip")
            self.assertTrue(target.exists())

    def test_shift_change_invalidates_old_signatures(self):
        job = self._signed_opposite_job(shift=8)
        old_digests = {fingerprint(s) for s in job.layout}
        job.configure_press(Press.opposite_clamp("left", 12))
        self.assertEqual({fingerprint(s) for s in job.layout} & old_digests, set())
        self.assertTrue(all(job.approval_for(s) is None for s in job.layout))
        messages = [f.message for f in preflight(job)]
        self.assertEqual(sum("needs a signed proof" in m for m in messages), 2)
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(ValueError):
                export_job(job, Path(folder) / "press.zip")

    def test_clamp_side_change_invalidates_old_signatures(self):
        job = self._signed_opposite_job(side="left", shift=8)
        job.configure_press(Press.opposite_clamp("right", 8))
        self.assertTrue(all(job.approval_for(s) is None for s in job.layout))

    def test_switching_back_to_standard_requires_resign(self):
        job = self._signed_opposite_job()
        job.configure_press(Press.standard())
        self.assertTrue(all(job.approval_for(s) is None for s in job.layout))
        # The original signed evidence is preserved in history with its press.
        self.assertEqual(len(job.history), 2)
        self.assertTrue(all(a.signature.press.kind == PRESS_OPPOSITE_CLAMP for a in job.history))

    def test_resign_after_feed_change_allows_release_and_persistence_round_trips(self):
        job = self._signed_opposite_job(shift=8)
        job.configure_press(Press.opposite_clamp("left", 12))
        for number in (1, 2):
            job.sign(number, f"New Proofreader {number}")
        self.assertTrue(all(job.approval_for(s) is not None for s in job.layout))
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder) / "job.json"
            job.save(project)
            reopened = Job.read(project)
            self.assertEqual(reopened.press, Press.opposite_clamp("left", 12))
            self.assertTrue(all(reopened.approval_for(s) is not None for s in reopened.layout))
            package = Path(folder) / "press.zip"
            export_job(reopened, package)
            with ZipFile(package) as archive:
                manifest_data = json.loads(archive.read("manifest.json"))
            self.assertEqual(manifest_data["press"]["profile"]["clamp_shift_mm"], 12)


class ManifestAndPostScriptTests(unittest.TestCase):
    def setUp(self):
        self.job = load_job()
        self.job.configure_press(Press.opposite_clamp("left", 8))
        for number in (1, 2):
            self.job.sign(number, f"Proofreader {number}")
        self.folder = tempfile.TemporaryDirectory()
        self.target = Path(self.folder.name) / "press.zip"
        export_job(self.job, self.target)
        with ZipFile(self.target) as archive:
            self.names = archive.namelist()
            self.manifest_data = json.loads(archive.read("manifest.json"))
            self.ps = archive.read("imposed.ps").decode("ascii")

    def tearDown(self):
        self.folder.cleanup()

    def test_package_shape_and_manifest_basis(self):
        self.assertEqual(self.names, ["imposed.ps", "manifest.json"])
        basis = self.manifest_data["press"]["back_coordinate_transform"]
        self.assertEqual(basis["rotation_degrees"], 180)
        self.assertEqual(basis["offset_mm"], {"x": -8.0, "y": 0.0})
        self.assertIn("inverse_map_feed_to_plate", basis)
        # Every back placement carries feed coordinates that invert to its trim.
        transform = self.job.press.transform_for(self.job.stock)
        checked = 0
        for signature in self.manifest_data["signatures"]:
            for sheet in signature["sheets"]:
                for record in sheet["back"]:
                    if "feed_trim" not in record:
                        continue
                    checked += 1
                    feed_rect = Rect(**record["feed_trim"])
                    restored = transform.inverse_map_rect(feed_rect)
                    self.assertAlmostEqual(restored.x, record["trim"]["x"], places=6)
                    self.assertAlmostEqual(restored.y, record["trim"]["y"], places=6)
                    self.assertEqual(restored.width, record["trim"]["width"])
                    self.assertEqual(restored.height, record["trim"]["height"])
                    self.assertEqual(record["feed_rotation"], 180)
        self.assertGreater(checked, 0)

    def test_postscript_uses_back_feed_coordinates_and_keeps_front_plate(self):
        self.assertIn("%%Pages: 8", self.ps)
        back_page = self.ps.split("%%Page: S1-1-back 2\n", 1)[1].split("%%Page:", 1)[0]
        front_page = self.ps.split("%%Page: S1-2-front 3\n", 1)[1].split("%%Page:", 1)[0]
        # p02 (outer back left plate, title "Route Overview") is emitted at
        # its transformed feed rect with the 180 registration rotation.
        self.assertIn("237.25 50.5 translate", back_page)
        self.assertIn("135 200 translate 180 rotate", back_page)
        self.assertIn("(Route Overview) show", back_page)
        # Front page p03 on sheet 2 still uses the plate coordinate.
        self.assertIn("245.25 50.5 translate", front_page)
        self.assertIn("(Tide Window) show", front_page)

    def test_standard_manifest_has_no_press_basis_block(self):
        job = load_job()
        for number in (1, 2):
            job.sign(number, f"Proofreader {number}")
        data = manifest(job)
        self.assertNotIn("press", data)
        self.assertTrue(all("feed_trim" not in rec
                             for signature in data["signatures"] for sheet in signature["sheets"]
                             for rec in sheet["back"]))


class BackClickResolutionTests(unittest.TestCase):
    def test_click_on_rotated_violation_selects_actual_page_not_neighbour(self):
        job = load_job()
        job.configure_press(Press.opposite_clamp("left", 8))
        job.replace_page("p02", wide_back_page())
        back = job.layout[0].sheets[0].back
        transform = job.press.transform_for(job.stock)
        # Feed-coordinate point inside the transformed wide p02 rect.  Read as
        # a raw plate point it falls inside the neighbour p07's plate rect.
        feed_x, feed_y = 300.0, 150.0
        naive_owner = hit_plate_placements(back, feed_x, feed_y)
        self.assertEqual(naive_owner.slot.page.id, "p07")
        owner = resolve_back_click(back, transform, feed_x, feed_y, violation_page_ids={"p02"})
        self.assertEqual(owner.slot.page.id, "p02")
        self.assertEqual(owner.slot.number, 2)

    def test_click_at_transformed_normal_panel_also_resolves_through_inverse(self):
        job = load_job()
        job.configure_press(Press.opposite_clamp("left", 8))
        back = job.layout[0].sheets[0].back
        transform = job.press.transform_for(job.stock)
        p02 = back[0]
        feed_center = transform.map_point(
            p02.trim.x + p02.trim.width / 2, p02.trim.y + p02.trim.height / 2
        )
        owner = resolve_back_click(back, transform, *feed_center)
        self.assertEqual(owner.slot.page.id, "p02")

    def test_click_outside_everything_returns_none(self):
        job = load_job()
        job.configure_press(Press.opposite_clamp("left", 8))
        back = job.layout[0].sheets[0].back
        transform = job.press.transform_for(job.stock)
        self.assertIsNone(resolve_back_click(back, transform, -500.0, -500.0))


class DeskModuleImportTests(unittest.TestCase):
    def test_desk_module_imports_without_display(self):
        import folioimpose.desk as desk
        self.assertTrue(hasattr(desk.Workbench, "configure_press"))
        self.assertTrue(hasattr(desk.Workbench, "focus_issue"))
        self.assertTrue(hasattr(desk.Workbench, "canvas_clicked"))


if __name__ == "__main__":
    unittest.main()
