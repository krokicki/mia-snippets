# imagej-roi-zip-composite-tiff-all-slices-i1571

A label only. It reads one **ImageJ ROI zip** (a RoiSet as the ROI Manager saves it: one `.roi` per object) whose
outlines were drawn on **one 2D view of a z stack** and stand for the object through the whole stack, and presents
it on the grid of the **TIFF stack** it was drawn on: `zyx`, the same outline on **every slice** (`yx` for a TIFF
of one plane). It fills **composite ROIs** (ImageJ's ShapeRoi), which no other ROI reader of the catalog does.

Bind the stack itself as raw with a TIFF snippet (`tiff-imagej-hyperstack-axes-range-i1514` gives `zcyx`); the
label has the raw's z, y and x. `imagej-roi-zip-tiff-stack-planes-i872` draws each ROI on the one plane its
header names and refuses composites; `imagej-roi-zip-tiff-grid` draws plain outlines on one `yx` plane. Use this
snippet where the record says the outline is the object's in every slice. No ImageJ ROI library is on the harness
allowlist, so `snippet.py` parses the `.roi` files itself (`struct`).

Written for Zenodo 7634536 (mtFociCounter, NIH 3T3 cells): 444 input stacks (ImageJ hyperstacks, 3 channels,
7 to 12 slices of 2048 x 2048 in the files opened) in three zips, each with a `<input>.tif_rois.zip` of
hand-drawn cell outlines. The tool cuts every outlined cell out of the whole stack and analyses its projection.

## `urls: [<ROI zip>, <its TIFF>]`

Exactly two urls, in any order, no globs. The one whose file name ends in `.zip` is the ROI zip, the other is
the TIFF. Each is a plain URL or a zip member (`<zip url>::<member>`), so the ROI zip may be a zip nested in a
zip, as it is in the Zenodo record. One input is one array: a binding lists an entry per input stack and, where
an input was outlined twice (`_seg01`, `_seg02`), a label per ROI zip with its own `label_key`.

### The TIFF gives the grid, from its header

The number of slices, the y and x size and the voxel size. No pixel is read.

- A plain file or a stored zip member is opened by range: tifffile reads the headers of `series[0]`.
- A **deflated zip member** cannot be read by range (`io.open` raises `NeedsFetch`). The snippet then opens the
  zip that holds it by range and inflates the member's first bytes only, as far as the first TIFF page needs
  them and never past 1 MiB. An ImageJ hyperstack says everything on that page (`channels`, `slices`, `frames`,
  the page's height and width, the calibration), so nothing more is fetched.
- Where the first page does not settle the stack the way tifffile does (not an ImageJ file, samples per pixel,
  an `images` count that is not channels x slices x frames, compressed or tiled pixels, a file too short for
  its pixels, metadata longer than 1 MiB, or a zip that cannot be read by range), the member is staged whole
  with `io.fetch` and tifffile reads it.
- The stack has at most one each of channels (tifffile `C`) and slices (`Z`, or the pages `I`/`Q` of a plain
  multi-page TIFF), besides `Y`, `X` and RGB samples (`S`). **A TIFF with a time axis is refused**: that an
  outline holds for every frame of a series is another claim than that it holds through z.
- Voxel size: OME `PhysicalSize`, or ImageJ `unit` with `X/YResolution` and, for a stack of slices, `spacing`
  as z. `None` when the file does not say.

### The ROI zip

Read whole at open (by range when stored, staged when it is a deflated member; a few kB). Members not ending in
`.roi`, and macOS AppleDouble copies (`__MACOSX/`, `._*`), are passed over. An ROI's **name** is its member's
name without `.roi`, which is what the ROI Manager lists; its **number** is its 1-based position among the
`.roi` members of the zip's directory.

**What is drawn.**

| ROI | drawn as |
|---|---|
| composite (a `.roi` with a shape array; its type byte says rectangle) | the path's sub-paths filled together by the **even-odd rule**: a sub-path inside another is a hole, one inside that an island. The array holds segments in image coordinates: 0 move (starts a sub-path), 1 line, 2 quadratic curve, 3 cubic curve, 4 close (back to the sub-path's start); a sub-path left open is closed. A curve is flattened into four line pieces per pixel of its control polygon's length (8 to 512 pieces). |
| polygon, freehand, traced (types 0, 7, 8) | one closed outline, filled the same way. Float coordinates are used when the header says they follow (sub-pixel option, version 222 and later). |
| rectangle (type 1 without a shape array) | the pixels `left <= x < right`, `top <= y < bottom` of its bounding box. |

An integer coordinate is a pixel corner (ImageJ's convention) and a pixel belongs to the ROI when the outline
encloses its centre. Anything else (oval, line, polyline, angle, point, a rounded rectangle, the ellipse, rotated
rectangle, text, arrow and image subtypes) raises at open with the ROI's name and type and the list of ROIs,
unless `exclude` names it. An area partly outside the image is clipped (the record has outlines that pass the
image edge, x -24..504 and y 971..2059 on 2048 x 2048); one wholly outside raises (wrong image).

**Along z: every slice.** The outline is 2D and the label says the same `(y, x)` pixels on every slice of the
stack. That is a statement about the dataset, taken from how the outlines were made and used, not from the
`.roi` file, whose position only says what was on screen when the ROI was added:

- An ROI may name a stack position (1-based, ImageJ's order, channels fastest) or a hyperstack position
  (channel, slice, frame). The snippet requires each to exist in the TIFF (else: wrong image) and to lie on the
  **first slice or on none**: a stack position up to the number of channels, a hyperstack slice of 0 or 1. That
  is what a set drawn on one view of the stack looks like. The channel is not used.
- An ROI that names a later slice raises, with every such ROI and its slice: ROIs spread over slices may each
  annotate its own slice, which is `imagej-roi-zip-tiff-stack-planes-i872`'s reading. `ignore_slice: true`
  draws them on every slice all the same.
- In the Zenodo record every ROI opened (228 ROIs of 79 ROI zips, an eighth to a fifth of those of each of
  the three zips) carries stack position 1, 2 or 3 of a 3-channel stack, the first slice with one of the channels shown,
  and no hyperstack position. The tool's own output shows the outline is applied to all slices: see
  "Tested on".

**Values.** `uint16` (`uint32` past 65,535 ROIs), 0 where no ROI is. A pixel holds its ROI's number, so the ids
are positions in the zip: an instance label of anonymous objects, whose ids mean another object in every zip.
Where two ROIs overlap, the later one in the zip is kept.

**Access `plane`.** A read costs no bytes. An ROI's mask is filled when a read first meets its box, and a read
paints the box it asks for once and repeats it for the slices it asks for.

The opened array also carries `rois`: for every ROI of the zip its `number`, `name`, `type`, `position` (the
header's words) and `id` (0 when left out).

## Params

Neither needs `harness describe`: each is chosen from this snippet's own errors, which list every ROI of the
zip as `<number>: '<name>' <type>, <position>, x <left>..<right>, y <top>..<bottom>`.

- `exclude`: names of ROIs to leave out, exactly as stored. For an ROI that is not an annotated object (a
  reference frame, a scale bar's box) or of a type that is not read. **How to choose:** bind without it; an ROI
  that cannot be read raises with the list, and any name the zip cannot have (`exclude: ['?']`) raises with it
  too. A name the zip does not hold raises, so a binding per zip names that zip's own ROIs. The other ROIs keep
  their numbers.
- `ignore_slice`: `false` by default. Set `true` only when open raises `... ROI(s) name a slice behind the first
  of the stack ...` **and** the record's documents say the outlines hold through the whole stack (each object
  outlined once, analysed as a projection or a volume). The error names the ROIs and their slices. When the
  ROIs are per-slice annotations, bind `imagej-roi-zip-tiff-stack-planes-i872` instead.

## Known limits

- One ROI zip and one TIFF (`series[0]`) per array; no time axis.
- The outline is the same on every slice: the label does not know where along z the object ends, and a cell
  that the stack only grazes is labelled through all of it.
- The fill is the pixel-centre even-odd rule. For outlines along pixel edges (integer coordinates, as a mask
  turned into a selection has them, and as every ROI of the Zenodo record has) that is exact. For slanted edges
  and curves ImageJ's own mask may differ at pixels whose centre an edge passes within a small fraction of a
  pixel, and ImageJ flattens curves in its own steps.
- Ovals, lines, points and text ROIs are not read. Names stored in the `.roi` header, colours, groups and
  properties are not read. A rectangle is its integer bounding box.
- What was read through the harness on real data is in "Tested on". Run on synthetic input only (hand-encoded
  `.roi` files and tifffile-written stacks through the loader and `io` over the harness's range server, 14
  tests): composites with a hole and an island, open sub-paths and lines after a close, quadratic and cubic
  curves (a circle of four cubics against the disc, a parabola against its formula), 120 random shapes of 1 to
  4 sub-paths with integer and float vertices against a per-pixel, per-edge even-odd reference (whole grid and
  clipped boxes), plain polygon, freehand, traced and float outlines, rectangles, clipping, every refusal, the
  slice rule with stack and hyperstack positions and `ignore_slice`, `exclude`, regions (indices, steps,
  negative steps), stored and deflated members of an outer zip, `yx`, `ZYX`, `CYX` and plain multi-page TIFFs,
  the time axis refusal, and `uint32` past 65,535 ROIs.

## Tested on

`zenodo-7634536-mtfocicounter-3t3-nucleoids` (examples/): three input stacks, one of each of the record's zips,
and four ROI sets. All members are deflated (the stacks to a third of their size).

| raw | stack (ImageJ 1.53t hyperstack, uint16) | ROI zip | ROIs | labelled pixels of a slice |
|---|---|---|---|---|
| 0 | `01_03.../20221022_s3_3t3dsRed_wt_DAPI_DNA647_1.tif`, 12 x 3 x 2048 x 2048 | `_seg01/outCells_20221102/..._1.tif_rois.zip` | 2 composites (3 and 1 sub-paths), stack position 2 | 312,913 + 705,678 |
| 0 | the same | `_seg02/outCells_20221103/..._1.tif_rois.zip` | 1 composite, stack position 2 | 831,390 |
| 1 | `01_01.../20221022_s2_3t3dsRed_no1_DAPI_DNA647.tif`, 8 x 3 x 2048 x 2048 | `outCells_20221102/....tif_rois.zip` | 3 composites, stack position 1 | 215,144 + 114,877 + 320,725 |
| 2 | `01_02.../20221223_s1_3t3dsRed_rho0_DAPI_DNA647.tif`, 7 x 3 x 2048 x 2048 | `outCells_20221223/....tif_rois.zip` | 3 composites, stack position 1 | 339,840 + 308,680 + 333,040 |

- **The ROIs.** Version 228, type byte rectangle, a shape array of 5,514 to 11,662 floats: moves, lines and
  closes only, every coordinate a whole number (outlines along pixel edges), no hyperstack position. ROI
  `0002-1446-1347` of raw 0 has three sub-paths: the cell's outline (313,270 pixels by the shoelace formula) and
  two holes inside it of 315 pixels and of 1 pixel, wound the other way. Its filled mask has 312,954 pixels =
  313,270 - 315 - 1, and the other ROI's 705,678 is its outline's area, so the fill agrees with the geometry to
  the pixel. The two ROIs overlap in 41 pixels, which the later one keeps.
- **Every slice, from the tool's output.** The record holds, for each ROI, the tool's cut-out
  `<input>.tif_cell<n>.tif`. For both ROIs of raw 0 it is 3 channels of the ROI's bounding box (738 x 732 at
  x 981..1713, y 1077..1815, and 1910 x 830), and for the first, compared in full, **every pixel of all three
  channels equals the maximum over all 12 slices** of the input in that box, while a single slice equals it in
  5 to 14 % of the pixels. So the outline, which names only "stack position 2" (channel 2 of slice 1), is
  applied by the tool to the whole stack: the cell is everything under the outline in every slice.
- **The mask, from the tool's output.** The tool's `mitoBinary_..._cell<n>.tif` (the mitochondria it segments
  inside the cell) lies inside the filled outline: cell 1 has 134,931 pixels, none outside the mask and 137 on
  its inner border; cell 0 has 86,216, of which 2 lie outside: the 1-pixel hole and a one-pixel tip of the
  other hole. The mask is cut off exactly where this snippet's fill ends, and the offset of the bounding box is the
  ROI's.
- **On the cells.** In raw 0 the two outlines enclose 24.3 % of the image and 74.6 % of the projected signal
  above background of channel 1 (mitochondrial dsRed), and drawn over channel 1 they run around the
  mitochondrial networks of two neighbouring cells, each around one nucleus of channel 2, on the projection, on
  slice 0 and on slice 11 alike: corner, y/x order and z are the raw's.
- **Voxel size**, as the files state it: x 60.29 nm, y 60.25 nm (the files' `XResolution` and `YResolution`
  differ in the fifth digit), z 275, 262.5 and 255.7 nm (`spacing`) for the three stacks; the raw's reader
  takes the same tags.
- **Cost.** Opening a label costs the outer zip's directory, the first 1 MiB block of the stack member and
  the ROI zip: 3.3 to 4.0 MB for the first label of an outer zip, 10 kB for a second label on the same stack.
  The four labels of the example open and read for 11.2 MB together; the stacks are not fetched for them.
- `harness smoke`: raw `[12, 3, 2048, 2048]`, `[8, 3, 2048, 2048]`, `[7, 3, 2048, 2048]`, labels
  `[12, 2048, 2048]` twice, `[8, 2048, 2048]`, `[7, 2048, 2048]`, ok, no errors, 247,942,617 bytes fetched, of
  which the raw's snippet stages the three deflated stacks. The warnings are the labels' dtype (`uint16` ids
  against the record's `unknown` for the ROI sets). `harness crop --n 4`, `verify` and `preview`: 4 crops, 2
  placed on an annotation, no errors.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
