# tgmm-xml-frame-series-points-ome-tiff-grid-i1680

A label only. It reads a **series of TGMM tracking documents**, the XML that TGMM (Tracking with Gaussian
Mixture Models) writes per time point as `GMEMfinalResult_frame####.xml`, as **one array with a `t` axis**, and
marks the nuclei of each document as points on the grid of the OME-TIFF time-lapse file they were tracked on.
The array is `tzyx` with the OME-TIFF's SizeT, SizeZ, SizeY and SizeX; the voxel of a nucleus's centroid holds
that nucleus's number in its frame's document, every other voxel is 0.

Written for `idr0068-zebrafish-germlayer-lightsheet-tracking` (IDR idr0068, Shah et al.): 420 time points of a
zebrafish embryo, three channels, 658 x 658 x 658 voxels, in one OME-TIFF, and the TGMM nuclei of three germ
layers (`endoderm/`, `mesendoderm/`, `epiblast/`), 420 documents each. One layer is one label.

It supersedes `tgmm-xml-points-tiff-stack-krokicki-126`, which reads the same documents one time point at a
time; a record with time is presented as a series (SPEC §2). What it does not take over is under *Known limits*.

## The urls

The documents and the OME-TIFF, in any order.

- **A document** is a url whose file name ends in `frame<number>.xml`: plain urls, zip members
  (`<zip url>::<member>`), or a glob that stands for them, `<dir url>/::GMEMfinalResult_frame*.xml` over an HTTP
  directory index or `<zip url>::GMEMfinalResult_frame*.xml` over a zip's members. This reader takes globs.
- **The OME-TIFF** is the one url that is not a document. **Bind it with the url the raw is bound with**
  (`ome-tiff-time-series-i1290`), so the label has the raw's frames and grid. Of it the first page's tags and
  the OME-XML are read, never a pixel and no other page.

No documents, no other file, or more than one other file raises with the counts and the other files' urls.

## The order of the frames

It is **the number in each document's name, compared as a number**: the document numbered n
(`...frame0100.xml` is 100, and so is `...frame100.xml`) is frame n of the array, the planes of the OME-TIFF
with T index n. Nothing is sorted as text and no position in a listing is used. For idr0068 this is the
record's pairing rule (`frameNNNN.xml` with `tpNNNN`, both 0000-0419, and the OME-TIFF holds `tpNNNN` at T
index NNNN), and it was measured on the pixels (below).

Every T index must have exactly one document. A number that is the name of two documents (two copies or two
samples bound together), a T index without a document, or a document numbered past the last T index raises at
open, listing the documents' numbers and the T indices as runs (`0-30, 32`). A frame without a document is
not taken for a frame without nuclei: such a frame has a document without elements.

## A document

XML: a root `<document>` holding one `<GaussianMixtureModel .../>` element per Gaussian and nothing else. Of
each element the snippet reads `m` (the centroid, three numbers separated by blanks), `dims` (must be `3`),
`scale` (must be `1 1 1`) and `nu`, `beta`, `alpha`. `id`, `lineage`, `parent` (the id of the nucleus in the
previous frame), `W`, `svIdx` and the rest are not used.

- **A document without elements is a frame of zeros**, not an error: a frame in which no nucleus is tracked.
- **An element with `nu="0" beta="0" alpha="0"` is left out.** It is a Gaussian that TGMM fitted to nothing:
  in idr0068 it is written with `m="-1 1 1"` and `mPrior="-1 0 0"`, outside the grid, and no element of the
  next frame names it as `parent` (all 19 of them, in 18 endoderm frames; the other two layers hold none). The other elements
  keep their numbers.
- A document is read **when a region of its frame is read**, whole, and checked then; the centroids of the
  last 4 frames read are kept in memory. Another root, another element, an `m` that is not three plain numbers,
  a DOCTYPE or an entity, a scale other than `1 1 1`, or a centroid (of an element with a weight) that rounds
  to a voxel outside the grid raises from that read, with the url, the frame and the element.

