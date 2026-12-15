# labelme-json-polygons-rectangles-i545

Reads [LabelMe](https://github.com/wkentaro/labelme) JSON annotation files, one `<stem>.json` per image as the
labelme tool saves them, as label planes: each file's `shapes[]` polygons and rectangles are filled on the grid
the file declares (`imageHeight` x `imageWidth`), `uint16`, one file per z plane (`zyx`; `yx` for a single
file). It reads annotations only: the images beside them are bound through an image snippet
(`tiff-jpeg-voc-zip-glob` in the example).

It supersedes `labelme-json-polygons`, which raised on the first shape of `shape_type: rectangle`. Everything
that snippet reads is read here with the same params and the same values (the polygon code is the same); the
difference is that a rectangle is filled instead of refused, and that the errors about `classes` list the labels
of the file.

- **URLs.** Each URL is a plain file, a zip member `<zip url>::<member>`, a zip member glob
  `<zip url>::<pattern>` or a glob over an HTTP directory index `<dir url>/::<pattern>` (`fnmatch` syntax; `*`
  also crosses `/`). A glob is expanded with `io.expand` and its files are sorted **by stem** (the url without
  its extension, then the extension), as `tiff-jpeg-voc-zip-glob` sorts its, so `Labelled Data/*.json` pairs
  plane for plane with an image glob over the same stems when the image snippet orders them alike. The snippet
  cannot check that across arrays, so the binding's `reasons` must say why the planes pair. Several URLs are
  concatenated in binding order.
- **Grid.** `imageHeight` x `imageWidth` of the file; they must be positive integers. All files of one array
  must declare the first file's size; a file that differs raises at `read` and names itself. Files of another
  size are bound as another array.
- **Shapes.** `shape_type: polygon` (a shape without `shape_type`, as old labelme versions wrote, is a polygon)
  and `shape_type: rectangle`. A polygon is its 3 or more `points`. A rectangle is its 2 `points`, two opposite
  corners in either order, filled as the axis-aligned box between them, which is the polygon of its four
  corners. Any other type (`circle`, `line`, `linestrip`, `point`, `points`, `mask`) raises rather than being
  dropped, and the error names the file, the shape and the types that are read. So does a polygon with fewer
  than 3 points, a rectangle with other than 2 points or whose corners share an x or a y (it has no area), and a
  non-finite coordinate.
- **Pixels.** `points` are x, y in image pixel coordinates with pixel (row r, column c) covering
  `[c, c+1) x [r, r+1)`. A pixel belongs to a shape when its centre `(c + 0.5, r + 0.5)` is inside the closed
  outline by the even-odd rule (a centre exactly on an edge belongs to the shape on its right or below). A
  rectangle with corners `(xa, ya)` and `(xb, yb)` is therefore the pixels whose centres lie in
  `[min x, max x) x [min y, max y)`. labelme's own `shape_to_mask` draws with PIL, which also paints the outline
  pixels: its masks can differ from these by about a pixel at the boundary. Parts of a shape outside the grid
  are clipped; a shape wholly outside it, or too thin to hold a pixel centre, paints nothing.
- **Ids** (`params`):
  - `ids: instance` (the default): each shape is filled with its 1-based number in its file's `shapes` list,
    polygons and rectangles counted together. Ids restart in every file (plane) and follow file order. A shape
    with a `group_id` raises: labelme uses it to join several shapes into one instance, which this mode does
    not do.
  - `ids: semantic`: each shape is filled with the 1-based position of its `label` in `classes`, which is then
    required.
  - `classes`: the labels the files use, in class id order. When given (either mode), a shape whose label is
    not listed raises, so a class the record does not know is found rather than dropped.
  - Background is 0.
- **How the params are chosen.** Neither needs a look into the files beforehand. `ids` follows what the record
  says the shapes are: one outline per object is `instance`, classes of tissue or material are `semantic`.
  `classes` comes from the record; where the record's list is incomplete, the snippet says so: `ids: semantic`
  without `classes` raises with the labels of the first file, and a file holding a label that `classes` lacks
  raises at `read` with that file's labels. Only the files read are checked, so a label that occurs in one
  file of a large set is found when its plane is read.
- **Overlap.** Shapes are painted largest first (by the area of the outline; file order breaks ties), so where
  two overlap the smaller one is on top, whatever their types. An overlapped pixel carries one value; the
  larger shape's claim to it is lost, and the part of a larger shape that a smaller one cuts off can leave an
  id with more than one connected part.
- **Access.** `plane`: a LabelMe file has no header to read by range (`imageHeight`/`imageWidth` follow the
  embedded `imageData`), so any read costs its whole file. A stored member or Range-capable URL is read
  through `io.open`, a deflated member (`NeedsFetch`) is staged with `io.fetch`. `open_array` fetches and
  parses the first file and paints nothing; `read` paints only the y/x region asked for (rows of the region x
  outline edges, never the whole plane). The last parsed file's outlines are kept; the embedded image is
  dropped after parsing.
- **dtype.** `uint16`. **Voxel size:** `None`; a LabelMe file has no pixel size.

## Known limits

- The whole JSON is loaded and parsed for its shapes, including the base64 `imageData` when the file embeds
  the image (1.3 to 2.4 MB per file in the example dataset, 1.0 to 1.8 MB of its zip).
- `imageData` is never decoded and `imagePath` is not checked against the paired image; the binding's
  `reasons` say why a file pairs with its raw.
- Size, shape type and class checks beyond the first file happen at `read`, not at `open`: opening every file
  of a set would fetch all of it. A file with a shape type this snippet does not fill is found when its plane
  is read.
- Self-intersecting polygon outlines follow the even-odd rule: a loop the outline makes over itself is a hole.
- Shape `flags`, `description`, file-level `flags` and the labelme `version` are not read. Only version 5.1.1
  files were read on real data (the example's 240, every plane, in both `ids` modes); a single file, a stored
  member, an HTTP directory, clipping at the image border and the refusals were tested on synthetic files only.
- More than 65,535 shapes in one file raise.

## Example

`examples/zenodo-10204018-iii-v-nanowire-arrays-sem-labelled.yaml`: 240 SEM images of arrays of III-V
nanowires (Zenodo 10204018, one zip, `Labelled Data/<stem>.tif` beside `Labelled Data/<stem>.json`, LabelMe
5.1.1, every member deflated). Raw is `tiff-jpeg-voc-zip-glob` on `Labelled Data/*.tif` (`zyx`,
240 x 1103 x 1536 `uint16`); the label is this snippet on `Labelled Data/*.json`, instance ids on the same
grid. The files draw tilted wires and parasitic crystals as polygons and most straight wires as rectangles:
`AA32_140nm_001.json` (plane 0) holds 67 polygons, `AA41_280nm_005.json` (plane 40) holds 53 rectangles and 4
polygons, one of them a parasitic crystal that reaches over three of the rectangles, which stay whole. Over the
240 files there are 15,210 shapes, 6,419 polygons and 8,791 rectangles and no other type; 144 files hold
rectangles. The labels are `Wire_Straight_Perfect`, `Wire_Straight_Defect`, `Wire_Tilted_Perfect`,
`Wire_Tilted_Defect` and `Parasitic`; the binding paints instances and names no classes.
