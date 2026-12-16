# image-labelme-json-zip-canvas-krokicki-560

Reads a zip of pictures that each have a [LabelMe](https://github.com/wkentaro/labelme) annotation
`<stem>.json` beside them, as the labelme tool saves them, when the pictures differ in height and width. It
gives two arrays that share their planes:

- **the pictures** (no `ids`): `zcyx`, `uint8`, one picture per z plane with R, G, B as `c`;
- **their shapes** (`ids` given): `zyx`, `uint16`, the `polygon` and `circle` shapes of each picture's JSON
  filled as instance or class ids.

An array has one shape, so every plane is `canvas` (height, width). A picture of h x w sits unchanged at row
`(height - h) // 2` and column `(width - w) // 2` of its plane, the rest of the plane is 0, and its shapes are
painted where the picture sits. Nothing is cropped or resampled. This is the placement of
`jpeg-png-zip-canvas-glob-krokicki-65`, and the planes are ordered as that snippet orders them.

It was written because `labelme-json-polygons` refuses `circle` shapes, takes one spelling per class and paints
each file on its own grid (one array per file where the sizes differ), and because no canvas snippet reads a
TIFF among the pictures.

## What it reads

- **URL.** One zip, as a plain URL (`https://zenodo.org/api/records/21263625/files/seg6/content`; the name needs
  no `.zip`). The pictures inside it are chosen by `glob`, not by a `<zip>::<glob>` url: the harness fetches
  every binding url, and the zip is one download where member urls are one request each. The zip is read by
  range: its directory at open, a member when its plane is read.
- **Planes.** The members `glob` matches, sorted by name as strings, except members named `*.json`: those are
  annotations, never pictures, so `raw/addtrain/*` is a glob for the pictures of a folder that holds both. A
  raw and its labels are given the same `glob` and `canvas` and so have the same planes in the same order.
- **Pictures.** A PNG, a JPEG or a TIFF by its first bytes, never by its name (the example has JPEGs and a
  TIFF named `.png`). PNG: 8-bit grey, grey+alpha, RGB, RGBA. JPEG: grey or colour. TIFF: one page, 8-bit, grey
  or RGB, with or without one further sample, in any compression `tifffile` and `imagecodecs` decode (LZW in
  the example). A grey picture is given as R = G = B. A fourth sample (alpha) is dropped only when it is 255
  everywhere, so nothing is lost; otherwise the file raises. Anything else (a palette, 16 bits, several pages)
  raises and names the file.
- **Annotations.** The JSON of picture `<folder>/<stem>.<ext>` is `<folder>/<stem>.json`. A picture without
  one, or two pictures of one stem, raise at open and are listed. `imagePath` is not read (in the example it
  holds an earlier file name) and the embedded `imageData` is never decoded.
- **Shapes.** `polygon` (3 or more points; a shape without `shape_type`, as old labelme versions wrote, is a
  polygon) and `circle` (two points: the centre and a point on the rim). Any other type (`rectangle`, `line`,
  `linestrip`, `point`, `points`, `mask`) raises at read and the error counts the file's shapes by type; the
  survey below lists such files beforehand.
- **Pixels.** Points are x, y in picture pixel coordinates, pixel (row r, column c) covering
  `[c, c+1) x [r, r+1)`. A pixel belongs to a polygon when its centre `(c + 0.5, r + 0.5)` is inside the closed
  outline by the even-odd rule (a centre exactly on an edge belongs to the polygon on its right or below), and
  to a circle when its centre is at most the radius from the circle's centre. This is the convention of
  `labelme-json-polygons`. labelme's own `shape_to_mask` draws with PIL, which also paints the outline pixels,
  so its masks can differ by about a pixel at the boundary. A shape smaller than a pixel can hold no pixel
  centre and is then not painted. Parts of a shape outside its picture are clipped; nothing is painted on the
  canvas around the picture. Shapes are painted in the picture's own coordinates, so a picture's ids do not
  depend on the canvas.
- **Overlap.** Shapes are painted largest first (by area; file order breaks ties), so where two overlap the
  smaller one is on top. A pixel carries one id.
- **Access.** `plane`: a picture is decoded whole, and a LabelMe file has no header to read by range (its
  sizes follow the embedded picture), so any read costs its plane's files. A label plane reads its JSON and
  its picture's header (a TIFF whole: its directory may lie anywhere). `read` paints only the y/x region asked
  for. The last plane decoded or parsed is kept.
- **dtype.** `uint8` pictures, `uint16` labels. **Voxel size:** `None`: a LabelMe file has no pixel size, and a
  JPEG's density or a PNG's pHYs are print sizes.

## Params, and how each is chosen

No param needs `harness describe`: leave one out and the snippet's error says what the zip holds.

- `glob`: the pattern for the pictures. Without it (or when it matches nothing) open raises and lists the
  zip's folders with the number of files of each extension.
- `canvas`: `[height, width]`. Without it open reads every matched picture's header and raises with the range
  of sizes and the canvas that holds them all (the largest height and the largest width, usually of different
  files). A picture larger than the canvas raises at read.
- `ids`: selects the label array. `instance` fills each shape with its 1-based number in its JSON's `shapes`
  list, counted over the shapes of every label, the skipped ones too: ids restart in every plane, and a shape
  has the same id in whichever label array holds it. A shape with a `group_id` raises (labelme joins such
  shapes into one instance, which this mode does not do). `semantic` fills a shape with the 1-based position
  of its class in `classes`. 0 is background.
- `classes`: the labels to paint, in class id order. An entry is a label, or the list of the spellings of one
  class (`[[ABO₃, ABX3], [PbI₂, PBI2]]` is two classes). Without it open reads every matched JSON (most of the
  zip where the JSONs embed their pictures) and raises with a survey: every label with its shapes by type and
  the files that use it, the labels that are used together in one file, the files holding shape types that
  are not filled, the JSONs that state another size than their picture, and the files with a `group_id`.
  The survey says what the files hold; which spellings are one class is the binding's decision and its
  `reasons` say why.
- `skip`: the labels that are not painted. Every label a file uses must be in `classes` or in `skip`; a label
  in neither raises at read with the file's labels, so a class is never dropped unnoticed. One label array
  per class is `classes: [[its spellings]]` with the other labels in `skip`.
- `rescale`: what happens to a JSON whose `imageHeight` x `imageWidth` is not its picture's size (the shapes
  were drawn on another grid). `false`, the default: it raises at read and names both sizes. `true`: its
  points are multiplied by picture width / `imageWidth` in x and picture height / `imageHeight` in y, which is
  right only where the picture is the annotated picture resized as a whole. The snippet cannot check that (it
  could as well be a crop), so the binding's `reasons` say how it was checked. Where the two factors differ a
  circle becomes an ellipse along the axes.

