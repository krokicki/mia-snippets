# tiff-zip-member-time-series-i1333

Reads **one TIFF time-lapse file as one array with a `t` axis**: the whole series, one frame per read.
Exactly one URL per array, a zip member (`<zip url>::<member>`) or a plain URL, no glob.

Why it exists: a time series is one array with a `t` axis (SPEC §2). `tiff-zip-member-timepoint` and
`tiff-zip-member-timepoint-dtype-i1147` present a time-lapse TIFF at one time point, `tiff-zip-member-dtype-i351`
refuses a T axis, `tiff-timelapse-nested-zip-glob-i887` lays the frames end to end as z,
`tiff-shaped-movie-i1219` takes plain URLs and pages stored raw only, and `ome-tiff-time-series-i1290` reads
OME-TIFF only and has no axes override. This one reads the TIFFs that state their own layout, in a zip or
not, compressed or not:

- an **ImageJ hyperstack** (`ImageJ=… images=1500 slices=60 frames=25 hyperstack=true`), also one over 4 GB
  that ImageJ writes behind a single IFD;
- a **tifffile shaped file** (`{"shape": [25, 60, 1080, 1080]}`), which names no axes: the binding names them;
- an **OME-TIFF** (one file), also one whose header names the axes wrongly: the binding names them.

## What the array is

- **Axes** are `t`, `c`, `z`, `y`, `x`, in that order whatever order the file has them in (ImageJ's is t, z, c).
  `t` is always there; `c` and `z` are there where the file has such an axis longer than 1. A 3D+t stack is
  `tzyx`, with channels `tczyx`, a movie `tyx`, an RGB movie `tcyx`. A file with no time axis longer than 1
  is a series of one frame: `t` of length 1.
- **Which axis is which** is what the file states (tifffile's letters T, Z, C or S, Y, X for its first, or the
  chosen, series), unless `params.axes` says otherwise. An axis of length 1 other than y and x is dropped.
- **dtype** is the file's, unchanged (in the machine's byte order).
- **Voxel size**, in nm: from an ImageJ header's `unit` with `spacing` (z) and the X/YResolution tags (pixels
  per unit), or from OME `PhysicalSizeX/Y/Z`. A shaped file states none (`None`). An axis that `params.axes`
  gives another meaning than the file does (the file's Z bound as `t`) has no entry. Time has none: an ImageJ
  `finterval` is not reported.
- **Access** is `chunk` for a file read by range whose pages are stored raw or compressed in several strips
  (a read costs the rows or strips under its box), `plane` for one read by range whose pages are compressed
  as one strip or in tiles (a read decodes the page), `file` for a deflated zip member or a server without
  Range, which `io.fetch` takes whole.

## The order of the frames

It is the file's own index. No file name is read and nothing is sorted. The pages of a series count its axes
in the order the file states them, the last one fastest, and tifffile's `series` resolves that:

- **ImageJ hyperstack**: the header's `frames`, `slices`, `channels`; page `(t * slices + z) * channels + c`.
- **shaped file**: the C order of the stated shape; for `[25, 60, 1080, 1080]` page `i * 60 + j`. The
  description does not say which number is time, so `params.axes` does (`tzyx`: `i` is t, `j` is z).
- **OME-TIFF**: the `TiffData` elements and `DimensionOrder` of the OME-XML.

Frame `i` of the array is index `i` on the axis that is `t`. Frame `i` of a label file is frame `i` of its
raw file when both count the same frames, each by its own index; that they do comes from the record (here:
"T, Z, Y, X match the image"), and the harness refuses a label whose `t`, `z`, `y` or `x` extent differs from
its raw's. Which label file belongs to which raw file is the binding's (`pairs_with`): this reader joins no
files.

A file that holds fewer pages than it states is refused at open and not presented in part: tifffile gives such
a file as the pages it finds, so the reader compares the ImageJ header's `images`, or the product of the shaped
description's shape, with the series it got and raises when they differ.

## What a read costs

- **Open** reads the file's structure and no pixels: the first IFD with its description, and what tifffile
  needs to list the series. For an ImageJ hyperstack written by tifffile (one IFD, every page's pixels, the
  other IFDs behind them) that is the first and the last 1 MiB block of the file: 2.2 MB of the tested 3.5 GB
  member. A shaped or OME file has every IFD walked at open; where the IFDs lie between small compressed pages
  that is the file (the tested 8.9 MB label).
- **A read** takes the pages under its box, each found through its own IFD:
  - a page stored raw as one run (uncompressed, strips one after the other): only the bytes of the rows the box
    covers, full width, by range. A 256-row box of a 1080 x 1080 uint16 page is 0.55 MB, one or two 1 MiB
    blocks;
  - a page compressed in strips (deflate, LZW, zstd, PackBits, with or without predictor): only the strips that
    hold those rows, decoded with tifffile's segment decoder;
  - any other page (tiles, JPEG, planar samples): decoded whole by tifffile and cut.
  No page of another frame is read. Either byte order, classic and BigTIFF.
- An ImageJ stack over 4 GB has one IFD and `images` pages stored raw one after the other; page `k` is at the
  first page's offset plus `k` pages. The file's length is checked against that at open.

## Params

- **`axes`** (optional): names the axes where the file does not, or names them wrongly. One letter of `tczyx`,
  each once, for each axis of the series that is longer than 1 and for its y and x, in the file's order.
  How to choose it: bind without it. A file that names its axes opens (an ImageJ hyperstack, a well-formed
  OME-TIFF). A file that leaves an axis unnamed raises and lists what it has, which is what to name:

  `<url>: the file is a shaped TIFF series, tifffile axes 'QQYX' (25, 60, 1080, 1080), uint32: it does not
  name each of its axes once (tifffile writes Q or I for an axis without a name), so params.axes is needed: one
  letter of 'tczyx' for each of the 4 axes (Q=25, Q=60, Y=1080, X=1080), each once, in the file's order, …`

  Which axis is time comes from the record (its axes and shape, its README): 25 frames of 60 planes is `tzyx`.
  Set it against what the file states only where the record says the file is wrong: frames that ImageJ saved
  as slices (`tyx` for a stated ZYX), an OME mask whose header says ZCYX for what the README says is TZYX
  (`tzyx`). A value with the wrong number of letters, a letter twice or no y and x raises with the same list.
- **`series`** (optional): the 0-based index of the series to present, for a file that holds several (several
  OME Images, several arrays written into one TIFF). Bind without it; a file with several raises and lists
  them, which is the choice to make:

  `<url>: the file holds 2 series; set params.series, the 0-based index of the one to present (with a reason in
  the binding): 0: shaped '' axes 'TYX' (3, 16, 16) uint8; 1: shaped '' axes 'TZYX' (5, 2, 24, 24) uint16`

  A label takes the series with the t, z, y and x lengths of its raw.

There is no param for a time point or a channel: the array has every frame and every channel. No param needs
`harness describe`: each error above carries what there is to choose from.

## What it does not read

- a series in several files (a file per frame, a multi-file OME-TIFF): one URL, one file. A plane whose page
  is not in this file raises;
- a plain multi-page TIFF that states nothing about its pages opens only with `axes` (tifffile calls the page
  axis I), and then its pages are taken in file order;
- a label stored as floats is not converted (`tiff-zip-member-timepoint-dtype-i1147` did that for one time
  point); the harness refuses a label that is not of an integer type;
- pyramid levels (SubIFDs) are not offered as scales, and OME `Modulo` annotations are not unfolded.

It supersedes nothing: the time point readers named above also read TIFFs that are no series (one channel of
a stack, a float mask as integers), which this reader does not do.

## Tested on

`figshare-34728870-spheroid-surgery-brightfield-draq7-timelapse`, measurement 20260925_H_01, field f01. Both
members are stored in their zips and read by range:

- raw `…/brightfield_only_plain/20260925CellPickingHK_r01c01f01_brightfield_TZYX.tif` in `files/70448016`:
  ImageJ hyperstack written by tifffile, classic TIFF of 3,499,449,266 bytes, 1,500 pages stored raw; opens
  as `tzyx` (25, 60, 1080, 1080) uint16, `chunk`, voxel z 4000 nm, y and x 593.38 nm, for 2.2 MB;
- label `…/annotations/20260925CellPickingHK_r01c01f01_brightfield_TZYX.tif` in `files/70446426`: tifffile
  shaped TIFF of 8,883,566 bytes, 1,500 deflate pages of 18 strips; with `axes: tzyx` opens as `tzyx`
  (25, 60, 1080, 1080) uint32, `chunk`.

What was checked on them:

- **the raw's frame order, against another index.** The same zip holds `…_r01c01f01_TCZYX.ome.tif`, whose
  OME-XML places each page by T, C and Z. Read through `ome-tiff-time-series-i1290`, its channel 0
  (Brightfield) at (t, z) equals this reader's raw at (t, z), value for value, on a 256 x 256 box at (0, 0),
  (0, 59), (1, 0), (7, 31), (13, 48), (24, 0) and (24, 59); the planes next to (7, 31) in t and in z differ
  from it by 100 to 184 grey levels on average. This reader also opens that OME-TIFF, as `tczyx`
  (25, 2, 60, 1080, 1080), and returns the same values as i1290;
- **the label's axes.** Read as `tzyx`, each of the 25 frames has exactly one plane that is not empty (z 47 at
  t 0, 48 at t 1 to 12, 49 at t 13 to 18, 50 at t 19 to 21, 25 at t 22 to 24; 536 to 727 pixels of id 1), the
  record's "each object is drawn on one in-focus plane per timepoint";
