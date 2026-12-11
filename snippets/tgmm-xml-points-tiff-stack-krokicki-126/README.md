# tgmm-xml-points-tiff-stack-krokicki-126

A label only. It reads one TGMM tracking document, the XML that TGMM (Tracking with Gaussian Mixture Models)
writes per timepoint as `GMEMfinalResult_frame####.xml`, and marks each of its nuclei as a point on the grid of
the multi-page TIFF stack of the same timepoint. The array is `zyx` with the stack's shape; the voxel of a
nucleus's centroid holds that nucleus's number, every other voxel is 0.

Written for `idr0051-zebrafish-tailbud-lightsheet-tracking` (IDR idr0051, Fulton et al.): light-sheet stacks of
zebrafish tailbuds with H2B-GFP nuclei, one TIFF per timepoint, and the tracks of the nuclei of the
neuromesodermal progenitor zone, one document per timepoint.

- **URLs.** Exactly two, in either order: the document and the stack. What a url is is read from its first four
  bytes, not from its name: the one that starts as a TIFF is the stack, the other is the document. **Bind the
  stack with the url the raw is bound with**, so the label has the raw's grid. One label is one timepoint. Any
  other number of files, two TIFFs or no TIFF raises, showing how each url starts. A zip member
  (`<zip url>::<member>`) is read like a plain url; a glob url is expanded, and must then stand for one file.
- **The document.** XML: a root `<document>` holding one `<GaussianMixtureModel .../>` element per nucleus and
  nothing else. Of each element the snippet reads `m` (the centroid, three numbers separated by blanks), `dims`
  (must be `3`) and `scale` (must be `1 1 1`). `id`, `lineage`, `parent` (the id of the nucleus in the previous
  frame, -1 for a new track), `W`, `nu`, `svIdx` and the other attributes of the fit are not used. Another root,
  another element, an `m` that is not three plain numbers (a NaN, for one), or a document that declares a
  DOCTYPE or an entity raises, with the url and the element.
