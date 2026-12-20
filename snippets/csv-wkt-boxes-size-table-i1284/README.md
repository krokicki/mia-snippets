# csv-wkt-boxes-size-table-i1284

Reads the regions **one slide** has in a CSV table that holds **one row per region** for many slides, each
region a WKT `POLYGON` in the slide's full-resolution pixels, and fills them on the slide's `yx` grid. Written
for TissueNet (`fully_annotated_biopsies/annotations.csv`: 1,617 rectangles of 300 x 300 µm on 295 cervical
biopsy slides, header `annotation_id,filename,geometry,annotation_class`).

It exists because `csv-box-rows-tiff-grid`, the closest reader, wants a Python-literal corner dict per row and
takes its grid from the slide's TIFF header. Here the cell is WKT, its y axis runs upwards, and the slide's
header cannot be had cheaply: a slide is a Deflate member of a 122 GB zip whose first IFD lies behind its
level-0 tiles (byte 40,350,710 of the 55,452,012 of `S01_B0322.tif`; 1.30 of 1.74 GB in `S11_B1159.tif`), so
reading it means inflating three quarters of the member. The grid is therefore taken from the table that
states every slide's size, and **the slide is never opened**: a label costs two small tables (381 KB for
TissueNet) however large its slide is.

- **urls: two, in this order, both tables.** First the annotations, then the size table (TissueNet:
  `<subset>_metadata.csv`, header `filename,width,height,resolution,magnification,tif_cksum,tif_size`). Each is
  a plain url or a `<zip>::<member>` (a deflated member is fetched, the member only). No globs. A url named as
  a picture or an archive (`.tif`, `.svs`, `.zip`, ...) is refused before a byte of it is read, and one that
  starts as a TIFF, zip or PNG after its first block, so a slide given in a table's place costs nothing.
- **`image_name`, `name_column`.** The rows whose `name_column` cell equals `image_name`, compared exactly as
  written, are the slide's regions; the same name finds the slide's row in the size table (`size_name_column`
  where that column has another header). A name no row has is an error that lists the table's names with their
  row counts, never an empty label: a slide without regions cannot be told from a wrong name.
- **`boxes_column`.** Each cell is `POLYGON ((x y, x y, ...))`, optionally with further rings, 2D, each ring
  closed (the last vertex the first again). Only the slide's rows are parsed. A pixel belongs to the polygon
  when its **centre** is inside it (even-odd over the rings, so a ring inside the first is a hole); pixel
  (row r, column c) is the square `[c, c + 1) x [r, r + 1)`. TissueNet's rectangles of 1325.4 x 1325.4 pixels
  (or 1236.9 at 20x) therefore fill 1325 or 1326 pixels a side, depending on where their corners fall. Any
  other cell (another WKT type, `EMPTY`, Z or M coordinates, an open ring, no area) raises with its table row.
