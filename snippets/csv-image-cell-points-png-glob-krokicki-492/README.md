# csv-image-cell-points-png-glob-krokicki-492

A **label only**: the points that one `;`-separated table gives for a whole set of PNG images, marked on the
images' grid with one image per z plane. Written for the BBBC031 ground truth
(`BBBC031_v1_DatasetGroundTruth.csv`, the parameters of every simulated cell of 216 images, as the customised
SIMCEP simulator wrote them). The catalog's other point readers take another table: `x,y` only
(`png-mask-csv-points-tiff-grid`), a CSV inside the images' zip with `imageName, objectType, xCoord, yCoord`
(`jpeg-zip-glob-points-csv`), one table per TIFF stack (`csv-image-points-tiff-stack-krokicki-15`).

- **URLs.** The first url is the table: a plain URL or a zip member (a glob that matches exactly one file is
  taken too). Every url after it names the PNG images the table annotates: a glob (`<zip url>::<glob>` over a
  zip's members, `<dir url>/::<glob>` over an HTTP directory index) or the files one by one. Give the label the
  image urls of the raw it pairs with.
- **Planes.** One per image, in the order of the urls; a glob's files are sorted by name, as `io.expand` gives
  them. That is the order of the catalog's PNG readers for a glob whose files all end alike (`png-yolo-zip-glob`
  sorts by the name without its extension, which differs only where one file's name is another's plus a dotted
  suffix: `a.png`, `a.b.png`). With one image the array is `yx`, as those readers give one image; with more,
  `zyx`.
- **The table.** UTF-8 text (a BOM is accepted), fields separated by `;`, lines ending LF or CRLF, blank lines
  ignored. The first line is the header and must name `ImageName`, `LocationX` and `LocationY` once each, in any
  place; other columns are kept only as candidates for `value`. Every row has the header's number of fields.
- **Which rows go on which plane.** A row belongs to the image whose file name (without folders) starts with the
  row's `ImageName`, followed by `_`, `.` or nothing: `ProcessPlateSparse_wA01_s01_z1_t1` belongs to
  `ProcessPlateSparse_wA01_s01_z1_t1_CELLMASK.png`. When several `ImageName` values fit a file, the longest is
  taken. The pairing must be complete both ways, or open fails and lists what is left over: every image has
  rows, every `ImageName` of the table has an image among the urls, and no two images share one.
- **Positions.** `LocationX` is the pixel column and `LocationY` the pixel row, whole numbers **counted from 1**:
  a point is pixel (row `LocationY - 1`, column `LocationX - 1`) of the decoded PNG. A value that is not a whole
  number (`784` and `784.0` are), or outside `1..width` / `1..height`, makes open fail and names the line;
  nothing is rounded or clipped. How this was taken from the files is under "Checked on BBBC031" below.
- **Values.** `value` names the column a point's pixel holds; every other pixel is 0. The column must hold a
  whole number from 1 in every row. Without `value`, or with a column that does not fit, open fails and lists the
  columns that do, with their ranges, so the choice needs no other tool:

  ```
  params.value must name the column whose value marks a point, got None; in <table url> the columns holding a
  whole number from 1 in every row are: CellIdx (1..40, 40 distinct values); ProcessID (1..7, 7 distinct values)
  (not usable, with fractions, zeros or text: ColorParamsR, ColorParamsG, ColorParamsB, ShapeParams,
  PositionOnRegressionPlaneX, PositionOnRegressionPlaneY)
  ```

  In BBBC031, `CellIdx` is the cell's number in its image (1..40 in every image: instance ids that restart in
  every plane) and `ProcessID` is the simulated process the cell belongs to (1..7: a class). The table gives the
  classes numbers and no names. The array is `uint8` when the column's largest value is at most 255, `uint16` up
  to 65535, else `uint32`.
- **`radius`** (default 0). A point marks exactly its pixel. With `radius: r` every pixel whose centre is within
  `r` pixels of it is marked too (a disc `2r + 1` pixels across, cut at the image's edge); a pixel in reach of
  several points takes the nearest one's value, the earlier row's when two are equally near. Of two rows naming
  one pixel the earlier is kept. The table states a position and no size, so a disc is the binding's choice of
  mark, not the extent of a cell or nucleus.
- **Grid.** Height and width come from the first image's PNG header (24 bytes; nothing is decoded), and every
  position of the table is checked against them. The other images are not opened: a set of PNGs of differing
  size is refused by the raw's reader when it reads them, and smoke compares the label's shape with the raw's.
- **Access.** `plane`, as the raw it pairs with. `open_array` reads the whole table (871,533 B here) and the
  first image's header; a deflated zip member cannot be read by range, so that one image is staged whole (the
  raw needs it anyway). `read` paints only the box it is asked for from the rows held in memory and reads no
  bytes.
- **Voxel size.** `None`: the table is in pixels and states no size.

## Checked on BBBC031

The table and the zip were read in full (8,640 rows, 216 images of 950x950, 40 rows per image, `CellIdx` 1..40
in file order in every image, `ProcessID` 1..7):

- `LocationX` and `LocationY` are whole numbers from **1 to 950** on a 950-pixel grid: 13 rows have
  `LocationX` 950 and 13 have `LocationY` 950, which read from 0 would lie outside the image, and 15 and 16 rows
  have 1. So they are counted from 1.
- Read that way, **all 8,640 points lie inside the nucleus mask** of their image (`Masks/<ImageName>_NUCLMASK.tiff`).
  With x and y swapped, 258 do. The raw's R+G+B at the points is 153 on average against an image mean of 27
  (first 30 images).
- The masks alone do not separate "from 1" from "from 0": the 8,614 rows that stay inside the image when read
  from 0 are all in a nucleus too, and the nucleus's centroid lies on average 0.73 pixels to the right of and
  below the pixel this snippet marks (0.27 pixels up and left of the next pixel; s.d. 0.4; 7,467 nuclei away
  from others and from the edge). So the simulator draws a nucleus a fraction of a pixel after its location. The
  marked pixel is the one the table names; it is within one pixel of the drawn centre.
- No two rows of an image name the same pixel; the nearest two points of an image are 43 pixels apart.
- No point lies in a cell mask (`_CELLMASK.tiff`): those have a hole where the nucleus is (in the image looked
  at, wA04_s04, the two masks share no pixel).

## Known limits

- The column names `ImageName`, `LocationX`, `LocationY` and the separator `;` are fixed; a table with others
  needs a new snippet. Quoted fields are read as the `csv` module reads them; a quoted line break is not handled.
- The urls must name all the images the table has rows for, and no others. A part of the set (one well, say), or
  a set with images that have no cells, raises; nothing is dropped or left empty unseen.
- One grid for all images: the first image's. PNG only (the header is all that is read of it).
- The whole table is held in memory, a few numbers per row.
- Instance ids from `CellIdx` restart in every plane; nothing links a cell across images.
- A point is one pixel (or a disc of the binding's choosing), a position and not an outline. In BBBC031 the
  outlines are the mask TIFFs, which other snippets read.

## Example

`examples/bbbc031-synthetic-24-well-plate-phenotypes.yaml`: the 216 simulated RGB images as one `zcyx` raw
(`png-yolo-zip-glob`), their cell and nucleus masks (`tiff-zip-glob-rgb`), and the table's points with
`value: CellIdx` as `auto_pred-cell-points`, `zyx` `uint8` (216, 950, 950), 40 marked pixels in every plane.
`value: ProcessID` on the same urls passes smoke as well. The example's `snippets_commit` is the commit before
this snippet's own (a binding can't name the commit that adds it); a binding written by the worker names a commit
that contains the snippet.
