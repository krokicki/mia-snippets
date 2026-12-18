# imagej-roi-files-tiff-grid-i1108

Reads **loose ImageJ `.roi` files**, one outline per file as ImageJ's File > Save As > Selection writes them, as
a `yx` instance label on the pixel grid of the **TIFF** they were drawn on.

It is a label reader only; bind the TIFF itself as raw with a TIFF snippet (`tiff-pages-staged-i383` in the
example). `imagej-roi-zip-tiff-grid` takes the ROIs as one RoiSet zip and `czi-mosaic-imagej-roi` fills loose
`.roi` files onto a CZI; this one takes loose `.roi` files and the grid from a TIFF. No ImageJ ROI library is on
the harness allowlist, so `snippet.py` parses the `.roi` files itself (`struct`): the 64-byte big-endian header
and the coordinate block after it. It has no params.

## `urls: [<one or more .roi>, <their TIFF>]`

Every url whose file name ends in `.roi` (any case, a `?query` ignored) is an ROI; exactly one other url is the
TIFF. Each is a plain URL or a zip member (`<zip url>::<member>`), and a glob url (`<zip url>::<glob>`,
`<dir url>/::<glob>`) stands for the files it matches, sorted by name.

- **The TIFF** gives the grid: the Y and X size of tifffile's `series[0]` and the y/x voxel size (OME
  `PhysicalSize{X,Y}`, or ImageJ `unit` with `X/YResolution`; `None` otherwise). None of its pixels are read:
  it is opened by range (header only), or read in place when the binding's raw has staged the same file. The
  TIFF must be one plane (axes Y and X, with samples or channels at most); a stack is refused, since a `.roi`
  filled on one `yx` plane could not pair with it.
- **The `.roi` files** are staged whole at open (a few kB each, one request per file) and parsed there, so a
  file this snippet does not read fails at open with its type, subtype, options and version.
