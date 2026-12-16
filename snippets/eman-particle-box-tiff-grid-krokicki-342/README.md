# eman-particle-box-tiff-grid-krokicki-342

Reads the particles of one plain **EMAN `.box` file** as a label on the grid of the **TIFF micrograph** they
were boxed on. A `.box` file holds boxes, not pixels, so `read` paints its plane: `yx`, the shape of the TIFF's
first page, `uint16`, 0 for background and, for each particle, its **1-based number in the file** (ids restart
in every file). The axes are the ones `tiff-zip-member-box-i90` gives a single-page grey TIFF, so the label
pairs with it.

It exists because the catalog's other particle readers want something else: `eman-helix-box-mrc-grid` reads the
helix form of `.box` (rows flagged -1 / -2) on an MRC grid, `csv-points-mrc-grid` and `mrc-unpadded-xy-points`
read centre tables on MRC grids, and `csv-box-rows-tiff-grid` reads one table over many images with a name
column.

- **The file.** Headerless text, one row per particle: four numbers `x y width height`, separated by tabs or
  spaces. `x, y` is the corner of the box the picker (EMAN `boxer`, `e2boxer`) put around the particle, in
  pixels of the micrograph, with the smaller x and y; the box covers `[x, x + width) x [y, y + height)`. Blank
  lines, CRLF line ends and a BOM are accepted; a file with no row is an all-background plane. The particle's
  number is its row's place among the rows (the line number, in a file without blank lines).
- **URLs: two, in this order.** The `.box`, then the micrograph it belongs to, normally the URL of the raw the
  label pairs with. Of the micrograph only the first IFD is read (one 1 MiB range block), for the height and
  width of its first page; no pixel is decoded. A second url that does not start as a TIFF, or a first one that
  does, raises and says which goes where. No globs: one micrograph per binding entry.