## Where a nucleus is marked

`m` is in voxels of the grid, each number rounded to the nearest whole number (`floor(m + 0.5)`: a voxel's
centre is at its index), counted from 0. **`m_order`** says which number is which:

| `m_order` | first number | second | third | measured on |
|---|---|---|---|---|
| `xyz` (default) | column `x` | row `y` | plane `z` | idr0068, this snippet |
| `yxz` | row `y` | column `x` | plane `z` | idr0051, by `tgmm-xml-points-tiff-stack-krokicki-126` |

and the other four orders of the three letters are accepted too. TGMM calls the numbers `x y z`. On idr0068
they are that: column, row, plane of the OME-TIFF. On idr0051's stacks TGMM's x runs down the rows. The
documents do not say which a deposit is, and where the grid is a cube (idr0068) the bounds cannot show it, so
it is measured on the pixels: see *How the placement was checked*.

**Values.** The voxel of a nucleus holds the element's 1-based position in its frame's document: the first
`<GaussianMixtureModel>` is 1. In idr0068 that is `id + 1` in every document (ids run 0, 1, 2, ... in document
order); in idr0051 the ids have gaps. To follow a nucleus through time take element k of frame t's document:
its `parent` is the `id` of its element in frame t - 1, and `lineage` its track. Two nuclei that round to the
same voxel mark it once, with the lower number (one pair in the 1260 documents of idr0068).

**`radius`** (optional, default 0). With `radius: r` every voxel within r voxels of a nucleus's voxel, in the
same frame, is marked with its number too: a ball 2r + 1 voxels across, cut at the grid's faces. A voxel in
reach of several nuclei takes the nearest, and the lower number of two equally near; each voxel is decided on
its own, so a region reads as the same voxels of the whole array. A ball is a mark the binding chooses, not
the nucleus's extent (the fitted Gaussian, `W` and `nu`, is not drawn).

## Shape, dtype, voxel size, access

- **Axes** `tzyx` with the shape `(SizeT, SizeZ, SizeY, SizeX)` of the OME Image; `tyx` where SizeZ is 1, as
  `ome-tiff-time-series-i1290` shapes the raw. Never `c`: a label pairs with every channel of its raw.
- **dtype** `uint32` always: how many nuclei a frame holds is not known until its document is read.
- **Voxel size** is the grid's: `PhysicalSizeX/Y/Z` of the `Pixels` element in nm (µm when the unit is absent),
  an axis without a positive length in a unit of length having no entry, exactly as the raw's reader reports
  it. For idr0068 that is `{z: 1300.0}`: the file gives x and y in the unit `pixel`.
- **Access** is `frame`: a read costs the document of the frame it names, whole, once, and nothing of any other
  frame. **Open** costs the directory listing or the zip's directory (0.1 MB for a layer of idr0068) and the
  OME-TIFF's header (2 MiB here, the blocks the raw's reader has already read in the same job); no document
  is read at open. A document of idr0068 is 1 kB to 3 MB (about 440 bytes an element; the three layers are 1.65 GB in all). A file that cannot be
  read by range (`NeedsFetch`: a deflated zip member) is staged whole with `io.fetch`.

## How the params are chosen

- `m_order`: leave it out (`xyz`) and check a frame on the pixels as below; set `yxz` where that is what the
  pixels show. A wrong order on a grid that is not a cube usually raises from the first read with the centroid
  that fell outside; on a cube it does not, and only the pixels tell. Any value but the six raises listing them.
- `radius`: leave it out unless a consumer needs more than the centroid's voxel. Nothing in the files chooses it.
- `image`: only for an OME-TIFF with several Images; the error without it lists every Image with its name,
  sizes and type. Take the one the raw is bound with.

Nothing needs `harness describe`: what does not fit is refused with an error that says what the files hold.

## What is refused

