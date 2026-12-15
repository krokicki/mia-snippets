# labelme-json-polygons-rectangles-krokicki-539

Reads [LabelMe](https://github.com/wkentaro/labelme) JSON annotation files, one `<stem>.json` per image as the
labelme tool saves them, as label planes: each file's `shapes[]` **polygons and rectangles** are filled on the
grid the file declares (`imageHeight` x `imageWidth`), `uint16`, one file per z plane (`zyx`; `yx` for a single
file). It reads annotations only: the images beside them are bound through an image snippet
(`tiff-jpeg-voc-zip-glob` in the example).

It supersedes `labelme-json-polygons`, which filled polygons only and raised on a file with a
`shape_type: rectangle` shape. Polygons are painted exactly as that snippet paints them (same pixels, same ids,
same params); what is new is the rectangle, and errors that list what the file offers.

- **URLs.** Each URL is a plain file, a zip member `<zip url>::<member>`, a zip member glob
  `<zip url>::<pattern>` or a glob over an HTTP directory index `<dir url>/::<pattern>` (`fnmatch` syntax; `*`
  also crosses `/`). A glob is expanded with `io.expand` and its files are sorted **by stem** (the url without
  its extension, then the extension), as `tiff-jpeg-voc-zip-glob` sorts its, so `Labelled Data/*.json` pairs
  plane for plane with an image glob over the same stems (`Labelled Data/*.tif`) when the image snippet orders
  them alike. The snippet cannot check that across arrays, so the binding's `reasons` must say why the planes
  pair. Several URLs are concatenated in binding order.
- **Grid.** `imageHeight` x `imageWidth` of the file; they must be positive integers. All files of one array
  must declare the first file's size; a file that differs raises at `read` and names itself. Files of another
  size are bound as another array.
- **Shapes.** Two shape types are filled:
  - `polygon` (also a shape without `shape_type`, as old labelme versions wrote): the outline through its
    `points`, 3 or more.
  - `rectangle`: its `points` are two opposite corners, x y in image pixel coordinates, in the order the
    annotator dragged them (any corner first). The rectangle is the axis-aligned box between them, painted
    by the same rule as a polygon through its four corners.

  Any other type (`circle`, `line`, `linestrip`, `point`, `points`, `mask`) raises rather than being dropped,
  and the error names the shape, its type and the shape types of that file with their counts. So does a
  rectangle that does not have exactly two points, a polygon with fewer than 3 and a non-finite coordinate.
- **Pixels.** `points` are x, y in image pixel coordinates with pixel (row r, column c) covering
  `[c, c+1) x [r, r+1)`. A pixel belongs to a shape when its centre `(c + 0.5, r + 0.5)` is inside the closed
  outline by the even-odd rule (a centre exactly on an edge belongs to the shape on its right or below). For a
  rectangle with corners `(xa, ya)`, `(xb, yb)` that is the pixels with `min(xa, xb) <= c + 0.5 < max(xa, xb)`
  and `min(ya, yb) <= r + 0.5 < max(ya, yb)`. This is the convention of `labelme-json-polygons`,
  `imod-model-mask` and `czi-mosaic-imagej-roi`. labelme's own `shape_to_mask` draws with PIL, which also paints
  the outline pixels: its masks can differ from these by about a pixel at the boundary. Parts of a shape
  outside the grid are clipped. A shape that covers no pixel centre (a rectangle without width or height, a
  sliver) paints nothing and its id is then absent from the plane.
- **Ids** (`params`):
  - `ids: instance` (the default): each shape is filled with its 1-based number in its file's `shapes` list,
    polygons and rectangles numbered together. Ids restart in every file (plane) and follow file order, which
    need not be the order of the labels. No `classes` is needed. A shape with a `group_id` raises (the error
    lists the file's group ids): labelme uses it to join several shapes into one instance, which this mode does
    not do.
  - `ids: semantic`: each shape is filled with the 1-based position of its `label` in `classes`, which is then
    required. `group_id` is not read.
  - `classes`: every label the files use, in class id order. When given (either mode), a shape whose label is
    not listed raises and the error lists the labels of that file with their counts, so a class the record does
    not know is found rather than dropped. The record's class list may be short of the files' labels (it was
    for the example: taken from one sample file); `ids: semantic` without `classes` raises with the labels of
    the first file, and each further label is named by the file that has it. The labels are in the JSON
    files themselves (`shapes[].label`); nothing else has to be read to choose the param.
  - Background is 0.
- **Overlap.** Shapes are painted largest first (by the area of the outline; file order breaks ties), so
  where two overlap the smaller one is on top, whatever their types. An overlapped pixel carries one value; the
  larger shape's claim to it is lost, and what is left of the larger shape can be in more than one part.
- **Access.** `plane`: a LabelMe file has no header to read by range (`imageHeight`/`imageWidth` follow the
  embedded `imageData`), so any read costs its whole file. A stored member or Range-capable URL is read
  through `io.open`, a deflated member (`NeedsFetch`) is staged with `io.fetch`. `open_array` fetches and
  parses the first file and paints nothing; `read` paints only the y/x region asked for (rows of the region x
  outline edges, never the whole plane). The last parsed file's shapes are kept; the embedded image is dropped
  after parsing.
- **dtype.** `uint16`. **Voxel size:** `None`; a LabelMe file has no pixel size.

## Known limits

- The whole JSON is loaded and parsed for its shapes, including the base64 `imageData` when the file embeds
  the image (1.3 to 2.4 MB per file in the example dataset, 1.0 to 1.8 MB as the zip stores it).
- `imageData` is never decoded and `imagePath` is not checked against the paired image; the binding's
  `reasons` say why a file pairs with its raw.
- Size, shape type and class checks beyond the first file happen at `read`, not at `open`: opening every file
  of a set would fetch all of it. A file with a shape this snippet refuses fails the read of its plane only.
- A rectangle is axis-aligned. labelme has no rotated rectangle; a tilted box is drawn as a polygon there.
- Self-intersecting outlines follow the even-odd rule: a loop the outline makes over itself is a hole.
- Shape `flags`, `description`, file-level `flags` and the labelme `version` are not read. Only version 5.1.1
  files in a zip glob were read on real data by this snippet (`ids: instance`); `ids: semantic`, `classes`,
  `group_id` and files without `shape_type` were tested on synthetic files only, and no HTTP directory glob or
  plain URL was read.
- More than 65,535 shapes in one file raise.

## Example

`examples/zenodo-10204018-iii-v-nanowire-arrays-sem-labelled.yaml`: 240 SEM images of III-V nanowire arrays
(Zenodo 10204018, one zip, every member deflated), `Labelled Data/<stem>.tif` with `Labelled Data/<stem>.json`.
Raw is `tiff-jpeg-voc-zip-glob` on `Labelled Data/*.tif` (`zyx`, 240 x 1103 x 1536 `uint16`); the label is this
snippet on `Labelled Data/*.json`, each wire or parasitic crystal its own instance id on the same grid. The
annotators drew straight wires as rectangles and tilted wires and parasitic crystals as polygons: of the 240
files (15,210 shapes, 8,791 rectangles and 6,419 polygons, no other type, no `group_id`) 96 hold polygons only,
27 rectangles only and 117 both. `AA32_140nm_001.json` (z = 0) has 67 polygons, `AA41_140nm_001.json` (z = 24)
66 rectangles. All 240 planes were read while testing.
