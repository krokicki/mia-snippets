# csv-xy-list-cells-tiff-glob-i683

A **label only**. It draws objects that one text table keeps as lists of (x, y) pairs **inside its cells**, on
the grid of a set of single-image TIFFs, one image per z plane.

## What it reads

- **The table** (the one url): delimiter-separated text with a header row, `;` by default, as pandas writes a
  DataFrame whose cells are Python lists. One column names the image a row belongs to, as a file name. Another
  holds coordinates as text in Python's notation:

  ```
  image_url;point;polygon
  IMG_01457.png;(627, 319);[(720, 288), (725, 294), (731, 300), ...]
  ```

  A cell is `(x, y)` or `[(x, y), (x, y), ...]` (`[]` is an empty list; a trailing comma is allowed), the numbers
  written plainly (`720`, `288.16`, `-2`, `1e2`). **The cells are parsed as text by a fixed grammar and never
  evaluated**; anything else in a cell of the chosen column raises with the line number.
- **The images** (`params.images`): the TIFFs the rows are about, zip members or plain files, globs included.
  They give the planes and the grid; no pixel of them is decoded. The planes are the urls in binding order, each
  glob's matches sorted by name, which is the order of a TIFF reader given the same members.

A row belongs to the image whose file name is the row's, **folders and extension aside**: `IMG_01457.png` is the
row of `TIFF/IMG_01457.tif`. Rows need not be grouped by image.

Coordinates are pixels of the row's image: x to the right, y **down**, (0, 0) the top left corner of the top
left pixel, so pixel (row r, column c) covers x in [c, c + 1) and y in [r, r + 1).

`params.draw` says what a cell is:

- **`polygons`**: each row is one object and its cell the object's outline. The outline is closed and filled: a
  pixel is the object's when its centre (c + 0.5, r + 0.5) lies inside, by the nonzero winding rule. A pixel
  holds the 1-based number of its row among the rows of its image, in table order.
- **`points`**: each pair of a cell is one object and marks the one pixel it lies in. A pixel holds the 1-based
  number of its point among the points of its image, in table order (row after row, and within a cell in the
  cell's order).

The array is `zyx` (`yx` for a single image), `uint16`, 0 where there is no object. The ids restart in every
plane. `voxel_size_nm` is None: the table states no pixel size.

`open_array` reads the table whole (annotation text, no pixel data) and the first image's TIFF header, which
gives the grid. `read` draws only the objects that reach into the region it is asked for. The first time a plane
is read, its image's header is read to check that the image has the grid's size.

## What happens when rows and images do not match

- **An image no row names** raises at open and lists the images (`no_rows: error`, the default). A table with
  one row per object cannot tell an image without objects from an image nobody annotated. With `no_rows: empty`
  the plane is all 0.
- **A row whose image is not among `params.images`** raises at open and lists the names (`no_image: error`, the
  default). With `no_image: skip` such rows are left out. A table of which no row names any image always raises,
  with the names on both sides, since that is a join that failed and not a table that covers more.
- Two images with one name without folders and extension raise: the join would be ambiguous.
- An image whose size differs from the first image's raises when its plane is read.

## What is drawn and what is not

- **Polygons may leave the image.** Vertices outside it are kept and the part of the outline inside is drawn.
  An outline whose bounding box does not reach into the image at all raises, as coordinates that are not pixels
  of the image would.
- **A polygon needs at least 3 distinct points enclosing an area**; otherwise it raises. A cell written as a
  closed ring (last point = first) is the same outline.
- **Overlapping polygons.** A pixel holds one id. The larger outline (by enclosed area) is drawn first, so a
  smaller one lying in a larger one stays whole and the larger keeps what is left; of two equal ones the later
  row is on top. An object can therefore be smaller in the label than its outline, and one that is wholly covered
  has no pixel.
- **Points must lie in the image** (0 <= x < width, 0 <= y < height), else it raises. Of two points in one
  pixel the first keeps it.
- A thin outline that contains no pixel centre marks no pixel; this is not an error.
- More than 65,535 objects on one image raise (uint16).

## Choosing params

No param needs `harness describe`'s format parsers. Leave a param out and `harness smoke` returns the snippet's
error with what the table offers.

- **`images`** (required): the members the raw array reads, as glob urls. For a raw bound as `urls: [<zip>]`
  with `params.glob: TIFF/IMG_*.tif`, give `[<zip>::TIFF/IMG_*.tif]`. Then check in `harness smoke` that label and
  raw have one shape; the label's planes are sorted by member name, so a raw reader with another order (a custom
  key) does not pair.