- **The array** is `yx`, `uint16` (`uint32` for more than 65,535 ROIs), with the TIFF's y and x size and voxel
  size. A pixel holds the id of the ROI that covers it, 0 where none does. An ROI's **id is its 1-based position
  among the `.roi` urls** as the binding lists them (a glob's files in name order). Where two ROIs overlap, the
  later one is kept. With one `.roi` per image, as in the example, the label is 0 and 1.
- **ROI types.** Polygon, freehand and traced outlines (types 0, 7, 8; subtype 0), with the float coordinates
  when the header says they follow (sub-pixel option, version >= 222), else the int16 ones added to the
  bounding box corner. Anything else (rectangle, oval, composite, line, point, ellipse, rotated rectangle, ...)
  is refused, as are an outline of fewer than 3 points and one with a negative int16 offset.
- **Wrong image guard.** An ROI that lies wholly outside the TIFF's grid is an error at open. ROIs partly
  outside are clipped.
- **Access `plane`.** A read fetches nothing. It fills, for each outline that reaches the region, only the rows
  and columns asked for (2 ms for the example's whole 960 x 1280 plane).
- The ROI header's channel/slice/frame position, name, colours and overlay properties are not read.

## How an outline is filled

As ImageJ fills it, so that the label is the mask ImageJ measures the ROI on.

- **Spline-fit polygons.** A polygon the user ran Edit > Selection > Fit Spline on is saved as the vertices
  the spline was fitted through, with the header's spline-fit option (bit 1) set, and ImageJ fits the spline
  again when it opens the file. This snippet does the same (`PolygonRoi.fitSpline`): a cubic spline of x and of
  y over the summed square roots of the edge lengths, closed by repeating 7 vertices at both ends, evaluated at
  one point for every two pixels of the polygon's perimeter (at least 100). The polygon of those points is what
  is filled. The option is honoured on a polygon (type 0) of version >= 218 and refused on a freehand or traced
  outline, where ImageJ measures the perimeter another way and nothing was there to test against.
- **Pixels.** ImageJ's convention (`PolygonFiller`): an integer coordinate is a pixel corner, pixel `(x, y)`
  spans `[x, x+1) x [y, y+1)`, and a pixel belongs to the ROI when the outline encloses its centre (even-odd
  rule). A pixel whose centre lies exactly on an edge counts as left of it, as in ImageJ.

There is no param for another convention. ROIs whose integer vertices are the outline's own pixels (Cellpose's
`--save_rois`) need `imagej-roi-zip-tiff-grid` with `vertices: pixels`; filled here they lose their bottom
and right boundary pixels.

## Known limits

- The spline is ImageJ's as I remember its source and as the record's measurements confirm (below); the source
  itself could not be fetched in the job's sandbox. On 19 of the record's 20 ROIs the label has exactly the
  pixel count ImageJ measured, on one it has one pixel more (B1601-CondCO-day18-a: 242,701 against 242,700). I
  did not find which pixel or why; float32 against float64 arithmetic in the spline does not change it.
- Read through the harness on real data: one spline-fit polygon with float coordinates beside its TIFF, both
  plain URLs (the example). Int16 coordinates, freehand and traced types, several ROIs in one label, zip members
  and globs, a deflated member, clipping at the grid edge and the refusals were run on synthetic files over the
  harness's range server; there the fill agrees with a per-edge even-odd reference on 200 random polygons, and
  a region read equals the same slice of the whole plane.
- One TIFF plane per array: ROIs drawn on different slices or channels of a stack are not placed.
- Each `.roi` url is one request at open. Thousands of loose files are slow to open; a RoiSet zip is not.

## Tested on

`zenodo-16311731-cerebral-organoid-brightfield-rois` (examples/): `B310-CondCO-day18-a.roi` (2,738 bytes,
version 228, type 0 polygon, options 129 = sub-pixel + spline fit, 216 vertices about 10 px apart) and
`B310-CondCO-day18-a.tif` (single-page ImageJ TIFF, yx 960 x 1280 uint8, `unit=micron`, X/YResolution
462962/1000000, so 2160.0045 nm per pixel, the record's value).

- `harness smoke`: raw `[960, 1280]`, label `[960, 1280]`, 1,232,348 bytes fetched (the two files, once each);
  the one warning is that the record states no label dtype.
- **Pixel counts.** The record's `morphological_analysis_on_referencedatabase.csv` gives each image's area in
  um^2; divided by the squared pixel size (1000000/462962 um) all 20 are whole numbers, ImageJ's pixel counts.
  The sample's is 315,315 and the label has 315,315 pixels. The polygon through the stored float vertices
  without the spline has 315,262 and through the int16 ones 315,294, so the spline is what was measured. I
  downloaded all 20 `.roi` files (same version, type and options, 118 to 230 vertices) and filled them outside
  the harness: 19 counts are exact, one is one pixel over (above).
- **Ties.** Spline points never put an edge exactly on a pixel centre, so the tie rule was checked on integer
  outlines: the first three freehand ROIs of `zenodo-18886624-bio407-cos7-dfx-cellpose-rois`
  (`1_Control_P1_rois.zip`), which ImageJ measured at 60,391, 50,926 and 49,392 pixels per that record's result
  table, fill to 60,391, 50,926 and 49,392 here, with 216, 149 and 238 edge crossings on a pixel centre.
- **Frame.** The organoid is dark on a bright field (mean 38 inside the label, 221 outside). The mean of the
  8 px just outside the outline minus the 8 px just inside is 55.0 grey levels as read, and at most 32.0 with
  the label moved 20 px along y or x or flipped along either axis; on the other images of the record the same
  ROI gives at most 20.6. So the outline lies where the file puts it, with no flip or offset. The same holds
  for the 18 other pairs of equal stem (30 to 56 as read, at most 0.73 of that moved or flipped).
- **The record's other files.** The record page cannot be listed by the harness, but Zenodo's API lists 20
  `.roi` and 20 `.tif`: 19 pairs share a stem, and `B410-CondCO-day18-b.roi` has no `B410-CondCO-day18-b.tif`
  but fits `B410-CondCO-day18-c.tif` (51 levels across its outline there, at most 13 on any other image; its
  count matches the CSV column `B410-CondCO-day18-b.tif`). The example binds the sample pair only.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
