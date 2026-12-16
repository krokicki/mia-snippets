# imagej-roi-files-tiff-grid-krokicki-333

Reads **loose ImageJ `.roi` files** (one outline per file, as *File > Save As > Selection* writes it) as instance
ids on the pixel grid of the **single-page grey TIFF** each was drawn on, and reads those TIFFs themselves.

`imagej-roi-zip-tiff-grid` takes ROIs only as one zip, and `czi-mosaic-imagej-roi` takes loose `.roi` files only
on a CZI grid. No ImageJ ROI library is on the harness allowlist, so `snippet.py` parses the `.roi` files itself
(`struct`): the 64-byte big-endian header, the coordinate block after it, and the spline ImageJ fits through the
vertices of an outline saved with its spline-fit flag.

## urls

TIFF files (`.tif`, `.tiff`) and `.roi` files, each a plain URL or a zip member (`<zip url>::<member>`); a glob
url (`<zip>::<glob>`, `<dir>/::<glob>`) stands for its matches. Order in the binding does not matter. No
directory index is needed: on a host without one (Zenodo's `/files/`) the binding lists every file. There are no
params.

| urls | array |
|---|---|
| one TIFF | raw, `yx`: its pixels |
| several TIFFs | raw, `zyx`: one TIFF per z plane, in file name order |
| one TIFF and one or more `.roi` | label, `yx`: every `.roi` is an object on that image, whatever its name |
| several TIFFs and their `.roi` files | label, `zyx`: plane k is the k-th TIFF, filled with the `.roi` of its file name |

- **Plane order** is the TIFFs' file names with digit runs compared as numbers (`B6-…` before `B310-…`,
  `cell2` before `cell10`). A raw and its label get the same TIFF urls, so plane k is the same file in both.
- **Pairing in a stack** is by file name without extension: `<stem>.tif` with `<stem>.roi`, folders ignored,
  compared as written in the url (case and percent-encoding included). Each TIFF takes exactly one `.roi`. A
  TIFF without a `.roi`, a `.roi` without a TIFF, two `.roi` or two TIFFs of one name are refused at open, and
  the error lists the names. An image without an outline is left out of both the raw and the label urls, or
  bound as a `yx` pair of its own (which is also how a `.roi` whose name differs from its image's is bound).
- **The label's TIFF urls** give the plane order and the grid (shape and voxel size, from the first TIFF's
  header). None of their pixels are read for the label.

## The images

Each TIFF is one single-page grey image (tifffile series axes `YX`); a multi-page, RGB or multi-series file is
refused with its axes. `shape`, `dtype` and `voxel_size_nm` come from the first TIFF's header: voxel size is the
ImageJ calibration (`unit` with `X/YResolution`, pixels per unit) or OME `PhysicalSize{X,Y}`, else `None`; z has
none, the planes of a stack are separate images. Open reads that one header. Every other TIFF is opened when
its plane is read, and one whose size, dtype or pixel size differs from the first raises there, naming both.

`access` is `chunk` when the first TIFF stores its pixels uncompressed in one run: the rows a read asks for are
fetched by range. Otherwise it is `plane` and a page is decoded whole. A file that cannot be read by range (a
deflated zip member) is staged whole.

## The label

A pixel holds the id of the ROI whose outline encloses its **centre** (ImageJ's convention: an integer
coordinate is a pixel corner; even-odd rule), 0 where none does. The id is the **1-based position of the ROI
among its plane's `.roi` files in file name order** (digit runs as numbers); ids restart in every plane, and in
a stack, where a plane has one `.roi`, every id is 1. Where two ROIs overlap, the later one is kept. `uint16`.

- **ROI types.** Polygon, freehand and traced outlines (types 0, 7, 8, no subtype) and plain rectangles
  (type 1). Coordinates are the floats when the header says they follow (sub-pixel option, version ≥ 222), else
  the int16 offsets added to the bounding box corner. Oval, composite (shape), rounded rectangle, ellipse,
  rotated rectangle, line, point and text ROIs are refused when their plane is read, with the type's name.
- **Spline-fit outlines.** ImageJ saves a spline-fit polygon as its *nodes* plus a flag (header option bit 1),
  and fits the spline again when it opens the file. The snippet does the same, following
  `PolygonRoi.fitSpline`: a closed cubic spline through the nodes, its parameter growing by the square root of
  the distance between nodes, evaluated at one point per two pixels of the node polygon's perimeter (at least
  100), and fills that curve. Without the flag the vertices are filled as stored.