- **label frame against raw frame.** The outline of label (t, z) lies on an in-focus cell of raw (t, z) at
  t = 0, 13 and 24, and on no cell of the raw frame 12 frames away at the same z;
- `harness smoke` passes (13.4 MB fetched), and `harness crop --n 4` writes 4 crops (18.6 MB). The labels are
  sparse, one object on one plane of 60 per frame, so the crop job rejected 40 unlabeled draws on the way.

The variants this dataset does not have were tested on files written with tifffile, served by the harness's
range server and compared with the arrays written, on random regions (indices, slices, steps, negative
indices) and frame by frame: ImageJ TZYX in a stored and in a deflated member; ImageJ TZCYX (presented as
tczyx); a shaped deflate label of several strips with `axes` tzyx and ztyx; pages of one deflate strip; tiles
with predictor; LZW strips with predictor, big-endian; raw big-endian pages; an OME BigTIFF TCZYX; an OME mask
written as ZCYX and bound as tzyx; an ImageJ stack behind one IFD; a ZYX stack (a series of one frame, and
with `axes: tyx`); a single page; an RGB movie; plain pages without a description (`axes: tyx`); two series in a file; and each error above, with a cut-short
ImageJ file and a cut-short shaped file among them. A 60 MiB hyperstack opens for at most 2 MiB and a 256-row
box of it costs at most 2 MiB more.