- **`origin`: `bottom-left` or `top-left`.** Where the polygons' (0, 0) is. `bottom-left`: y runs up from the
  bottom edge, row = height − y, with the height the size table states (the frame of Cytomine, whose image
  fields the size table's columns are). `top-left`: row = y. **Neither table says which, and either gives a
  label of the right shape**, so it is chosen on the pixels, and the snippet has no default. TissueNet is
  `bottom-left`, measured while this was written on six slides and two scanners (`S01_B0322`, `S01_B0263`,
  `S01_B0279`, `S01_B0332`, `S01_B0257`, `S11_B1159`; "stained" is max − min of R, G, B over 40 at 1/16 or
  1/32 scale):

  | reading | mean stained fraction in the 28 regions | regions under 0.2 |
  |---|---|---|
  | y up (`bottom-left`) | 0.75 | 0 of 28 |
  | y down (`top-left`) | 0.21 | 19 of 28 |

  Exchanging x and y, or flipping x, does no better than y down (0.13 and 0.25 on the five S01 slides). On a
  slide whose tissue lies about its middle row the two readings are close (`S01_B0322`, the example: 4 of 5
  regions on tissue with y down, 5 of 5 with y up), so one slide does not settle it.
- **`shape`.** `[height, width]` of the array where the slide's file is larger than the size table states;
  left out, the array has the table's size. TissueNet's 115 `S01` slides have the table's size. Its 180 `S11`
  slides do not: the table says 271950 x 294038 (width x height) for each, and the TIFF of `S11_B1159` is
  272128 x 294144, both sides rounded up to a multiple of 256 with white. For them `shape` is the paired
  raw's `[y, x]`; the polygons keep the table's frame (row = the table's height − y) at the grid's top left.
  A `shape` smaller than the table's size raises with that size. See the limits for what is not known here.
- **`boxes: instance`** (`uint32`): each polygon is filled with its 1-based number among the slide's rows, in
  table order (a slide's rows need not be adjacent: TissueNet's 295 slides come in 344 runs).
  **`boxes: semantic`** (`uint8`): each is filled with the 1-based position of its `class_column` cell in
  `classes`, which lists every value of the column as the table writes it, in class id order. Ids start at 1
  because 0 is background: TissueNet's `annotation_class` 0..3, where 0 is a real class (625 rows), gives ids
  1..4. Without `classes`, or with a row whose class is not listed, the error gives the column's values with
  their row counts, over the table and for this slide. `class_column` and `classes` are refused with
  `instance`.
- **Edges and overlap.** A polygon is cut off at the grid's edges; one that lies wholly outside the grid
  raises with its row, as the sign of a wrong name, size table or origin. Background is 0. Polygons are
  painted largest first (by the area of the first ring), so where two overlap the smaller is on top and, of
  equal ones, the later row. In TissueNet 160 pairs of squares overlap, one pair with different classes.
- **`delimiter`** (default `,`, for both tables), **`count`** (the number of rows the slide must have, so a
  changed table fails at open instead of renumbering the ids), **`width_column`**, **`height_column`**
  (defaults `width`, `height`; cells must be whole positive numbers). A header that lacks a named column is
  listed in the error. Tables are UTF-8 (a BOM is dropped), parsed with Python's `csv`; every row must have
  the header's number of cells.
- **Access** `chunk`: both tables are read whole at open, and a read paints only the polygons its region
  touches, within that region, and costs no bytes. **Voxel size** `None`: neither table states a unit
  (TissueNet's `resolution` column is µm per pixel only by the challenge's description), and the pixel size
  is the raw reader's to report.
- **No param needs `harness describe`**: every needed one that is missing or does not fit raises with what
  the tables offer (headers, names with row counts, class values with row counts, the stated size).

## Known limits

- **The labels are squares, not outlines**, and they are sparse: where a pathologist graded a 300 µm field,
  about 1% of a slide. Background means "no square", not "benign". Whether a binding may call them
  `semantic` or `instance` is a human's decision (see the example's `reasons`).
- **`origin` is not checked by anything but the pixels.** A wrong one gives a label of the right shape whose
  squares lie mirrored about the slide's middle row.
- **Padded slides (`shape`).** That the picture sits at the top left of the larger TIFF is an assumption: the
  padding of `S11_B1159` is white like the glass around it, so it could not be seen on which side it is, and
  the regions of that one slide lie on tissue either way (0.75 mean stained fraction with the table's height,
  0.67 with the TIFF's; the difference is 106 rows, 8% of a square). A binding of an `S11` slide should say
  so, or settle it on a slide whose tissue reaches a padded edge.
- The size table is trusted for the grid. A label whose shape is not its raw's is refused by the harness at
  smoke, which is the check that the table's size is the file's.
- One slide per array; every slide is its own raw and label pair, each label opening both tables again (from
  the cache after the first).
- Only `POLYGON`. `MULTIPOLYGON`, points and lines raise. A polygon thinner than a pixel may cover no pixel
  centre and then leaves no pixel, silently; so does one lying wholly under smaller ones.
- A read loops over the edges of each polygon it touches: fine for rectangles and outlines of some thousand
  vertices, slow for much larger ones.
- A cell longer than Python's `csv` field limit (131,072 characters) raises.

## Example

`examples/data-gouv-tissuenet-cervical-biopsy-wsi.yaml`: the record's sample slide `images/S01_B0322.tif`
(13568 x 67456 x 3, the smallest annotated slide) as the raw through `tiff-zip-member-box-i733`, and its five
class-0 squares as a semantic label (ids 0 and 1; 8,784,750 labelled pixels, five squares of 1326 x 1325).
Checked on the pixels: at 1/16 scale 90.5% of the pixels under the label are stained tissue, against 6.3%
elsewhere. The rasteriser was compared with a brute-force point-in-polygon test of every pixel centre on 582
random polygons (convex, self-intersecting, with holes, with vertices on pixel corners and centres, partly
off the grid, both origins), and region reads (steps, single rows) with the whole plane. The example
binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit that adds
it); a binding written by the worker names a commit that contains the snippet.