| the files | when | the error says |
|---|---|---|
| urls that are not documents and one other file | open | the count of each and the other files |
| the other file is not a TIFF, or not an OME-TIFF | open | how it starts, or how its ImageDescription starts |
| several OME Images and no `image`; an `image` the file has not | open | every Image: name, sizes, type |
| a frame number on two documents | open | the numbers and the urls of the first |
| a T index without a document, a document past the last T index | open | the documents' numbers and the T indices, as runs |
| a document that is not XML, another root or other elements | its frame's read | how it starts, or its elements with their counts |
| `scale` other than `1 1 1`, `dims` other than 3, an `m` that is not three numbers | its frame's read | the element, its id and the value |
| a centroid that rounds outside the grid | its frame's read | how many of the frame's nuclei, the first one's element, id and `m`, the grid, and what `m_order` makes of each number |

## How the placement was checked

On the pixels of idr0068, time points 100 and 300: the three channel stacks of each
(`20191030-converted/tif/tp0100_c00[0-2]_a0000.tif`, the same planes as the OME-TIFF: its planes t=0, c=0,
z=100 and z=329 read through `ome-tiff-time-series-i1290` equal pages 100 and 329 of `tp0000_c000_a0000.tif`)
and the documents of the three layers. A centroid that is placed right lies on a bright nucleus. The measure
is the 3x3x3 mean of the raw at the marked voxels, in standard deviations above the stack's mean. Channel 2
(the third), time point 100, frame 100:

| | endoderm, 294 nuclei | mesendoderm, 4933 | epiblast, 3809 |
|---|---|---|---|
| column, row, plane = `m` (`xyz`, as this snippet reads it) | **+3.70** | **+5.72** | **+6.59** |
| row, column, plane = `m` (`yxz`, as measured on idr0051) | +1.67 | +1.38 | +1.15 |
| the other four orders | +1.43 to +2.08 | +1.24 to +2.13 | +0.91 to +2.64 |
| as read, columns / rows / planes mirrored | +0.70 / +2.24 / +2.18 | +0.94 / +2.32 / +2.09 | +0.68 / +2.56 / +2.36 |
| as read, one plane before / after | +3.61 / +3.56 | +5.35 / +5.37 | +6.16 / +6.15 |
| as read, one row before / after | +3.55 / +3.62 | +5.38 / +5.37 | +6.17 / +6.16 |
| as read, one column before / after | +3.62 / +3.73 | +5.65 / +5.61 | +6.47 / +6.49 |
| random voxels of the box the nuclei span | +0.59 | +0.66 | +0.54 |
| the nuclei of frames 99 / 101 / 105 on time point 100 | +2.92 / +3.12 / +2.38 | +3.76 / +3.57 / +2.71 | +4.78 / +4.57 / +2.94 |

The grid is a cube, so every order fits it; the pixels decide, and they decide against the order measured on
idr0051. One voxel off is lower than unshifted on every axis for the two large layers (for the 294 endoderm
nuclei the differences are within their noise), and the intensity-weighted centroid of the raw in a 7x7x7
window around each marked voxel is within 0.03 voxels of `m` on every axis, so the numbers count from 0 and a
whole `m` is a voxel's centre. Time point 300 with frame 300 gives the same: `xyz` +3.21, +4.74, +4.26
against `yxz` +1.33, +1.49, +1.12, and frames 299 / 301 / 305 on it +3.88 / +3.81 / +2.59 for the epiblast.

**Frame and time point.** The nuclei of the frame's own number score highest, a frame before or after lower,
five frames after lower still: frame n is time point n, at 100 and at 300.

**Channels.** Which channel a layer was tracked on is not stated in the files. As read, at time point 100 the
three layers score on channels 0 / 1 / 2: endoderm +1.99 / +3.32 / +3.70, mesendoderm +1.43 / +4.26 / +5.72,
epiblast +1.31 / +0.49 / +6.59 (random voxels +0.4 to +0.8). Every layer's centroids lie on nuclei of
channel 2; the epiblast's are not on the signal of channel 1. A label pairs with the whole raw.

