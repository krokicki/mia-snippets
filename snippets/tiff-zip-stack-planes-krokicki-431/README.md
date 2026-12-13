# tiff-zip-stack-planes-krokicki-431

Reads one grey TIFF stack (zyx; a zip member `<zip url>::<member>` or a plain URL) and presents **listed planes
of it, cut along z, y or x**, as a zyx stack of those planes in the order listed. Exactly one URL per array.

It is for the raw volume of a label stack that holds selected, non-contiguous sections of that volume in one
orientation: the label keeps its own reader, and this snippet gives the raw the label's shape, page for page.

| `axis` | page k of the array | array shape for a file `Z x Y x X` |
|---|---|---|
| `z` | `file[p, :, :]`: rows = file y, columns = file x | `(n, Y, X)` |
| `y` | `file[:, p, :]`: rows = file z, columns = file x | `(n, Z, X)` |
| `x` | `file[:, :, p]`: rows = file z, columns = file y | `(n, Z, Y)` |

with `p = positions[k] - 1` and `n = len(positions)`. Rows and columns ascend as the file's axes do unless
`flip` says otherwise. Every value returned is a value of the file: nothing is interpolated, filled in, rescaled
or renumbered.

Why it exists: `zenodo-7120569-poplar-leaf-microct-dehydration` has five microCT volumes (one per time point)
and fifteen label stacks, each holding 10 to 25 hand-labelled sections of one volume: paradermal (z planes),
cross (y planes) or longitudinal (x planes), at the 1-based positions of `Labeled_slices_positions.txt`.
`tiff-zip-member-krokicki-17` and `tiff-zip-member-box-i90` cut only contiguous runs, and none reslices along y
or x, so smoke of the whole raw against a label failed (`label 0 zyx [11, 1028, 1350] does not match raw 0 zyx
[1028, 1119, 1350] outside c`). Placing the label pages into a volume of the raw's shape is not an option: 0 is
a class of these labels.

## What it reads

- **The file.** tifffile's `series[0]`, which must be one stack of grey pages: axes `ZYX`, `QYX` or `IYX` after
  size-1 axes are dropped. A single page, an RGB or a multi-channel file raises, naming the file's axes and
  shape (`tiff-zip-member-krokicki-17` reads those).
- **Access.** With `axis: y` or `x` a plane crosses every page of the file, so the file is staged whole with
  `io.fetch` (`access: file`). With `axis: z` a stored member or a plain file is opened with `io.open`
  (`access: plane`) and a deflated member, which raises `NeedsFetch`, is staged whole (`access: file`). `io`
  stages a file once however many arrays of a binding name it. `open_array` reads headers only.
- **A read takes the rows it is asked for.** An uncompressed stack whose planes lie one after another (ImageJ's
  layout, also behind a single IFD past 4 GiB; tifffile's `series.dataoffset`, checked against the file's
  length at open) is read by byte offset: of each file plane a region touches, one read from the first to the
  last row asked for, and of a single row only from the first to the last column. A 256 x 256 box of an
  `axis: y` page is 256 reads of 256 samples; of an `axis: x` page 256 reads of 256 file rows; of an `axis: z`
  page one read of 256 rows. Any other stack (compressed pages, a predictor, pages not contiguous) is decoded
  page by page with tifffile, each page a region touches whole, which is what such a format makes it.
- **dtype** is the file's. **Voxel size** is the file's (OME `PhysicalSize*`, or ImageJ `unit` +
  `X/YResolution` + `spacing`), moved with the axes: the array's y and x have the sizes of the file axes they
  show, and its z has the size of the file axis the planes are cut across. An axis the file does not state is
  left out; `None` when it states none.

## Params

`axis` and `positions` are both needed. They are declared optional so that the snippet, not the loader, answers
when one is missing: the error then says what the file offers. None needs `harness describe`.

- `axis`: `z`, `y` or `x`. Chosen by page shape: the axis whose pages have the label stack's page size. Left out
  or wrong, the error lists all three, e.g. `the file is zyx [1028, 1119, 1350] uint8, which offers axis z:
  positions 1..1028, pages of 1119 x 1350 (rows = file y, columns = file x); axis y: positions 1..1119, pages of
  1028 x 1350 (rows = file z, columns = file x); axis x: positions 1..1350, pages of 1028 x 1119 (rows = file z,
  columns = file y)`. A label's shape is in smoke's own error (`label 0 zyx [11, 1028, 1350] does not match
  raw ...`). Where two axes have the same length the shape does not decide and the measurement below does.
- `positions`: a list of whole numbers, the 1-based plane numbers along `axis`, one per page of the label and
  in its page order, as the deposit lists them (a text file, the file names, the paper). Index = position - 1.
  A number outside `1..length` raises, naming the numbers and the length; so does a value that is not a list of
  whole numbers. A deposit that counts from 0 needs each number raised by one. The list need not ascend, and a
  number may repeat.
- `flip`: `y`, `x` or `yx`; leave it out for pages as the file has them. `y` reverses a page's rows, `x` its
  columns. It is for a label stack that was saved mirrored against the volume, which its own reader cannot
  undo; the raw and the label are then on one grid that is mirrored against the file.

