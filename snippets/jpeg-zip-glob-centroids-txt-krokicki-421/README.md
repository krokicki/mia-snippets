# jpeg-zip-glob-centroids-txt-krokicki-421

A **label only**: the point annotations of JPEG images in a zip, where every image has its own small text table
beside it, painted on the image grid. The images themselves are read by `jpeg-zip-glob`; this snippet gives the
same urls and glob the same planes in the same order, so its array pairs with that raw. Written for the stomata
centroids of Zenodo 18567387 (`<stem>.jpg` and `<stem>Lcentroids.txt`), whose tables come in two variants; the
nearest snippet, `jpeg-zip-glob-points-csv`, wants one CSV for all images with named columns.

- **URLs.** Each url names one zip that holds images and tables: a plain `<zip url>`, or `<outer zip url>::<inner
  zip member>` for a zip nested in another; an outer member glob is expanded with `io.expand`. Several urls are
  concatenated in binding order. This is what `jpeg-zip-glob` takes.
- **`glob`** (needed) chooses the annotated images inside each zip: an `fnmatch` pattern over member names (`*`
  also crosses `/`), matches sorted by member name, one z plane each. Give it the value of the raw the label pairs
  with. It is not marked `required` so that the snippet can answer a missing one itself: that error, and the one
  for a pattern that matches nothing, list what the zip holds as `'<folder>/*.<extension>' (count)`.
- **Tables.** The table of `<folder>/<stem>.jpg` is `<folder>/<stem><suffix>`, `<stem>` being the image's name
  without its last extension (`tzn2.0.jpg` - `tzn2.0Lcentroids.txt`). Every image the glob matches must have
  one. If some have none, open fails and names them, and lists the members of their folders that end in the
  suffix. That is how the deposit's marker images are kept out: `tzn1L.jpg` beside `tzn1.jpg` has no
  `tzn1LLcentroids.txt`, so a glob that matches it is refused, and the planes stay those of the raw. Narrow the
  glob in the label and the raw alike (`*[0-9].jpg`, `*10x.jpg`).
- **`suffix`** (optional, default `Lcentroids.txt`) is the ending of the tables' names, for a deposit that names
  them otherwise. Read it off the zip's listing (`harness list <zip url>`) or off the error above.
- **Table variants.** One point per line, tab-separated, UTF-8 (a BOM is accepted), LF or CRLF, blank lines
  skipped. The first line decides:
  - *a header line* (a cell that is not a number): an ImageJ Results table. It must name the columns `X` and `Y`
    once each; other named columns are ignored. When its first column has no name (` <tab>X<tab>Y`, as ImageJ
    saves the row numbers) that column must count the rows from 1, since the ids are those numbers.
  - *no header line*: exactly two columns, x then y.
- **Coordinates.** x is the column and y the row of the image as libjpeg decodes it, in pixels. A point marks the
  pixel `(floor(y), floor(x))`: ImageJ's centroids put pixel k between k and k+1 (a one-pixel dot at column 409
  has X = 409.5), and a whole number is used as a 0-based index. EXIF orientation is not applied (nor is it by
  `jpeg-zip-glob`).
- **The array.** `zyx` `uint16`, `yx` when the glob matches one image (as `jpeg-zip-glob` drops z). The grid is
  the size in the first image's frame header; no image is decoded. A point's pixel holds the point's 1-based
  number in its table, so ids restart in every plane; 0 is background. A table with a header and no rows, or an
  empty one, is an empty plane.
- **`radius`** (optional, default 0) paints each point as a disc instead of one pixel: the pixels whose centre is
  at most `radius` pixels from the point's pixel, cut at the image's edge. Where discs overlap a pixel takes the
  nearest point (the earlier row of two equally near). The tables say where an object is, not how large: the
  disc is a marker. Choose it smaller than the object, from the record's pixel size and the object's size or
  from a crop, and say why in the binding.
- **Checked at open:** the params, that the glob matches, that every image has a table. **Checked when a plane is
  read:** that image's frame header has the first image's size (else the error names both and says to narrow
  the glob); its table's form; every row has the first line's number of columns and two finite numbers; a
  numbered table counts from 1; every point is inside the image; at most 65,535 points. Errors name the member
  and the line.
- **Access.** `plane`. `open_array` reads each zip's directory and the first image's bytes up to its frame
  header. A plane costs its table (a few kB) and its image's bytes up to the frame header; the last plane painted
  is kept. The zip is read by range through `io.open` (1 MiB blocks); one that cannot be (a deflated inner zip,
  a server without Range) is staged whole with `io.fetch`.
- **Voxel size.** `None`: neither a JPEG nor these tables state one.

No param needs `harness describe`: `glob` is the raw's, `suffix` is read off the member names, `radius` is the
binding's choice of marker.

## Known limits

- A label only; it decodes no image. All images of one array must have one size, as for the raw: bind one array
  per size.
- A headerless table is read as x then y. A file with y first cannot be told apart unless a point then falls
  outside the image, which raises.
- Whole-number coordinates are taken as 0-based; if the authors counted from 1 the markers sit one pixel right
  and below.
- A plane is painted whole (one `uint16` image and a distance buffer of that size) for any region of it.
- Tables are read when their plane is read, so a malformed table is found then, not at open.
- Instance ids only (a table has no class column); `radius` at most 255.

## Example

`examples/zenodo-18567387-stomata-centroids-three-species.yaml`: brightfield images of leaf epidermis of three
species in one 114 MB zip at Zenodo, 69 RGB JPEGs with a centroid table each, 33 of them also with a marker
image `<stem>L.jpg`. Tradescantia and Callisia tables are ImageJ Results tables (292 to 677 points per image),
Ctenanthe tables two headerless columns of whole numbers (36 to 90 points). Seven raws (`jpeg-zip-glob`) and
seven labels, because of what the files hold:

- three image sizes: Ctenanthe 1920x2560, the others 1038x1388, and `natural/tzn5.jpg` 1034x1336;
- `Light (Ctenanthe)/4h/cala4h3.310x.jpg` is a byte copy of `24h/cala24h3.310x.jpg` and its table belongs to
  another image, so it is bound neither as raw nor as label (68 of 69 images are).

All 68 tables were read through the snippet on the real zip (18,055 points, all inside their images, ids 1..n in
every plane); the headed tables were compared with the marker images they were measured from (centroids equal to
0.000 pixel), and every image was tested against its own and every other table. Discs of radius 12 (Ctenanthe,
stomata about 90 pixels across) and 4 (the others, 10 to 15 pixels across); no two discs touch. The binding's
`reasons` give the measurements. Smoke from an empty cache: `ok`, 19.8 MB fetched, and the expected warning that
`uint16` is not the record's `unknown` dtype. The example binding's `snippets_commit` is the commit before this
snippet's own (a binding can't name the commit that adds it); a binding written by the worker names a commit
that contains the snippet.