**Through the snippet**, on the real urls: planes 200-399 of frame 100 hold exactly the document's elements at
`(round(m3), round(m2), round(m1))` with their numbers (1358 epiblast, 2193 mesendoderm, 155 endoderm voxels;
423 for endoderm frame 300), the raw of channel 2 at those voxels is +6.85, +6.13 and +3.88 sd (with rows and
columns exchanged +0.74, +1.42, +1.83), and a box of a plane equals the same voxels of the planes read
together. `harness smoke` on the example binding passes with the raw `[420, 3, 658, 658, 658]` and three
labels `[420, 658, 658, 658]`.

**Through the harness**, at frames not looked at above: `harness crop --n 4` on the example binding wrote four
crops, at frames 259 (two), 150 and 42, the raw read from the OME-TIFF by its T index. Three of them hold
points (28 in all, of the three layers; two crops were moved onto an annotation by the crop job's search of
the label's plane). In `raw.png` the 3x3 mean at the marked pixels is 2.0 to 4.7 times the crop's mean for
every layer in every crop; at the same pixels with rows and columns exchanged it is 0.8 to 1.8 times. The
fourth crop (frame 42, drawn at random) holds no point. `harness verify` finds the crops whole apart from the
licence, which the issue's copy of the record does not carry.

**Every document of the three layers** was read through this snippet on the OME-TIFF's grid:

| layer | documents | read | nuclei | a frame holds | left out (no weight) | refused |
|---|---|---|---|---|---|---|
| endoderm | 420 (frames 0-419) | 420 | 222,052 | 21 to 939 | 19, in 18 frames | 0 |
| mesendoderm | 420 | 420 | 1,997,540 | 2 to 6860 | 0 | 0 |
| epiblast | 420 | 420 | 1,840,125 | 3412 to 6306 | 0 | 0 |

Every element has `dims="3"` and `scale="1 1 1 "`, every `id` is the element's position less one, no document
is without elements, and every centroid of an element with a weight is inside the grid. Before the elements
without weight were left out, the 18 endoderm frames that hold one were refused for `m -1 1 1`.

On synthetic files through a stand-in `io` (not part of this directory): frames named `frame2` and `frame10`
ordered by number, the urls given one by one in any order, a stored and a deflated zip member, nothing but the
OME-TIFF opened at open and each document opened once, a document without elements, an element without
weight, each `m_order`, rounding at the grid's faces, regions (boxes, steps, reversed, single voxels, an empty
slice) equal to the same voxels of the whole frame with and without a radius, a ball of radius 3 holding 123
voxels, SizeZ 1 as `tyx`, two Images, and each refusal above.

## Known limits

- **The grid is one OME-TIFF with SizeT.** `tgmm-xml-points-tiff-stack-krokicki-126` took the grid from one
  multi-page TIFF stack of one time point (idr0051, a TIFF per time point). This reader does not: a series
  kept as a file per time point needs its number of frames and its order from those files, which is another
  reader's work. The format and the `yxz` placement measured there are kept (`m_order`).
- **Frame n is T index n.** Documents numbered from another start than the OME-TIFF's T index 0 raise; nothing
  in the files would say which document is the first frame.
- **A point, not a shape**, and the label is the tracked nuclei of one layer, not all nuclei: 0 means "no
  tracked centroid here". A crop of a plane often holds no point (the nuclei of idr0068 lie on the embryo's
  surface; the 256 x 256 middle of plane 329 of frame 100 holds none).
- **Numbers are per frame.** Number k is element k of that frame's document; the same nucleus has another
  number in the next frame. The track is in the documents (`parent`, `lineage`), not in the label.
- **Only `scale="1 1 1"`.** Whether `m` counts voxels or scaled units under another scale is not known.
- **A document is parsed whole** when its frame is read (up to 3 MB here; 256 MB is refused).
- **The raw's cost is the raw reader's.** That crop job took 9 min 40 s and fetched 216 MB, of which this
  label's documents (three frames of three layers) are about 15 MB; the rest is `ome-tiff-time-series-i1290`
  reaching late frames of the 168 GB OME-TIFF. This label reads no page of it but the first.