**`flip` and `positions` are measured, never assumed.** Page shapes cannot tell a mirrored page from a plain
one, and a page one plane off looks plausible. The measure used here needs only the two arrays, read through
their snippets: eta2, the share of the raw's variance that the label's classes explain (between-class variance
of the raw's values grouped by label value, over their total variance), over all pages of a stack. Compute it
for the label as stored and with its rows, its columns and both reversed, and for the positions as listed, one
less and one more. The right reading stands far apart from the others (0.73 against at most 0.07 below), and a
`flip` that comes out of it goes into the binding with those numbers in `reasons`. A flat background alone does
not decide it: rows that are background in the label are flat in the raw under a left-right mirror too.

## Known limits

- The array's z axis is a list of planes, not a sampled axis: its voxel size is the thickness of one plane, and
  the distance between two pages is the difference of their positions times that. A crop is a plane of it, which
  is true to the file; a crop with depth along z would stack sections that are not adjacent.
- With `flip`, a crop's `box` counts on the mirrored page: with `flip: x`, column j is file index
  `length - 1 - j` on the file axis the columns show.
- A whole page of an `axis: x` array reads every file plane whole (the columns of a row are not adjacent to
  the next row's), so it costs one pass over the file; boxes cost what they span. The harness reads boxes of an
  `access: file` array.
- A stack that is not stored contiguously and uncompressed is decoded page by page: a box of an `axis: y` or
  `x` page then decodes one whole page per row of the box.
- A deflated zip member is staged whole, however large.
- Only `series[0]`; no channel axis, no time axis, no pyramid levels. `voxel_size_nm` units other than
  nm/µm/mm are treated as unknown.
- The offset path trusts the layout tifffile reports: an ImageJ description that states the wrong number of
  images is read with the wrong shape, as ImageJ would read it.

## Example

`examples/zenodo-7120569-poplar-leaf-microct-dehydration.yaml`: all fifteen label stacks, each paired with its
own raw entry on the time point's `PAGANIN-8bit_AOI.tif` (zyx `Z x 1119 x 1350` uint8, Z = 1152, 1140, 1134,
1142, 1028 for times 1 to 5; an uncompressed ImageJ 1.52m stack of 1.55 to 1.74 GB with one IFD per plane and
the planes contiguous from byte 263, a deflated member of a 0.59 to 0.72 GB zip). Labels are read by
`tiff-zip-member-krokicki-17` without params.

| stacks | `axis` | array | pages per stack |
|---|---|---|---|
| PARADERMAL, times 1-5 | `z` | `(n, 1119, 1350)` | 22, 13, 11, 10, 13 |
| CROSS, times 1-5 | `y` | `(n, Z, 1350)` | 20, 10, 11, 11, 11 |
| LONGI, times 1-5 | `x` | `(n, Z, 1119)` | 25, 13, 13, 13, 13 |

What was measured on the real files, through this snippet and the label's, the harness's loader and `io`
(eta2 as above, over all pages of a stack):

- **Orientation, all 15 stacks.** For 14 stacks the label as stored gives 0.73 to 0.77, and with rows, columns
  or both reversed at most 0.07. **Time 1 LONGI is saved mirrored left to right**: 0.048 as stored (0.03 to
  0.09 on each of its 25 pages), 0.726 with its columns reversed (0.69 to 0.76 per page), 0.014 with rows or
  both reversed. It is bound with `flip: x`; read as bound it gives 0.7256.
- **Positions.** 1-based as the list says: positions counted from the axis's far end give at most 0.07 in any
  orientation, and the listed positions beat one less and one more in 14 stacks (time 5 CROSS: 0.7335 against
  0.7294 and 0.7296). In time 2 PARADERMAL one less ties (0.7652 against 0.7651; one more 0.7585): nine of its
  13 pages peak at the listed plane or within a flat run around it and four (positions 100, 950, 1000, 1050,
  near the leaf surfaces) one or two planes lower, by at most 0.03. The list is bound as it stands.
- **Time 4 PARADERMAL** has 10 pages and is named `0050to950by100`; the list gives 8 numbers (no 550, no 650).
  Each page against the raw z planes 50, 100, ... 950: page k matches position 50 + 100k best for every k
  (0.52 to 0.86 there, 0.85 and 0.86 for pages 5 and 6 at 550 and 650, at most 0.36 anywhere else). All 10
  pages are bound at 50..950 by 100.
- **Values.** Every stack holds {0, 100, 152, 170, 202, 255}. Rows that are all 202 (outside the leaf) are flat
  in the raw (std 3 to 7 against 30 to 34 for the other rows, CROSS and LONGI of times 1 and 5).
- **Reads.** A 256 x 256 box equals the same box of the whole-array read for every raw as bound (one of them
  with `flip`).

`harness smoke` on the binding: `ok`, no warnings, no errors, the 15 raw shapes equal to the 15 label shapes.
Cold, the five zips are 3,433,960,028 B (2.5 to 3.5 minutes each from Zenodo, which answers many range
requests with 429 and a wait); the label stacks are read by range. `harness crop --n 4` made 4 of 4 crops
(2 placed on an annotation), none rejected.

Not from real data, on files written for the purpose and served by the harness's range server (41 cases): the
three axes against numpy indexing on ImageJ stacks as deflated member, stored member and plain file, with
integer and slice regions, steps, reversed and empty slices; `flip` in its four forms; uint8, uint16, float32;
big-endian files; a one-IFD stack and one cut short; zlib-compressed pages with and without a predictor and
non-contiguous pages (the page-by-page path); the bytes each read takes; and every error above.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
