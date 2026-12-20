# via-csv-polylines-circles-zip-images-i1610

Reads **one VIA (VGG Image Annotator) CSV export that covers many images** as one label array on the images of
the same zip: one image per z plane (`zyx`, `uint16`), each plane on its image's own grid, the regions of that
image filled in. It reads labels only; the images are bound with an image reader that takes the same glob, such
as `jpeg-png-zip-rgb-glob`.

`via-csv-boxes-png-grid` reads `rect` regions of one CSV per image; `via-json-polygons` and
`via-json-polygon-zip` read VIA's JSON. None reads `polyline` or `circle` regions, or a CSV for all images.

- **URL.** One: the zip that holds the images and the table (a plain `<zip url>`). It is the raw array's url, so
  one zip is one download for both arrays. The CSV is not a url: it goes in `table`.
- **Planes** (`glob`, `count`). The members that `glob` matches (`fnmatch`, `*` also crosses `/`), **sorted by
  member name as strings**, one per z plane: the rule of `jpeg-png-zip-rgb-glob` and the other zip glob
  readers, so the same glob on both arrays gives the same files in the same order. `count`, if given, is the
  number of planes the array must have. z is there for one image too.
- **The table** (`table`): a member of the zip, UTF-8, comma separated, with a header that names `filename`,
  `region_shape_attributes` and `region_attributes`, each once. Other columns are not read (`file_size`,
  `file_attributes`, `region_count`, `region_id`, or the unnamed row index a pandas export puts first). A
  leading `#` on the header (`#filename`, VIA 1) and CRLF line ends are accepted. One row is one region.
- **Which image a row belongs to.** The image whose file name has the **stem** of the row's `filename` (the
  name without folders and without its last extension): `CC036_H0_01.tif` belongs to `.../CC036_H0_01.jpg`.
  Stems are compared as written. Two images of the array with one stem raise.
  - A row whose file is not among the array's images is left out, so a table may cover more folders than one
    array; a table none of whose rows names an image of the array raises, with names from both sides.
  - An image that no row names raises, with the images' names, unless `unlisted: background` makes each a
    plane without a region. A row with empty `region_shape_attributes` (`{}`) is VIA's own statement of an
    image without regions and needs no param.
- **Regions.** `region_shape_attributes` is a JSON object, coordinates in image pixels:
  - `circle` (`cx`, `cy`, `r`): the disc, rim included.
  - `polygon` (`all_points_x`, `all_points_y`, at least 3 points): the closed outline, the last point joined to
    the first.
  - `polyline` (the same keys): an open path in VIA, so **`polyline` must say what it encloses**:
    - `fill`: the closed outline, as for a polygon. For annotators who traced whole outlines with the
      polyline tool.
    - `fill_with_head_disc`: that outline **and the disc about the path's first point through its second**.
      For a protocol in which the first point marks the centre of an object's head, the second a point on the
      head's rim, and the others the boundary of its tail (the example). Joined end to start, such a path runs
      through the head's centre and leaves out half of the head; the disc is the head.
  - Any other shape (`rect`, `ellipse`, `point`) raises with the shapes found and their counts.
- **Filling.** A pixel is painted when its centre `(column + 0.5, row + 0.5)` is inside, as in the other VIA
  readers. An outline encloses every point it winds around (the non-zero rule, which VIA's own canvas uses):
  a loop the path makes where it crosses itself is filled, not left as a hole.
- **Values** (`ids`, `class_key`, `classes`). 0 is background.
  - `ids: instance` (default): a region's 1-based number among the rows of its image, in table order. Ids
    restart in every plane.
  - `ids: class`: the 1-based position in `classes` of the text value of the region attribute `class_key`. A
    region whose value is not listed raises, so no class is dropped unseen.
  - Where regions overlap, the one that covers fewer pixels is on top; of two of one size, the later row. An
    overlapped pixel carries one value, and the other region's claim to it is lost.
- **The grid** is the plane's image: its height and width are read from the JPEG frame header or the PNG
  `IHDR`, told apart by the first bytes. The start of the member is inflated; no pixel is decoded. Every image
  must have the first image's size; another size raises at `read`, naming the file.
- **Regions beyond the image** (`overhang`, default 0). Open measures how far each region reaches past the
  image's edges and fails when one passes `overhang`, saying how many do, which is the furthest, and the value
  that would admit them. Within `overhang` a region is cut at the edge. A circle or a head disc of an object
  cut by the edge reaches past it by up to its radius; a region far outside is the sign of a table drawn on
  another grid. Nothing else can show that the table's coordinates are this grid's, so look at an overlay.
- **Access.** `plane`. `open_array` reads the zip's directory, the whole table (checked there: shapes, numbers,
  classes, overhang) and the first image's header. `read` reads the header of each plane's image, which lies
  in the block the image's reader fetches for the same plane, and keeps the last plane painted.
- **dtype** `uint16`. **Voxel size** `None`: a VIA CSV has none.

