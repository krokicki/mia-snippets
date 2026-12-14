# jpeg-txt-corner-boxes-krokicki-246

Reads a set of JPEG images as one array, one image per z plane (`z` is kept for a single image too), or the
**box tables in pixel corners** that belong to them as a label array on the same grid.

The array is either

- **images**: 8-bit JPEG (`imagecodecs`, libjpeg), grey (`zyx`) or three components (`zcyx`, c = R, G, B),
  returned as stored; or
- **box tables**: one text file per image, no header, one row per box, `class min min max max` separated by
  spaces: a whole class id from 0 and the box's two corners in the pixels of its image, as decimals
  (`0 213.02 764.11 289.02 856.11`). These are not YOLO rows (a centre and a size as fractions of the image;
  `jpeg-yolo-boxes-2` reads those). Each table is rasterised (`zyx`, `uint16`) on the grid of **the image with
  the same file name stem** (`bounding_boxes/<stem>.txt` -> `images/<stem>.jpg`, any folder, any extension),
  whose header is read for it. Blank lines are passed over; a table without rows is an all-background plane.

## URLs

A plain file, a zip member `<zip url>::<member>`, a zip member glob `<zip url>::<pattern>` or a glob over an
HTTP directory index `<dir url>/::<pattern>` (`fnmatch`; `*` also crosses `/`), expanded with `io.expand`. A url
whose file name ends in `.txt` is a box table; every other url is an image.

- **Raw:** the image urls. z is binding order, and member name order within a glob (the order `jpeg-zip-glob`
  gives the same glob).
- **Labels:** *the image urls of the raw, in the raw's order*, and the urls of the tables (anywhere in the
  list). z follows the images, never the tables: plane k is the table of image k, found by stem. Open fails
  unless every image has exactly one table and every table an image, and when two images share a stem; the
  error names the files. Anchor globs at their folder (`…/images/*.jpg`, `…/bounding_boxes/*.txt`): a bare
  `*.txt` also matches file lists beside the folders, which then have no image.
- **macOS sidecars** among the files a glob matches are left out: everything under `__MACOSX/`, every `._*`
  file and `.DS_Store`.

## Params, and how each is chosen

None of them needs `harness describe`: the errors of `harness smoke` say what the files hold.

- **`order`** (labels, required): `yxyx` when a row is `class ymin xmin ymax xmax`, `xyxy` when it is `class
  xmin ymin xmax ymax`. The tables do not say which, and on a square image both orders stay inside it, so the
  numbers do not settle it either. **Look before choosing**: draw the boxes of one image both ways; the right
  order frames the objects, the wrong one lies on the transposed places. A deposit's code or folder names may
  hint (`...YminXminYmaxXmax...`), which the binding's reason should name next to what was seen. Left unset,
  the error shows the first table's first rows. A row whose max is not above its min in the chosen order raises
  (a centre and a size, or another order), and so does a table whose numbers are all within 0..1 (fractions).
- **`boxes`** (labels, required): `instance` fills each box with its 1-based row number among its table's boxes
  (blank lines are not counted; ids restart in every plane); `semantic` fills it with class id + 1.
- **`classes`** (labels, required): the class names in class id order, the first is id 0. The tables hold ids
  only; the list says what they mean and how many there are. A table with an id past the list raises, listing
  the ids it holds.
- **`overhang`** (labels, default 0): how many pixels a box's corners may lie beyond the image edge; such a box
  is clipped to the image. With the default, a table with a box that leaves the image raises, saying how many
  of its boxes are out and how far the furthest is. A few pixels are boxes of objects cut by the frame: set
  `overhang` to the largest value found in the files, **not higher**. Hundreds of pixels mean the table was
  drawn on another grid than this image's (another size, another image): such a stem goes into `exclude`, and a
  large `overhang` would hide it. A box with nothing left inside the image raises.
- **`exclude`**: file name stems (without folders and extension, as strings) left out of the array: an image of
  another size, which is then bound as an array of its own by its own glob, or an image whose table was drawn
  on another grid. On a label array it leaves out the image and the table of each stem. Give a raw and its
  labels the same list, so they keep the same planes. A stem that no file among the urls has raises.
- **`count`**: the number of images the array must have, after `exclude`; open fails on another number. Give
  raw and labels the same.

`order`, `boxes`, `classes` and `overhang` are refused on a raw (urls without a `.txt`).

## How boxes are painted

