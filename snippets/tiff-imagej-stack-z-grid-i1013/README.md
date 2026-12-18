# tiff-imagej-stack-z-grid-i1013

Reads one ImageJ TIFF z stack (`zyx`, one grey page per plane) at a plain URL or in a zip, **by range**, and
presents it **on the z planes of another ImageJ TIFF stack** (`grid`, normally the raw it pairs with). For a
label volume that covers the same depth as its raw on other z planes. Exactly one URL per array, no glob.

Why it exists: the four label volumes of Zenodo 6560759 (simulated widefield nuclei, Cytopacq) are isotropic,
161 planes with ImageJ `spacing=0.123806` (`unit=micron`), and their images are 100 planes with `spacing=0.2`;
both are 258 x 258 pixels of 0.123806 um. `tiff-zip-member-dtype-i351` reads either file, and smoke then
refuses the pair: `label 0 zyx [161, 258, 258] does not match raw 0 zyx [100, 258, 258] outside c`.
`ome-tiff-staged-z-grid-i825` does this for OME-TIFF; these files have no OME-XML.

- **z planes.** With `grid`, the array has the grid file's z planes. Plane `k` is the stored plane
  `floor(k * grid spacing / own spacing + 1/2)`: the stored plane nearest in depth to grid plane `k` (nearest
  neighbour, computed exactly from the decimal numbers of both headers; a grid plane midway between two stored
  planes takes the deeper). For 161 planes on 100: stored planes 0, 2, 3, 5, 6, 8, 10, ... 157, 158, 160; 61
  stored planes are not presented. A grid finer than the file repeats stored planes. Stored values are never
  mixed or interpolated, so ids stay ids.
- **How the two stacks are anchored in z: first plane on first plane.** Plane `k` of either stack is taken to
  lie `k` x its spacing below that stack's first plane, and the two first planes at one depth. This is what
  the deposit states: each TIFF carries the header of the ICS file it was converted from (ImageJ `Info`), and
  both say `parameter origin = 0.000000` on z with `parameter scale` 0.200000 (image) and 0.123806 (label), i.e.
  sample `k` at `0 + k x scale`. On that reading the stacks also end together: the last planes lie at 99 x 0.2 =
  19.800 um and 160 x 0.123806 = 19.809 um, 9 nm apart, so the first plane is presented on the first, the last
  on the last, and the middles of the two stacks are 4.5 nm apart. (The 0.07 um the issue saw is planes x
  spacing, 20.000 against 19.933 um, which counts half a plane beyond each end plane.) The study's Cytopacq
  configs were not read: github.com is not a host of this job. Other readings of the same headers move the
  choice by at most one stored plane (124 nm, less than a raw plane): both first faces at one depth
  (`floor((k + 1/2) * 0.2 / 0.123806)`, as `ome-tiff-staged-z-grid-i825` places its files) picks the next
  stored plane on 31 of the 100 planes, the two volumes centred on each other on 4, the two whole extents
  stretched onto each other on 14. The rule used lies between them, at most 0.31 stored planes (38 nm) from
  each.
- **y and x** are untouched: the file's own rows and columns.
- **What it checks before it places anything** (open raises otherwise, quoting for both files the series axes
  and shape and the ImageJ `images`, `slices`, `unit`, `spacing` and `X/YResolution`):
  - both files are z stacks (the grid file may have channels, not time points) and state `spacing` with a
    `unit` of nm, um (`micron`, `µm`) or mm;
  - the y and x sizes are equal, and where both files give `X/YResolution` the y and x extents are less than
    half a pixel apart;
  - **the stated tolerance in z:** the last planes of the two stacks, `(planes - 1) x spacing` below the first,
    lie less than half a plane of the coarser stack apart (here 9 nm against 100 nm). A stack one raw plane
    longer or shorter is refused. It does not shift, crop, pad or stretch a stack.
- **What it cannot check:** that plane 0 of both files is the same end of the sample. It is measured for the
  example below.
