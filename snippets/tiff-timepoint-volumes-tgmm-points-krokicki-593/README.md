# tiff-timepoint-volumes-tgmm-points-krokicki-593

A time series kept as **one multi-page TIFF volume per time point** (every page a z plane), read as **one `tzyx`
array**, and the **TGMM tracking documents** of such a series (`GMEMfinalResult_frame####.xml`, one per time
point) read as the `tzyx` instance label on its grid.

Written for `idr0051-zebrafish-tailbud-lightsheet-tracking` (IDR idr0051, Fulton et al.): light-sheet stacks of
zebrafish tailbuds with H2B-GFP nuclei, one TIFF per time point, and the tracks of the nuclei of the
neuromesodermal progenitor zone, one document per time point. The readers that were there read one time point
(`tiff-zip-member-krokicki-17`, `tgmm-xml-points-tiff-stack-krokicki-126`) or one page a file
(`tiff-series-glob`); a record with time is one array with `t` (SPEC §2).

One snippet reads both arrays, and **the urls decide which**:

| the urls hold | the array |
|---|---|
| only TIFF stacks (`.tif`, `.tiff`) | the raw: frame i is the pixels of one file |
| TIFF stacks and TGMM documents (`.xml`) | the label: frame i is the nuclei of one document, on the stacks' grid |

- **URLs.** Plain file urls, `<dir>/::<glob>` over an HTTP directory index, `<zip>::<member>` and
  `<zip>::<glob>`, in any order and any number; globs are expanded with `io.expand`. A file is a stack or a
  document by the end of its name; any other name is refused. **Bind a label with its raw's own stack urls
  beside its documents**: the stacks give the label its grid and its frames.
- **Frame order is the number in the name**, never the place in the sorted urls. A stack is numbered by the one
  `_t<digits>_` field of its name (`..._p00_c00_t0012_reg_preview.ome.tif`; the field may end at a `.` too), a
  document by `frame<digits>.xml`. The numbers of an array must be a run without a gap or a duplicate, and the
  names must differ in that number alone (so two acquisition runs in one folder are two arrays). **Frame i is
  the file with the i-th number**: frame 0 is the lowest number bound, which need not be 0.
- **Label frame = raw frame, number against number.** A label's documents and its stacks must carry exactly
  the same numbers; frame i of the label is the document whose number is that of the stack that is frame i.
  A raw bound with the same stack urls therefore has the same frames in the same order. That document
  `frame000i` belongs to stack `_t000i` was measured on this dataset (below).
- **The stacks.** Every page of a file is one z plane, in file order: `z` is the number of pages. Pages are
  grey (one sample), all of one shape and dtype, decoded by tifffile (read here: PackBits strips, uncompressed
  strips in either byte order, deflated tiles); values as stored. A file that says its pages are something else is refused: an ImageJ hyperstack with channels or
  frames, an ImageJ stack behind one IFD, an OME-TIFF with several images or with channels or time points in its
  pages (an OME-TIFF whose pages are its `SizeZ` is one time point of a multi-file series and is read).
- **Open reads one stack.** `open_array` lists the urls and stages the **first** stack whole (`io.fetch`) for
  the grid: planes, rows, columns, dtype. A multi-page TIFF has one IFD per page and they lie between the
  pages' data, so its page count is not known from less than the file (46 MB here). No other stack and no
  document is touched at open: a series of 147 files opens at the cost of one.
- **A read names one frame** (`t` an index, as the harness asks) and costs that frame's file: `access` is
  `frame` for both arrays. The raw stages the frame's stack whole on its first read, checks that it has the
  grid of the first stack (another page count, shape or dtype raises, naming both files), keeps it open until
  another frame is read, and decodes only the strips that hold the rows of the box asked for (a tiled page is
  decoded whole). The label reads the frame's document (about 450 bytes a nucleus) on its first read, checks
  every element, and keeps the centroids; painting costs no bytes. A range of `t` is read a frame after another.