- **`y_axis` (required): `up` or `down`.** Columns are `x`. Rows are counted against the TIFF as stored, i.e. as
  `tifffile` and `tiff-zip-member-box-i90` return it: `down` is `row = y`; `up` is `row = ny - 1 - y`, y counted
  from the last stored row (EMAN's bottom-left origin). **The file does not say which, and a wrong choice still
  gives a label that passes every shape check**, mirrored top to bottom. So the binding must decide it on the
  pixels and say how: read the label both ways and average the raw around the centres (see the example); the
  right way shows the particle, the other is flat. Nothing else is tried: x is never mirrored and x and y are
  never exchanged (a box file made on a rotated copy of the image needs that copy as the second url).
- **`mark` (required): `centre` or `box`.**
  - `centre`: the particle is the pixel that holds its box centre, column `floor(x + width / 2)` and row
    `floor(y + height / 2)` before the flip. With **`radius`** `N` (1..2048, default 0) it is every pixel whose
    distance to that pixel is `<= N`, cut at the image edge. A radius is the size of a marker the binding
    chooses so the points survive downsampling and can be seen, **not the particle's extent**.
  - `box`: every pixel the box touches. The box is the picker's window, usually much wider than the particle,
    **not its outline**.

  Where marks overlap (discs of close particles, boxes of neighbours) a pixel goes to the particle whose centre
  pixel is nearest, the lower number on a tie, so overlapping boxes are split along the line midway between
  their centres and every particle keeps the pixels around its own centre.
- **`clip` (optional, default false).** A box that reaches past the micrograph's edge raises at open, the error
  listing the boxes, the span of the file's boxes and the micrograph's size: a box off the grid is the one sign
  of a wrong micrograph (or a transposed one) the reader can see. `clip: true` keeps such boxes, cut at the
  edge, for files where particles were boxed at the border; set it only after reading the error and seeing that
  the overhang is a few boxes by less than half a box. It applies to both marks (with `centre` the mark is the
  same, the check is what changes). A box whose **centre** is off the micrograph raises either way.
- **Refused, at open** (the whole file is checked there, naming the file and the line or box): a line that is
  not four numbers, with what was found instead (a header line, three or five columns, commas; five columns
  ending in -1 / -2 are named as an EMAN helix file); a box with no width or height; two boxes with the same
  centre pixel (one particle would be lost); a box off the grid, as above; a file that is not text or is larger
  than 16 MiB; more than 65,535 boxes; a param that is missing or not one of its values, the error listing the
  values.
- **Access.** `file`: `open_array` reads the micrograph's header and the `.box` (kB) and no pixels; reads cost no
  bytes and paint only the marks their region touches, so the harness can search a whole plane for annotations.
- **dtype** `uint16`. **Voxel size** `None`: a `.box` file has none.

## Binding it

One label per micrograph, `pairs_with` its raw, `segmentation_type: instance` (each particle its own id; the
binding schema has no points or boxes type). How each param is chosen:

- `y_axis`: on the pixels, as above. It is a property of how the dataset's box files were written, so one
  measurement on a micrograph or two holds for the files written the same way.
- `mark`: `centre` when the label is to say where the particles are; `box` when the boxes themselves are wanted.
  Check how much boxes overlap before choosing `box` (in the example's dataset nearly every box overlaps a
  neighbour's).
- `radius`: 0 for bare points; a few pixels to a few tens for a visible marker. Keep it below half the distance
  of the closest pair of centres if discs should not meet.
- `clip`: only when open raises for a box at the edge and the error shows a small overhang.

## Known limits

- Whether `up` means `ny - 1 - y` or `ny - y`, and whether a corner is a pixel index or a pixel edge, cannot be
  told from particles hundreds of pixels wide; a mark may be one pixel off.
- Only the plain particle form. Helix files (`-1` / `-2` flags), EMAN2 `.json` box databases, RELION `.star`,
  crYOLO `.cbox` and tables with a header are refused or unread.
- One `.box` and one TIFF per array; no globs, no micrograph in another format or inside an archive. The grid is
  the TIFF's first page: for a multi-page stack the label is still `yx`, and smoke reports that it does not
  match a `zyx` raw. Movie frames stored on a rotated or transposed grid are not handled.
- Only what the file lists is in the label. Particles the picker left out are background, so 0 means "not
  boxed", not "no particle".
- Ids are numbers within one file; they are not unique across micrographs.

## Example

`examples/empiar-10010-brome-mosaic-virus-particle-coordinates.yaml`: the summed micrograph
`20130109_10497/FinalImage.tif` of EMPIAR-10010 (4096 rows x 3072 columns, uint16, one page, uncompressed;
`tiff-zip-member-box-i90`) and `box_files/20130109_10497.box` (73 particles of brome mosaic virus), with
`y_axis: up`, `mark: centre`, `radius: 12`.

How `up` was decided: the raw was binned 8x, z-scored and averaged in a window around every centre, with the
label read both ways through this snippet (`mark: centre`). "Core" is the mean within 120 px of the centre,
"fringe" the mean at 120-220 px.

| micrograph | y_axis | particles | core | fringe | core - fringe |
|---|---|---|---|---|---|
| `20130109_10497` | up | 73 | -0.23 | +0.22 | -0.45 |
| `20130109_10497` | down | 73 | +0.07 | +0.04 | +0.03 |
| `20130110_10860` | up | 75 | +0.01 | +0.36 | -0.35 |
| `20130110_10860` | down | 75 | +0.24 | +0.25 | -0.01 |

`up` shows a dark particle inside a bright fringe on both micrographs (the radial profile turns from dark to
bright at about 125 px, a particle about 250-280 px across: 28 nm at the record's 0.099 nm per pixel); `down`
is flat. Laid over the 8x binned micrograph, circles of 140 px around the `up` centres sit on the dark discs
and those around the `down` centres do not. The dark disc of the full-resolution average lies within 3 px of
the centre pixel on both micrographs, so the centre is `x + width / 2, y + height / 2` and the corner is the
box's, as read. x mirrored was measured too (on `20130109_10497`, before the snippet was written) and is flat.

The whole dataset's box files were read while testing, to see that the rules above fit them: 425 files, 35,142
rows (43 to 99 a file), every row four tab-separated whole numbers, every box 420 x 420, no blank line, no two
boxes of a file on one centre (the closest pair of centres is 103 px apart). The first 512 bytes of all 424
`FinalImage.tif` files were read as well, outside the snippet (which takes a 1 MiB block of each): every one
is a single-page uncompressed 16-bit TIFF 3072 wide and 4096 high; two of them were opened through the
snippet. Against that grid, 5 boxes in 2 files reach past the edge, by 7 to 43 px (`20130110_10668.box` box
58; `20130110_10860.box` boxes 14, 25, 70 and 75), their centres on the micrograph: those two micrographs open
only with `clip: true`, which is how `20130110_10860` was read for the table above. `20130113_11264.box` has
no micrograph folder. 35,070 of the 35,142 boxes overlap a neighbour's (72 of the example's 73), which is why the
example marks centres and not boxes.

Tested with `harness smoke` (raw and label 4096 x 3072, no errors; the only warning is the label dtype, which
the record gives as `unknown`; 2.1 MB fetched) and `harness crop --n 4` (4 crops made, two of them placed on an
annotation; labels written as 16-bit PNGs, a disc of one particle's id in each crop that holds a centre).
Behaviour on synthetic `.box` files and TIFFs (both `y_axis`, both marks, radius, overlap, regions against the
whole plane, clip, every refusal above, a server without Range, BigTIFF) was tested over a local range server.
The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