- **Where a nucleus is marked.** `m` is in voxels of the stack:

  | `m` | on the stack |
  |---|---|
  | first number | row `y`, from the first stored row of a page |
  | second number | column `x` |
  | third number | plane `z`, the 0-based page |

  each rounded to the nearest whole number (`floor(m + 0.5)`: a voxel's centre is at its index). TGMM calls the
  three numbers `x y z`, and the record repeats that, but TGMM's x runs down the rows of a TIFF page and its y
  along the columns. Read as column, row, plane the points fall beside the nuclei. This was measured, not
  assumed; see *How the placement was checked*. There is no param for the order: it is the format's.
- **Values.** The voxel of a nucleus holds the element's 1-based position in the document: the first
  `<GaussianMixtureModel>` is 1. The `id` attribute is **not** the value: ids are unique within a frame but have
  gaps (frame 0 of Dataset_2 holds 134 nuclei with ids 1, 2, 8, 9, ... 810), and nothing in the format keeps an id
  off 0, which is the background of a label. To get from a label id to the track, take element k of the
  document: its `id`, `lineage` and `parent` are there. Two nuclei that round to the same voxel mark it once,
  with the lower number (none do in this dataset).
- **`radius`** (optional, default 0). With `radius: r` every voxel within r voxels of a nucleus's voxel is marked
  with its number too: a ball 2r + 1 voxels across, cut at the stack's faces. A voxel in reach of several nuclei
  takes the nearest, and the lower number of two equally near; each voxel is decided on its own, so a region
  reads as the same voxels of the whole array. A ball is a mark the binding chooses, not the nucleus's extent
  (the fitted Gaussian, `W` and `nu`, is not drawn), and it is measured in voxels. The binding's `reasons` must
  say why.
- **Same timepoint.** A document is numbered by the timepoint of the stack it tracked: frame i belongs to the
  stack `_t000i` (measured on this dataset, below). When the document's name ends in `frame<n>.xml` and the stack's name holds exactly one `_t<n>_` (or `_t<n>.`) field, the two numbers
  must be equal, or `open_array` raises and names the stack to bind. Names of another form are not judged.
- **Shape, dtype, voxel size.** `zyx`: tifffile's first series of the stack without its axes of length 1, which
  must be a z axis (tifffile's `Z`, or `I`/`Q` for pages that say nothing more), `Y` and `X`. This is how
  `tiff-zip-member-krokicki-17` shapes the same file. A single page, a channel axis or an RGB stack raises with
  what tifffile reports. `uint16` up to 65535 nuclei, `uint32` above. `voxel_size_nm` is `None`: the document
  states none (`scale` is a ratio between axes, not a size).
- **Access and cost.** `plane`, and a read costs no bytes: `open_array` reads the document whole (about 450
  bytes a nucleus), the first four bytes of both urls, and the stack's header through `io.open`. The header of a
  multi-page TIFF is one directory per page, spread through the file, so in `io`'s 1 MiB blocks that is most or
  all of the stack (46 MB here); the raw's snippet reads the same blocks, and a job that opens both pays once
  (smoke on the example binding fetched 138,435,480 bytes: the three stacks and the two documents, once each).
  No pixel is decoded. `read` paints the region it is asked for from the centroids held in memory and keeps
  nothing. A file that cannot be read by range (`NeedsFetch`) is staged whole with `io.fetch`.

## How the params are chosen

- `radius`: leave it out unless a consumer needs more than the centroid's voxel. Nothing in the files chooses
  it.

Nothing else is chosen, and nothing needs `harness describe`: what does not fit is refused with an error that
says what the files hold.

## What is refused

| the files | the error says |
|---|---|
| a document without a `<GaussianMixtureModel>` | no nucleus is tracked in this frame; bind a frame that has nuclei |
| a centroid that rounds to a voxel outside the stack | how many of the nuclei, the first one's element, id and `m`, the stack's planes, rows and columns, and which number of `m` is which |
| `scale` other than `1 1 1` | the scale found. Every document seen has `1 1 1`; whether `m` counts voxels or scaled units with another scale is not known, so it is not guessed |
| `frame<n>.xml` with a stack named `_t<k>_`, k ≠ n | both numbers and the stack to bind |
| urls that are not one TIFF and one other file | the count of each and the first bytes of every url |
| a file that is not XML, another root or other elements | how the file starts, or the elements it holds with their counts |
| a stack that is not zyx | tifffile's axes, shape and page count |

## How the placement was checked

On the pixels of the dataset's stacks, read whole: Dataset_2 (264 planes of 426 rows by 427 columns) and
Dataset_1 (451 planes of 384 by 472), timepoint 0 with frame 0 of each. The nuclei are H2B-GFP, so a centroid
that is placed right lies on a bright voxel. The measure is the 3x3x3 mean of the raw at the marked voxels, in
standard deviations above the stack's mean.

| | Dataset_2, 134 nuclei | Dataset_1, 148 nuclei |
|---|---|---|
| row, column, plane = `m` (as this snippet reads it) | **+4.10** | **+7.04** |
| column, row, plane = `m` (TGMM's names taken as the TIFF's) | +0.79 | +0.65 |
| the other four orders of the three numbers | +0.67 to +2.35 | -0.55 to +1.32 |
| as read, columns mirrored / rows mirrored / planes mirrored | +1.23 / +0.83 / +2.87 | +1.59 / +1.75 / -0.55 |
| as read, one plane before / after | +4.04 / +4.02 | +6.81 / +6.76 |
| as read, one row before / after | +3.98 / +3.96 | +6.75 / +6.82 |
| as read, one column before / after | +4.01 / +3.90 | +6.91 / +6.74 |
| random voxels of the box the nuclei span | +2.12 | +3.10 |

Both stacks are wide enough for the centroids either way round (Dataset_2's reach row 214 and column 272), so
the stack's bounds do not show the exchanged x and y; the pixels do. One voxel off on any axis is lower than
unshifted, by the same amount in both directions, so the numbers count from 0. The intensity-weighted centroid
of the raw in a 7x7x7 window around each marked voxel is within 0.04 voxels of `m` on every axis (Dataset_2
+0.01, -0.04, +0.02 in z, y, x; Dataset_1 0.00, 0.00, -0.02; standard errors 0.02), so a whole `m` is a voxel's
centre and rounding to the nearest is right. The nearest local maximum of the smoothed raw is a median 1.5
voxels (Dataset_2) and 0.7 voxels (Dataset_1) from `m`; with rows and columns exchanged it is 69 and 78 voxels.

**Frame and timepoint.** The raw of timepoint 0 at the nuclei of frame 0 is +4.10 (Dataset_2) and +7.04
(Dataset_1); at the nuclei of frames 1, 2 and 5 it is +3.05, +2.54, +2.45 and +6.73, +5.10, +3.74. Late in the
series the same holds, so the numbering does not drift: Dataset_2 timepoint 30 with frame 30 +4.13, with frame
29 +2.82; Dataset_1 timepoint 50 with frame 50 +7.99, with frame 49 +7.35 and frame 48 +5.63.

**Through the snippet.** For the four pairs above (frames 0, 0, 30 and 50) the nonzero voxels of the whole
array are exactly the document's elements at `(round(m3), round(m1), round(m2))` with the values 1..n, regions
(a box, a reversed and stepped plane, single voxels, an empty slice) equal the same voxels of the whole array
with and without a radius, and a ball of radius 3 in open space has 123 voxels. `harness smoke` on the example
binding passes with label shapes `[264, 426, 427]` and `[451, 384, 472]`, the raws' own.

**Every document of the two samples** was read with this snippet on its sample's grid (the stack's header of
timepoint 0; the registered stacks of a sample share one shape by the record):

| sample | documents | open | nuclei | refused |
|---|---|---|---|---|
| Dataset_2 | 31 (frames 0-30; timepoint 31 has none) | 31 | 3094, 33 to 191 a frame | 0 |
| Dataset_1 | 147 (frames 0-146) | 51 (frames 0-50) | 4304, 26 to 175 a frame | 96: frames 51-146 hold no nucleus |

Every one has `dims="3"` and `scale="1 1 1"`, ids unique within the frame and never 0 (up to 1155), and every
centroid inside its stack.

## Known limits

- **The label is the tracked nuclei, not all nuclei.** The documents hold the nuclei that were tracked in the
  tailbud's progenitor zone: 134 and 148 in frame 0, in stacks full of nuclei. 0 means "no tracked centroid
  here", not "no nucleus". The number tracked falls over a series (Dataset_1: 148 in frame 0, 26 in frame 50,
  none after).
- **A point, not a shape.** One voxel a nucleus, or a ball of the binding's choosing. The Gaussian that TGMM
  fitted to each nucleus (`W`, `nu`) is not drawn.
- **Ids are per document.** Number k is element k of this document. The same nucleus has another number in the
  next frame's label; the track is in the documents (`parent`, `lineage`), not in the labels.
- **One document, one stack.** A series is one label per timepoint, each bound with its own two urls.
- **The stack's grid must be the one that was tracked.** A centroid outside the stack is refused, but tracks
  made on another grid that happens to hold them are not detected: Dataset_3's documents were tracked on its
  registered KLB stacks (527 x 700 x 418), which this snippet does not read, and its TIFFs are unregistered
  stacks of another shape (333 x 333 x 201). Check the pairing against the record.
- **Only `scale="1 1 1"`** and TIFF stacks of one grey channel. The exchanged x and y were measured on this
  dataset's two samples and are taken for TGMM's convention; for another dataset, check a frame on its pixels
  as above before trusting the labels.