- **Wrong image guard.** A ROI that lies wholly outside the TIFF's grid raises when its plane is read. A ROI
  partly outside is clipped.
- **Reads.** A plane's `.roi` files are fetched whole the first time the plane is read (a few KB each) and their
  outlines kept; each read fills only the region asked for. `access` is `plane`. So a wrong `.roi` in plane 7
  is an error of the read that touches plane 7, not of open.
- The ROI header's channel/slice/frame position, name and colours are not read.

## Known limits

- The spline is written from ImageJ's source as I remember it, not run against ImageJ. What supports it is the
  example's table of ImageJ measurements (below). ImageJ computes it in single precision and closes it by
  repeating a few nodes at each end, where this snippet solves the periodic system in double precision. On the
  example the fill differs from ImageJ's count by one pixel in 4.9 million; whether that pixel comes from this
  was not looked into.
- A pixel centre exactly on an outline belongs to the ROI when the outline's interior lies to its right or
  below. ImageJ's own rule for that case was not compared.
- Tested on real data: polygon ROIs with float coordinates and the spline flag, uncompressed ImageJ TIFFs at
  plain URLs. Tested on synthetic files only: int16 coordinates, freehand type, rectangles, several ROIs on one
  image, a compressed TIFF, files that must be staged whole, and the refusals. Not run at all: zip members and
  glob urls (they go through `io.expand` and the `NeedsFetch` fallback), OME TIFFs, more than 65,535 vertices.
- In a stack one `.roi` per image, named as the image. Several objects per image are read only for a single
  TIFF (`yx`).
- `<stem>` is compared as the urls write it; `a%20b.tif` and `a b.roi` do not pair.

## Tested on

`zenodo-16311731-cerebral-organoid-brightfield-rois` (examples/): 20 brightfield images of day-18 cerebral
organoids and 20 outlines, files at plain Zenodo URLs. Every TIFF is big-endian ImageJ 1.53i, single page,
`YX` 960×1280 `uint8`, uncompressed in one strip, unit `micron`, 462962/1000000 px per micron (2160.0045 nm).
Every `.roi` is version 228, type 0 polygon, options 129 (sub-pixel floats, spline fit), 118 to 230 vertices
about 10 px apart.

- **The fill is ImageJ's measurement.** The deposit's CSV gives `Area [um^2]` and `Perimeter [um]` per image.
  The pixel count of each of the 20 labels times (2.1600045 µm)² equals the CSV's area to the pixel for 19
  images (B310-CondCO-day18-a: 315,315 px) and is one pixel more for one (B1601-CondCO-day18-a: 242,701 against
  242,700). The fitted curve's length equals the CSV's perimeter to 7 digits for all 20 (4649.03 µm against
  4649.030931). Filling the polygon through the stored vertices instead gives about 50 px less per image.
- **Frame.** The step in mean grey level across each outline (a 6 px band inside against one outside) was
  measured on all 20 TIFFs. Each of the 19 outlines that has a TIFF of its name steps most on that TIFF (17 to
  43 grey levels; under 15 on any other). So the outlines sit on the organoid edge with no flip, transpose or
  offset.
- **One pair is named differently.** The deposit has `B410-CondCO-day18-b.roi` but no `-b.tif`, and
  `B410-CondCO-day18-c.tif` but no `-c.roi`. The `-b` outline steps by 29.6 on `-c.tif` and 6.6 at most on any
  other TIFF, and the deposit's analysis overlay `B410-CondCO-day18-b.jpg` correlates 0.978 with `-c.tif` (0.85
  at most with another TIFF). The example binds them as a `yx` pair of its own and marks it for a human look.
- **Stack.** The other 19 pairs are bound as one `zyx` raw and one `zyx` label of `[19, 960, 1280]`. Read
  through a local stand-in for `io`, every plane of both equals its file read alone, for whole planes and for
  six regions with steps, negative steps, int indices and empty slices.
- **Raw pixels.** A scale bar and its caption are burned into the image near the bottom edge in the four images
  I rendered; the snippet returns the pixels as stored.
- `harness smoke`: raw `[19, 960, 1280]` and `[960, 1280]`, labels the same, 2.1 MB fetched. `harness crop
  --n 8`: 8 crops, no errors, 8.4 MB; in the overlays I looked at the outline follows the organoid body.
  `harness describe --binding` on all 19 planes (the central 960×1024 of each): 9% to 37% labelled, one id of one 4-connected component per
  plane.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
