# FolioImpose

A desktop workbench for imposing an approved manuscript into nested single-fold booklets. The bundled job and artwork are synthetic. The app uses Python 3.11 and the standard library. Install Tk with your Python distribution if it is packaged separately (for example, `python3-tk` on Debian). Run from the repository root.

```text
python -B -m folioimpose
python -B -m unittest discover -s tests -v
```

A graphical desktop is required for the app. The tests run without a display or network.

## Review and release the sample

1. Select **Tide Window** in the approved manuscript. It belongs to signature 1, sheet 2, front right. Switch to **Back** and **Folded** to inspect the reverse and the binding order.
2. Use **Sign signature** for signature 1 and signature 2. The latter contains logical pages 9–11 followed by five padding slots.
3. Select logical page 3 and use **Replace selected page** with `samples/tide-window-r2.json`. Page 3 remains in front right on the second sheet. Signature 1 requires a new proof. Signature 2 keeps its approval. **Proof history** opens the original signed artwork and paper geometry. **Current layout** returns to the live project.
4. Sign signature 1 again, review **Preflight**, then choose **Export press package**. The resulting ZIP contains artwork in `imposed.ps` and the associated signed geometry in `manifest.json`. Save the working state with **Save as** and reopen the JSON project later.
5. The alternate material `samples/wide-tide-map-r3.json` exceeds its printable panel and causes preflight to block approval and export. **Paper & fold** lets you change dimensions, edge allowance, device turnover and signature capacity.

### Try the opposite-side back-clamp press

`samples/opposite-clamp-press.json` opens a project configured for the new machine: the back is clamped from the opposite edge, so its back-feed registration is the proof plate rotated 180° and shifted 8 mm toward the left clamp.

- The **Back** proofreading view still shows the unfolded sheet in its canonical orientation — outer sheet back pages 2 (left) and 7 (right), drawn upright. Switching presses never changes slot assignments or the folded binding reading order.
- The **Back preflight (press coords)** toggle redraws the back in the machine's feed frame: the 180° registration swaps the panels. Red outlines mark trim blocked by the transformed printable area. Clicking a red panel — or selecting a back finding in **Preflight** and pressing Return / double-clicking / choosing **Go to selected finding** — selects the actual violating manuscript page; the click is mapped back through the inverse transform first, so the rotated neighbour occupying the clicked plate position is never selected by mistake.
- **Press & back feed** chooses the machine (`standard` plate feed or `opposite-clamp`), the clamp side and the clamp translation in millimetres. Changing any back-feed parameter changes the signature fingerprint: old signed proofs can no longer be released and each affected signature must be signed again. The superseded proof remains available in **Proof history**.
- Sign both signatures and choose **Export press package**. `manifest.json` adds a `press.back_coordinate_transform` block with the frame conventions, offset and both forward/inverse maps; each back placement also carries `feed_trim` and `feed_rotation`. Applying the inverse map to a feed rectangle restores the proof plate trim exactly. `imposed.ps` emits back panels in those back-feed coordinates while front pages keep the plate frame.
- `samples/back-wide-survey-r2.json` is a 230 mm-wide replacement for logical page p02; replacing page 2 with it makes the transformed back preflight block signature 1 before signing or export.

## Project and press conventions

- V1 JSON projects embed the logical pages, current stock, signed history and the active approval digests. `samples/field-notes-v1-proof-history.json` is a V1 fixture with an active signature 2 proof and a superseded signature 1 proof after changing p03 to r2.
- The device convention starts with the laid-flat front face, origin at top left. Long turnover uses a vertical flip axis. Short turnover uses the horizontal flip axis, so viewing the reverse uses swapped slots and 180° artwork rotation relative to long turnover.
- Printed artwork is synthetic printable ASCII. The PostScript emits each sheet's front then back at media size. Feed orientation follows the manifest's turnover setting. Review duplex and media setup with the press operator.
- The sheet's fold bisects the stock. Trim is centered in the printable half after accounting for the outside allowance. The manifest uses top-left millimetres. PostScript converts them to bottom-left coordinates in printer points.
- Each binding slot appears once on a physical side. Unused end slots are padding. An edit invalidates each changed signature until it is signed again. The last approved artwork remains available in proof history, including after saving and reopening.
- The `opposite-clamp` press (`folioimpose/press.py`) is a second device family for a back gripped from the other side. Its back-feed frame is the top-left proof plate frame under a rigid 180° registration about the sheet centre plus a translation toward the selected clamp edge (`left`/`right`/`top`/`bottom`, shift 0–400 mm). The proofreading canvas, tree selection and folded order always use the plate frame; only transformed back preflight geometry, the back-side PostScript coordinates and the manifest `feed_*` records use the feed frame. The manifest records the transform and its inverse formula so press coordinates can be restored to 校对版位 (proof plate positions).
- The press profile is part of a signature snapshot only when it differs from the default `standard` plate feed (the snapshot gains a `press` block). Changing the press kind, clamp side or clamp shift therefore changes `layout_sha256` and drops the active approval exactly like an artwork or stock change; V1 projects without a `press` block keep their original snapshots, digests and history verification.