- **Where a nucleus is marked**, exactly as `tgmm-xml-points-tiff-stack-krokicki-126` marks it. `m`, the
  centroid, is in voxels of the stack:

  | `m` | on the stack |
  |---|---|
  | first number | row `y`, from the first stored row of a page |
  | second number | column `x` |
  | third number | plane `z`, the 0-based page |

  each rounded to the nearest (`floor(m + 0.5)`). TGMM calls the three `x y z`, but its x runs down the rows of
  a TIFF page; that was measured on pixels for `-126` (its README) and holds here (below). `dims` must be `3`
  and `scale` `1 1 1`. There is no param for the order: it is the format's.
- **Values: a number per document, not per track.** The voxel of a nucleus holds the element's 1-based
  position in **its own frame's document**: the first `<GaussianMixtureModel>` of a document is 1. **The same
  number in two frames is not the same nucleus**, and one nucleus has another number in the next frame: the
  label says where the tracked nuclei are in each frame, not which is which over time. The track is in the
  documents (`id`, `lineage`, `parent` = the id in the previous frame, -1 for a new track), which are not
  painted: ids have gaps (frame 0 of Dataset_2 holds 134 nuclei with ids up to 810) and nothing keeps one off
  0, the background. Element k of the document of a frame is label number k of that frame. Two nuclei that
  round to one voxel mark it once, with the lower number.
- **A document without elements is a frame of zeros.** It is a statement of the deposit, a frame in which no
  nucleus is tracked (Dataset_1's tracks end at frame 50; its documents 51 to 146 are 621 bytes of blank
  lines). A time point with **no** document is something else: it cannot be bound in a label, see *What is
  refused*.
- **dtype.** The raw has the stacks' (uint16 here). The label is `uint32` in every frame: the documents are
  not read at open, so the type cannot follow their counts.
- **Voxel size.** OME `PhysicalSize{X,Y,Z}` or an ImageJ header's unit and spacing, of the first stack, for
  the raw and for the label on its grid; otherwise `None` (this dataset: `None`; plain resolution tags, 72 dpi
  here, describe print size).

## Params and how they are chosen

Both optional; neither needs `harness describe`.