- Background is 0. A box covers every pixel it touches: its edges are moved outwards to pixel boundaries (an
  edge within 1e-6 px of a boundary is on it), pixel k of an axis being the interval k..k+1. Then it is clipped
  to the image.
- Boxes are painted largest first (by the area inside the image), so where two overlap the smaller one is on
  top; file order breaks ties, so of two identical rows the later one is seen.
- A row that is not a whole class id and four finite numbers raises, naming file and line. More than 65,535
  boxes in a table raise.
- **The labels are boxes, not masks**: where a box was drawn, not the object's outline. Whether a binding may
  call that `instance` or `semantic` is a human's decision (see the example binding's `reasons`).

## Access, dtype, voxel size

`plane`: one file is one plane (all of its `c`). A stored member or Range-capable URL is read through `io.open`;
a deflated member raises `NeedsFetch` and is staged whole with `io.fetch` (one request). `open_array` reads the
listings, the first image (header only, nothing decoded) and, for labels, the first table. Reading a label plane
gets its table and its image (for the size); `io` keeps the image, so the raw plane of the same crop costs no
more. The last decoded plane is kept, so three `c` planes decode once. `uint8` for images, `uint16` for boxes.
Voxel size `None`: a JPEG's density is a print size.

## Known limits

- All images of one array must have the first image's size and component count; another one raises at `read`,
  naming the file and pointing at `exclude`. Sizes and tables beyond the first are checked at `read`, not at
  open, so a binding's author reads every plane once (or lists the sizes) before trusting a glob.
- `overhang` is checked per table at `read` as well: a value too small for a table not yet read fails there.
- An image without a table raises at open; it is not read as background (an empty table is).
- JPEG only: 8-bit, 1 or 3 components; no CMYK, no 12-bit, no PNG or TIFF.
- An image with an Exif orientation of 2..8 is returned as stored, and its table raises: the corners could be
  of the stored or of the displayed picture, and this snippet does not turn boxes.
- Corners only, axis-aligned, in pixels of the image as stored. No rotated boxes, no polygons, no fractions.
- A clipped box is shown as its part inside the image, and overlapping boxes hide each other (smaller on top):
  the table's full extents are not recoverable from a plane.
- Tested on real data on deflated zip members and grey JPEGs only. Stored members, a colour JPEG, an empty
  table, `xyxy`, the Exif refusal and the row refusals were exercised on synthetic files.

## Example

`examples/figshare-8266484-fecral-stem-defect-boxes.yaml`: STEM micrographs of irradiated FeCrAl alloys with
boxes around three kinds of defects (figshare 8266484, `DataSetFinal.zip`, 43 MB, 165 images and 165 tables).
What the files turned out to be, beyond the record:

| array | images | size | boxes | past the edge (clipped) |
|---|---|---|---|---|
| `images/*.jpg` less 9 stems | 156 | 1024 x 1024 | 11,586 (classes 0/1/2: 3,937 / 5,107 / 2,542) | 211, at most 5.92 px |
| `images/g[12]_*.jpg` | 8 | 2048 x 2048 | 1,005 (161 / 592 / 252) | 23, at most 3.80 px |
| left out: `grid1_roi1_500kx_0p5nm_haadf1_0027` | 1 | 1024 x 1024 | 126, up to 2052 | its table is of a 2048 grid and fits the image at no scale |

Each raw has an `instance` and a `semantic` label. `order: yxyx` was decided by looking: drawn that way the
boxes frame the loops and dots of `grid1_roi1_500kx_0p5nm_haadf1_0013`, `BF X500K, 05 (3)` and
`g1_backonzone_GBtowardsfrom_0005`; drawn as `xyxy` they lie beside them.

While testing, every plane of all six arrays was read through the snippet (the real loader and `io`, deflated
members) and compared with a separate reading of the same files from the staged zip: the 164 images decoded with
`imagecodecs.imread`, the 328 label planes painted pixel by pixel from the tables' text. All were equal. 256
rows repeat an earlier row of their table exactly, and the later copy covers the earlier one in the instance planes; every other box
has pixels of its own. The table the issue names, `0501_300kx_1nm_clhaadf3_0006.txt`, is plane 0 (24 boxes) and
was read after `grid1_roi1_500kx_0p5nm_haadf1_0013.txt` (32 boxes, one of them 2.46 px over the top edge). The
example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit that
adds it); a binding written by the worker names a commit that contains the snippet.