## Choosing params

Every param is chosen from the snippet's own errors and the dataset's documents; nothing needs `harness
describe`.

- `glob`, `count`: copied from the raw array. Without `glob` the error lists the zip's folders of image
  members with their file counts.
- `table`: without it the error lists the zip's `.csv` members. A CSV that is not a VIA export fails with its
  columns and the first row's values.
- `polyline`: without it, where there are polylines, the error says how many, how many end where they start,
  how large the gap between the two ends is against the path's extent, and how far apart the first two points
  are. Those numbers do not decide it: read how the dataset was annotated, and lay regions over images.
- `ids: class`: without `class_key` the error lists the region attributes with their values and counts;
  without `classes`, the values of that key with their counts. Order `classes` as the record's classes.
- `overhang`: the error names the value; set it only after seeing that the regions that leave the image are
  objects at its edge.
- `unlisted`: only where the error lists images without rows, after looking at them.

## Known limits

- One table and one zip per array; the images and the table are members of the same zip. A VIA JSON project,
  a CSV per image, or images outside the zip are not read.
- `rect`, `ellipse` and `point` regions raise. A table that mixes them with outlines cannot be bound.
- A polyline is always filled; there is no reading of it as a line (a trace of a fibre, say).
- The head disc is taken from the first two points of every polyline alike. A path that does not follow the
  protocol gets a disc all the same; the overhang check and an overlay are the only guards.
- Overlapping regions lose pixels to the smaller one. An id can vanish from a plane if a region is covered
  entirely, and a region that holds no pixel centre paints nothing; neither raises.
- Rows of files outside the array are left out without a count in the output; a typo in a glob that still
  matches some of the table's images gives a smaller array, which `count` catches.
- An image's size is checked against the first image's at `read`, plane by plane, not at open: reading 1037
  headers at open would fetch most of the zip.
- EXIF orientation is ignored, as the image readers ignore it: the grid is the stored one.
- PNG headers, `polygon` regions, `{}` rows, `unlisted`, rows left out, a JPEG whose frame header lies beyond
  64 KiB of metadata and a `#filename` header were exercised on synthetic zips only; the example has JPEGs,
  polylines and circles.

## Example

`examples/zenodo-6395303-comet-assay-annotations.yaml`: Zenodo 6395303, `deep_comet_annotation(VGG).zip` (71.3
MB), 1037 comet assay photographs (SYBR Gold, RGB JPEG, 2048x2880) in `TEST_DATA/images_jpg` (200) and
`TRAIN_DATA/images_jpg` (837), and one VIA export for all of them, `via_export_csv_191129_drop_duplicates.csv`:
8271 rows, 6332 polylines and 1939 circles, 1 to 31 per image, each with `head_status` Non-Ghost (5787) or Ghost
(2484). The table names `.tif` originals; their 1037 stems are exactly those of the `.jpg` members.

The record's description says how the regions were drawn: intact heads without a tail with the circle tool;
comets with a tail with the polyline tool, "the first dot was marked at the center of a comet head, and the
second dot was marked at the bottom of the comet head ... dots were marked along the boundary of the comet tail
counterclockwise from the second dot", and "each dotted contour was filled up to give mask images". Hence
`polyline: fill_with_head_disc`. The table agrees: the second point lies below the first (within 30 degrees) in
6269 of the 6332 polylines, at a distance of 41 px at the median for Non-Ghost comets, whose tail-less
neighbours have circles of r 28 to 68, and 13 px for Ghost comets, whose heads are small.

`overhang: 51`: 46 regions leave the image, 16 circles and 30 head discs, the furthest by 50.01 px, all comets
at the image's edge. No polyline point lies more than 1 px outside, and the points span x 0 to 2880 and y -1 to
2048, the edges of the JPEG grid.

Checked on the data:

- `harness smoke`: raw `(1037, 3, 2048, 2880)`, label `(1037, 2048, 2880)`, 2.1 MB fetched. `harness crop --n
  4`: 4 crops made, none rejected as unlabelled, 5.2 MB fetched.
- All 1037 planes were read through the snippet from a downloaded copy of the zip and compared with a second
  rasteriser written apart from it (the winding number of every pixel centre, edge by edge, and the disc
  inequality): no pixel differs, with `fill_with_head_disc` on every plane, and with `fill` and with `ids:
  class` on every seventh.
- Every region paints pixels and keeps some: no id is missing from its plane. 254 planes have overlapping
  regions, 2.27 million of 171.9 million labelled pixels (1.3%).
- The planes of `CC036_H0_01`, `seq0735`, `seq0783`, `seq1118` and `CN003_ACD_H0_32` were laid over their
  photographs: the discs sit on the heads and the outlines on the tails. With `polyline: fill` the half of
  each head away from the tail is left out.

The photographs carry their signal in the green sample (means of about 0.5, 36 and 0.6 for R, G, B on
`CC036_H0_01`); the raw array, bound as the issue's draft has it, exposes all three as c.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
