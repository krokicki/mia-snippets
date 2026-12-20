# xy-txt-cell-traces-zip-tiff-grid-i1310

A **label only**. It fills cell outlines that a zip keeps **one per text file**, each the traced boundary of one
cell, on the grid of the image the cell was traced on, one image per z plane.

## What it reads

- **The outline zip** (the one url, the zip itself and not a member). A cell's file is named `<prefix><n>.txt`:
  `<prefix>` names an image's cells and `<n>` numbers them (`CellCoordinates/JH01-003-ab-1.txt` .. `-30.txt`).

  ```
  x<TAB>y
  305<TAB>794
  304<TAB>793
  ...
  305<TAB>794
  ```

  The first line is the header `x y`. Every further line is one pair of whole numbers: the pixels of the cell's
  boundary in order, each at most one pixel from the one before along x and y, and the last next to the first
  (in these files it repeats it). Lines end in CR LF or LF.
- **The images** (`params.pairs`): single-image TIFFs, zip members or plain files. They lie in another zip, under
  names that no rule derives from the outline files (`JH01-003-ab.tif`, `JH15-004_ab_02.tif`,
  `JH15-010_ad_02.tif`, `gp17-001-ab-edit.tif`), so the binding writes each pair out:
  `{image: <url>, outlines: <prefix>}`. The pairs are the planes, in the order given, which must be the order of
  the planes of the raw the label pairs with. Only the images' TIFF headers are read; no pixel is decoded.

The array is `zyx` (z is there for one image too, as its raw reader has it), `uint16`, `access: plane`,
`voxel_size_nm` None: the files state no pixel size.

## Where a pair (x, y) lies

- **column = x - 1**: x counts columns from the left edge, the first being 1.
- **row = height - 1 - y** with `origin: bottom-left`, the default: y counts rows **up from the bottom edge**,
  the bottom row being 0. With `origin: top-left`, row = y.

This is measured, not stated by the files (their README says nothing about it; the outlines were extracted in
MATLAB, whose indices start at 1 and whose plots have y up). On four images of Zenodo 5001583 the mean grey of
the image on the trace's pixels was taken for every shift of -4..4 pixels in x and y, with y counted from the
bottom and from the top:

| image (1200 x 1600) | image mean | on the trace, bottom-left as above | best shift from it (x, y) | on the trace, top-left |
|---|---|---|---|---|
| `JH01-003-ab.tif` | 154.0 | 122.9 (dark walls) | 0, 0 | 158.5, flat over all shifts |
| `JH01-003-ad.tif` | 131.1 | 100.7 (dark walls) | 0, 0 | 126.3, flat over all shifts |
| `JH15-004_ab_02.tif` | 123.6 | 158.8 (bright walls) | -1, 0 (159.0) | 124.7, flat over all shifts |
| `gp15-072_001.tif` | 99.4 | 85.4 (dark walls) | +1..2, -1 (84.7) | 93.9, flat over all shifts |

Counted from the bottom the traces follow the cell walls (overlays on `JH01-003-ab` and `JH15-004_ab_02` were
looked at); counted from the top they lie on nothing. The placement is good to about a pixel: the walls are
several pixels wide and the extremum is shallow. The draft binding of issue 1310 proposed `top-left` as the
reading to try first; for these files it is the wrong one, hence the default.

## What a pixel holds

- **0** where no cell was traced. A set that traces some cells of an image (20 to 30 here) says nothing about the
  rest: 0 is "not annotated".
- **The 1-based rank of the cell's `<n>`** among the files of its image's prefix: 1..N in numeric order of
  `<n>` (`-2.txt` before `-10.txt`). Where a number is missing the ranks close up: `JH15-010-ad-` has no
  `-6.txt`, so `-7.txt` is id 6 and its 29 cells are 1..29. The ids restart in every plane.
- **A cell is its trace and every pixel the trace encloses**: the trace's own pixels, and those with a nonzero
  winding number about the closed chain of pixel centres. This is the region whose boundary was traced. It
  differs from "fill the holes of the drawn line" only in a pocket that the trace cuts off by a diagonal step,
  which belongs to no region: of the 5,111 traced files of the zip, 5,075 give the same pixels both ways and 36
  differ, by 510 pixels in all.
- **Where cells overlap, the smaller keeps the pixels.** Neighbouring cells are traced along the same wall and
  their traces cross it by a few pixels: 0.7 to 2.0 % of the labelled pixels of the three planes drawn in full lie
  in two cells. A pixel holds one id; the cells are drawn largest first (by enclosed area; of two equal ones the
  higher id is on top), so a neighbour loses a sliver along the wall and no cell is hidden.

## Params

No param needs `harness describe`'s format parsers; the snippet's errors say what the zip offers.