- **`count`**: the number of frames the array must have. Take it from a complete listing (`harness list
  '<dir>/::<glob>'`, or the record's file counts) and give a label its raw's. Open fails on another number and
  says how many time points the urls stand for and how they are numbered. Without it the frames are whatever
  the urls match.
- **`radius`** (label only, default 0): with `radius: r` every voxel within r voxels of a nucleus's voxel takes
  its number too, a ball 2r + 1 voxels across cut at the stack's faces; a voxel in reach of several nuclei
  takes the nearest, the lower number of two equally near. A ball is a mark the binding chooses, not the
  nucleus's extent (the fitted Gaussian `W` is not drawn). Nothing in the files chooses it; leave it out unless
  a consumer needs more than the centroid's voxel. On a raw it is refused.

## What is refused

At open, from the names alone:

| the urls | the error says |
|---|---|
| a name that is neither `.tif`/`.tiff` nor `.xml` | the file |
| a stack without exactly one `_t<digits>_` field, a document not named `frame<digits>.xml` | the file and how many such fields its name has |
| names that differ in more than the number (several series) | each series as its name with `#` for the number, its file count and its numbers: bind one |
| a number named by two files | the numbers and both files |
| a gap in the numbers | the numbers found and the missing ones |
| a label whose documents and stacks differ in their numbers | both runs, the stacks without a document, the documents without a stack, and the numbers that have both: bind those in the raw and in the label |
| documents without a stack | that the label needs the raw's stack urls |
| `count` other than the number of time points | the number and the numbering found |
| `radius` on a raw | that the urls hold no document |

At open for the first stack, at a read for any other file:

| the file | the error says |
|---|---|
| a stack that is not grey pages of one shape and dtype, or whose header says its pages are channels or frames | its pages, shapes and what the header states |
| a stack whose grid is not the first stack's | both files with their planes, rows, columns and dtype |
| a document that is not `<document>` of `<GaussianMixtureModel>` elements, an `m` that is not three numbers, a `scale` other than `1 1 1`, a DOCTYPE or entity | the file, the element and what was found |
| a centroid that rounds to a voxel outside the grid | the frame, how many of its nuclei, the first one's element, id and `m`, and which number of `m` is which |

## How it was checked

On the real files, through `ftp.ebi.ac.uk`, loaded through the harness's loader:

- **Raw against tifffile.** Dataset_2 frames 0 and 30, Dataset_1 frames 50 and 51 and Dataset_3 (run 150826,
  big-endian uncompressed OME-TIFF) frames 0 and 5, read out of order: each whole frame equals
  `tifffile.imread` of its file, and five regions of each (a 256 x 256 box, a stepped and reversed box, single
  rows and voxels, negative indices, an empty slice) equal the same voxels of it.
- **Label against `tgmm-xml-points-tiff-stack-krokicki-126`.** Frames 0 and 30 of Dataset_2 and 0 and 50 of
  Dataset_1 equal, voxel for voxel, what that snippet paints from the same document and stack, with radius 0
  and with radius 3, whole and by region.
- **The frames the issue names.** Dataset_2 t0030 with `frame0030.xml` (36 nuclei, the last labelled frame)
  after frame 0; Dataset_1 `frame0051.xml`, the empty document, after `frame0050.xml` (26 nuclei): a frame of
  `[451, 384, 472]` zeros.
- **Every document of both samples** read through the label: Dataset_2 frames 0-30 hold 134, 159, ... 36
  nuclei, 3094 in all; Dataset_1 frames 0-50 hold 148 down to 26, 4304 in all, and frames 51-146 none. Every
  centroid lies inside its grid. The totals are those `-126`'s README reports.
- **Frame and time point.** The 3x3x3 mean of the raw at a frame's marked voxels, in standard deviations above
  the stack's mean: Dataset_2 t0000 at the nuclei of frame 0 +4.07, at those of frame 30 +1.38; t0030 at frame
  30 +4.08, at frame 0 +1.46; Dataset_1 t0050 at frame 50 +7.92. So frame i lies on stack `_t000i`, late in
  the series as at its start.
- **Synthetic files over a local range server**: names whose sort is not their order (`t8, t9, t10, t11`),
  PackBits strips, big-endian single-row strips, deflated tiles, stored and deflated zip members, a later stack
  of another grid, a centroid outside the grid, and each refusal of the tables above.
- `harness smoke` on the example binding, from an empty cache: ok, 228,922,686 bytes (the first stack of each
  of the five series), raw shapes `[31, 264, 426, 427]`, `[147, 451, 384, 472]`, `[24, 201, 333, 333]`,
  `[12, 201, 333, 333]`, `[79, 201, 333, 333]`, label shapes those of the first two.

## Known limits

- **A frame costs its file.** Any box of a frame stages that frame's stack whole, 46 MB here; a crop job pays
  for each frame it draws from, and the files of a series are fetched one at a time, as they are read.
- **Only the first stack is seen at open.** A later file of another grid, a damaged file or a centroid outside
  the grid raises at the read of its frame, not at open.
- **The label is the tracked nuclei, not all nuclei**, a point each (or a ball of the binding's choosing): 0
  means "no tracked centroid here", not "no nucleus".
- **Numbers are per document** (above): no instance id follows a nucleus through time.
- **The grid must be the one that was tracked.** A centroid outside it is refused, but tracks made on another
  grid that happens to hold them are not detected: Dataset_3's documents were tracked on its registered KLB
  stacks (527 x 700 x 418), which this snippet does not read, and its TIFFs are unregistered stacks of another
  shape. Check the pairing against the record.
- **Names carry the order.** A series whose files are numbered otherwise (`T001`, a date) is refused, not
  guessed; so is one whose time points have a gap.
- One grey channel, a page per plane, `scale="1 1 1"`. The exchanged x and y of `m` were measured on this
  dataset's two samples; for another dataset, check a frame on its pixels before trusting the labels.