- **Voxel size**: z is the grid file's `spacing`, y and x the file's own `X/YResolution`, all in the ImageJ
  `unit`. Without `grid`, the file's own; a file that states none gives `None`.
- **Axes** `zyx`, dtype and values as stored.
- **Reads.** `open_array` reads the header and the IFDs of the grid file and of the file itself (for an ImageJ
  stack the first and the last MiB of each: 3.4 MB for a pair of the example), no pixels. A read touches only
  the pages its `z` selects, each once, and of a page stored in strips only the strips that hold the rows asked
  for (these files: one uncompressed strip of 133 kB a page); columns are cut after decoding. A tiled page is
  decoded whole. `access` is `plane` for a plain URL or a stored zip member; a deflated member, or a server
  without Range, is staged whole with `io.fetch` (`access: file`). The grid file is the one its own reader
  opens, so a job that opens the raw too fetches its header once.

## Params

- `grid` (str, optional): the url (plain, or `<zip url>::<member>`) of the ImageJ TIFF stack whose z planes the
  array is presented on. **How it is chosen:** it is the url of the raw the label pairs with, as the binding's
  `raw` entry gives it. It is needed when smoke reports a label's z size against its raw's. Whether the two
  files fit is decided by the snippet from their headers, and a pair that does not fit raises with both files'
  sizes, so nothing else has to be looked up (here two test files of 60 x 70 pixels, the grid one plane short):

  ```
  ValueError: the two stacks do not end at the same depth: from the first plane to the last the file spans
  160 x 123.806 = 19809 nm and params.grid 98 x 200 = 19600 nm, 208.96 nm apart, which is half a plane of the
  coarser stack (100 nm) or more; tiff-imagej-stack-z-grid-i1013 places the planes of two stacks that span one
  depth and does not crop, pad or stretch one: <url> has tifffile axes 'ZYX' (161, 60, 70), uint16, 161 pages,
  ImageJ images=161, slices=161, unit=micron, spacing=0.123806, YResolution (500000, 61903), XResolution
  (500000, 61903); params.grid <grid url> has tifffile axes 'ZYX' (99, 60, 70), uint16, 99 pages, ImageJ
  images=99, slices=99, unit=micron, spacing=0.2, YResolution (500000, 61903), XResolution (500000, 61903)
  ```

  Absent: the file's own planes, as stored (any multi-page grey TIFF, ImageJ or not). `harness describe` is
  not needed.

## What it refuses, at open, with what the file has in the message

- a file that is not a z stack of one channel with one grey page per plane (channels, RGB pages, a single
  plane, time points): `tiff-zip-member-dtype-i351` reads those, as stored;
- an ImageJ stack over 4 GB stored behind one IFD, and a series of which some planes have no page;
- with `grid`: the cases under "What it checks" above, and a `grid` that is not a url;
- more than one url: the grid file is a param, not a second url.

## Known limits

- **Nearest neighbour drops planes.** A stored plane that is not presented is lost: 61 of 161 here. The nuclei
  of the example are 63 to 79 stored planes deep, so each keeps its shape and 61.9% of its voxels (100/161 =
  62.1%); an object thinner than a grid plane could fall between two planes.
- **The anchoring is a reading of the headers**, see above: for these files every reading agrees to within one
  stored plane. For a pair whose spacings differ by a factor of two or more the readings lie further apart,
  and the z tolerance then refuses a pair whose extents (planes x spacing) agree but whose end planes do not.
- A label stack flipped in z against its raw passes the checks. Measure it, as below.
- Opening a label alone still reads its raw's header. Zenodo answers most requests of a job with 429 and a
  wait, which `io` waits out: an open of one pair takes minutes there.
- Only the first series of a file is read. An ImageJ file with `unit` but no `spacing` counts as not stating its
  z spacing; no default is assumed.

## Example

`examples/zenodo-6560759-lmrg-simulated-nuclei-widefield.yaml`: Zenodo 6560759, LMRG image analysis study,
four simulated widefield volumes `out_{c00,c90}_{dr10,dr90}_image.tif` (raw, read with
`tiff-zip-member-dtype-i351`) and their `..._label.tif` (this snippet, `grid` = its image). All eight files are
big-endian ImageJ 1.52p stacks, uncompressed, one strip a page, an IFD per plane.