- **`pairs`** (required): one `{image: <url of the TIFF>, outlines: <prefix>}` per z plane, in the raw's plane
  order. `<prefix>` is everything before the cell number, folder included: `CellCoordinates/JH15-004-ab-`.
  Take the images from the raw's urls and find each one's outlines in the zip's listing
  (`harness list <zip url>`). A prefix that matches nothing raises with the choices:

  ```
  <zip>: no member is named 'CellCoordinates/JH15-004-<n>.txt' (params.pairs, outlines: 'CellCoordinates/JH15-004-');
  the zip holds traced outlines (files <prefix><n>.txt that start with the header 'x<TAB>y') under 172 prefixes,
  those most like it: ['CellCoordinates/JH15-004-ad-', 'CellCoordinates/JH15-004-ab-', ...]; numbered .txt files
  under 209 more lack that header and are not read; `harness list <zip url>` shows every member
  ```

  Pair an image only with outlines that can belong to no other image: where a sample and leaf side have several
  images (`gp17-001-ab-edit.tif` and `gp17-001-ab-2-edit.tif`), the names do not say which was traced.
- **`origin`**: `bottom-left` (default) or `top-left`, the corner y counts from. Leave the default for Zenodo
  5001583. Neither raises on files of the other kind unless a coordinate leaves the image, so for another set it
  is chosen by looking at the label over its image.
- **`outside`**: `error` (default) or `clip`. A trace that leaves the image raises at open and says by how much:

  ```
  <zip>::CellCoordinates/gp15-035-27.txt: x 61..280, y 884..1202 leaves the image ...gp15-035_001_20x.tif (1600
  wide, 1200 high: x 1..1600, y 0..1199) by up to 3 pixels, 15 of its 1022 points; ...
  ```

  A few pixels at an edge is a cell cut by the image's border (some gp files reach y = 1202 on a 1200-row
  image): set `clip`, which draws the part of the cell that is in the image. Hundreds of pixels is the wrong
  image or the wrong origin. A cell with no point in the image raises either way.

## What raises

- The zip's **other convention**: files named `<f1>.<f2>.<side>.<cell>.txt` have no header and hold cell-centred
  coordinates with fractions and negative values (`26.628 -124.19`). They lie on no image's pixels; the error
  says so.
- A line that is not two whole numbers, a step of more than one pixel, an outline whose last point is not next
  to its first: this reads a boundary traced pixel by pixel and draws no line between distant points.
- A prefix or an image named twice; an image that is not a TIFF; more than 65,535 outlines under one prefix.
- An image whose size differs from the first image's, when its plane is read.

## Known limits

- **The zip is fetched whole at open** (19.6 MB here, 94 MB of text unpacked) and the outlines of the pairs are
  parsed and held in memory. Zenodo limits requests, not bytes: one member took 40 to 70 s, so the 30 members of
  a plane one by one are half an hour, and the whole zip is a few requests. A zip of outlines too large to take
  whole is for another snippet.
- **The grid is the first image's**; every image of one array must have its size. Each plane's image header is
  read once, when the plane is first read; a deflated member is fetched whole for it (1.4 to 1.6 MB here), which
  the raw reader fetches too and the cache serves to both.
- The placement is measured to about a pixel on four images, not stated by the dataset.
- Only single cells per file, without holes; one closed trace is one cell.

## Tested on

`zenodo-5001583-leaf-epidermal-cell-outlines` (Vőfély et al., leaf epidermal cell shape):

- `CellCoordinates.zip` holds 11,346 outline files. 5,111 under 172 prefixes (`JH*`, `gp15-*`, `gp17-*`) are
  traces as above, every one: header `x<TAB>y`, CR LF, whole numbers, 83 to 4,210 points, every step one pixel,
  closed by repeating the first point; x 2..1600, y 0..1202. The other 6,235, under 209 prefixes, are the
  cell-centred convention and raise.
- The example binding pairs the 12 `JH` images whose sample and leaf side have exactly one image with their
  outlines: 30, 30, 20, 20, 30, 30, 20, 20, 30, 30, 30 and 29 cells (319 files), all inside the 1200 x 1600 grid
  (x 8..1595, y 14..1194).
- Planes `JH01-003-ab`, `JH01-003-ad` and `JH15-004_ab_02` drawn in full: 30 ids each, 59.3, 44.7 and 60.2 % of
  the pixels labelled; every cell keeps more than 90 % of its pixels under the overlap rule. A region read equals
  the same slice of the whole plane (300 random boxes with steps, negative steps, single rows and columns, empty
  ranges, z ranges).
- `gp15-035_001_20x.tif` with `CellCoordinates/gp15-035-`: raises by default (3 pixels above the top edge), and
  with `outside: clip` gives 29 ids on 47.9 % of the pixels.
- `harness smoke` on the example binding: `ok`, raw and label `[12, 1200, 1600]`, one warning, that the label's
  dtype uint16 is not the record's float64 (the record describes the coordinate files).