## Known limits

- Class and size checks happen at `read`, plane by plane; open with all params reads the zip's directory
  only. The survey (`classes` left out) is the check over every file.
- A whole JSON is loaded and parsed for its shapes, the base64 `imageData` included (up to 7 MB a file in the
  example).
- The planes are padded: in the example 43% of the array is fill around the pictures.
- One zip per array; a zip inside another zip is not read.
- Self-intersecting outlines follow the even-odd rule: a loop the outline makes over itself is a hole.
- Shape `flags`, `description`, `mask` and the labelme `version` are not read.
- `ids: semantic`, a picture without a JSON, the refused shape types and a `group_id` were tested on the
  example's files with other params or on changed copies of them, not as they occur in a deposit.

## Example

`examples/zenodo-21263625-perovskite-sem-segmentation.yaml`: 86 SEM pictures of perovskite films (Zenodo
21263625, one zip of 77 MB, every member deflated) of 34 sizes, 203x290 to 974x1073 and 831x1260, on a
[974, 1260] canvas: 58 PNGs, 27 JPEGs (two of them named `.png`) and one LZW TIFF of 4 samples named `.png`.
The 86 JSONs hold 12,032 polygons and 39 circles under five labels: `ABO₃` and `ABX3` (the perovskite grains,
in two spellings that never share a file), `PbI₂` and `PBI2` (lead iodide), and `defect`. Six JSONs state the
size of a larger picture (1920x2560, 7680x10240, 5100x7680 for pictures of 768x1024) and are read with
`rescale`. Three label arrays, one per class, with instance ids.

All 86 planes of the raw array equal a separate decoding of the members placed on the canvas, and all 86 planes
of each label array (and of one `ids: semantic` array of the three classes) equal a brute-force painting of the
JSONs (every pixel centre against every edge), pixel for pixel.