`harness smoke` on it, cold cache, from `zenodo.org` through the job's proxy, 8 min 14 s, nearly all of it the
waits Zenodo asks for with its 429 answers (24 requests served, 167 answered 429, 423 s of waits asked for; its
first pair alone took 3 min 59 s and 3351567 bytes):

```
{"ok": true, "shapes": {"raw": [[100, 258, 258], [100, 258, 258], [100, 258, 258], [100, 258, 258]],
 "labels": [[100, 258, 258], [100, 258, 258], [100, 258, 258], [100, 258, 258]]}, "warnings": [], "errors": [],
 "bytes_fetched": 13406268}
```

Measured on the pair `out_c00_dr10`, downloaded once (35 MB) and served to the snippet by the harness's local
range server:

- **The array equals the file.** With `grid` it is `zyx [100, 258, 258]`, uint16, 200 nm in z, and equals
  `tifffile`'s planes `floor(k * 0.2 / 0.123806 + 0.5)`; without it `[161, 258, 258]` and equal to `tifffile`.
  40 random 256 x 256 boxes 1 to 9 planes deep and a strided, reversed read equal the same cut of the whole
  array.
- **Values** 0 and the ids 1..5, 185301 to 259348 voxels each; all five ids are on the 100 planes.
- **The label is not flipped or shifted in z.** For each nucleus, the depth of the image plane that is
  brightest over the nucleus' yx footprint (background 26 subtracted), against the centre depth of the stored
  label, both from plane 0 by each file's own spacing: 11.4 / 11.67, 8.0 / 8.21, 11.8 / 11.60, 6.4 / 5.85 and
  4.6 / 4.62 um, differences -0.27 to +0.55 um, mean +0.05 um. Flipped in z the label centres would lie at 8.14,
  11.60, 8.21, 13.96 and 15.19 um, 3 to 11 um from the image. On the presented planes the image's mean inside
  a nucleus' label is 64 to 72, and 35 to 41 in the rest of its footprint. The widefield blur (the image is
  bright several um above and below a nucleus) does not let this measurement tell the readings of the anchoring
  apart, which differ by 38 to 67 nm.

- `harness crop --n 4` on the example binding wrote four crops (plane 5 of `c00_dr90`, planes 62 and 64 of
  `c90_dr10`, plane 96 of `c90_dr90`) after rejecting 3 boxes without a label and 9 that overlapped, in 15 min
  30 s and 20746300 bytes, again mostly Zenodo's waits. `harness verify` reports one error per crop, `crop.json
  has no licence`, which is the test record's (the issue's Record block carries no licence), and nothing else.
  In the overlay of plane 64 of `c90_dr10` the label outlines run along the edges of the two nuclei that are
  in focus there.

Tested besides, through the real loader and `IO` over the harness's local range server (22 tests, not part of
the PR, which may add one directory), on ImageJ files written with `tifffile`: 161 planes on 100 against a map
computed independently in decimal arithmetic, read back over int, slice, strided, reversed, negative and empty
selections; no `grid`; the file as its own grid (identity); a coarser file on a finer grid (11 planes of 0.5 um
on 26 of 200 nm, planes repeated, the grid in nm); a tie (the deeper plane); a grid file with channels; a grid
one plane longer or shorter refused, end planes 90 nm apart accepted and 110 nm refused; another x size,
another `XResolution`, a missing `spacing`, a missing or non-metric `unit`, a TIFF without ImageJ description,
a single plane and a time series as `grid` refused, each with both files' sizes in the message; a plain
multi-page TIFF without `grid`; uncompressed, deflate, LZW with predictor, strips of 1, 7 and 10 rows, tiled,
little- and big-endian files; that opening a pair of 84 MB and 52 MB fetches at most 4 MiB and a 256 x 256
patch at most 2 MiB more, and a second open nothing; a stored zip member (`plane`) and a deflated one (`file`).

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