- **`image_column`**, **`column`**: leave them out to get the columns listed, each with what it holds, e.g.

  ```
  ... has 8909 rows and 3 columns separated by ';' (params.delimiter); its columns hold 'image_url': no (x, y)
  pairs, e.g. 'IMG_01457.png'; 'point': (x, y) pairs, 1 per cell; 'polygon': (x, y) pairs, 4 to 221 per cell
  ```

  `image_column` is the one with the file names, `column` the one to draw.
- **`draw`**: `polygons` or `points`, from what the dataset's documentation says the column holds. The snippet
  cannot tell them apart: a column of several clicks per cell drawn as `polygons`, or outlines drawn as `points`
  (which marks their vertices), opens without error and is wrong.
- **`delimiter`**: only when the table is not `;`-separated. With the wrong delimiter the table has one column,
  which the listing above shows.
- **`no_rows: empty`**: only when the table is known to cover every image, so that no row means no object.
- **`no_image: skip`**: only when the table is known to cover images that are not part of the array.

## Known limits

- The table is read whole and held in memory at open (a few MB here). A table of another layout (one row per
  vertex, one file per image) is for another snippet (`tiff-rows-csv-contours`, `csv-outline-lines-zip-glob-i503`).
- The grid comes from the first page of the first TIFF. A deflated zip member is fetched whole for its header
  (0.8 MB each here), a stored one or a plain file by range. Reading a plane costs its image's header once, so
  reading every plane of a label costs every deflated image; the raw reader reads the same members and the cache
  serves both.
- Images of differing sizes are not supported (it raises at `read`); a canvas reader's centred images would not
  be on the coordinates' grid.
- Polygons with holes, and several outlines in one cell, cannot be written in this cell syntax and are not read.
- Whether y counts down from the top row is not stated by a table; it is an assumption of this snippet that has
  to be checked on each dataset's images (see below for the one it was tested on).
- Sub-pixel placement follows the convention above (integer coordinates are pixel corners). A table that means
  pixel centres by its integers is drawn half a pixel towards the top left.

## Tested on

`figshare-c-5185004-aachen-heerlen-steel-ma-sem`: 1,705 SEM images (768 x 1024, deflated members of `TIFF.zip`)
and two `;`-separated tables.

- **Polygon table** (8,909 rows, column `polygon`, `draw: polygons`): its rows name exactly the 1,705 images of
  the zip, in 43 places not grouped by image. Every plane was drawn: 8,908 of the 8,909 rows mark pixels. The one
  that does not, the row with id 8 of `IMG_00347`, has the same outline as the next row, which is drawn over it.
  95 outlines have vertices up to 2 pixels left of the image (x = -2) and 2 reach y = 768; 31 have non-integer
  vertices. 877 pairs of outlines of one image overlap, on 499 planes: 346 only touch (IoU below 0.01), 165 have
  an IoU above 0.5. The table has one outline per agreed point of interest, and where two points lie on one island
  both rows outline it; the smaller is then drawn whole and the larger keeps a rim.
- **y is down.** On 7 planes spread through the set, the image is brighter inside the label than outside by 7.7
  to 32.8 grey levels on every plane (the islands are the bright raised regions); with the label flipped in y the
  difference is -2.0 to 0.4, flipped in x -0.1 to 9.4, in both -7.0 to 2.9. An overlay of the outlines on
  `IMG_02110` follows the islands' edges. Independently of the images, 8,906 of the 8,909 points of the table's
  `point` column lie inside a polygon drawn from the same table.
- **Point table** (1,768 rows, one per image, columns `A`, `B`, `C`, `doubleAgreement`, `tripleAgreement`,
  `draw: points`): 63 rows name images that are not in the zip, so it needs `no_image: skip`; without it the error
  lists them. `doubleAgreement` gives 8,909 points, on every plane the same pixels as the polygon table's `point`
  column.
- A region read equals the same slice of the whole plane (boxes, steps, negative steps, single rows, empty
  ranges, z ranges).
- `harness smoke` on the example binding: `ok`, raw and both labels `[1705, 768, 1024]`, warnings only that the
  labels' dtype uint16 is not the record's `unknown`. Opening the polygon label alone fetches 4.9 MB (the table,
  the zip's directory and the first image).
