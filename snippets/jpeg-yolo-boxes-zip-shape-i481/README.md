# jpeg-yolo-boxes-zip-shape-i481

Reads a YOLO **detection** set (the layout Roboflow and Ultralytics export) from one zip when its JPEG images
**differ in stored shape** and their names do not tell the shape (`<slide>_png.rf.<hash>.jpg`). One array is
either

- **the images of one shape** (no `boxes` param): one image per z plane, decoded with `imagecodecs`; an RGB
  JPEG's samples are the c axis (`zcyx`, c = R, G, B), a grey JPEG has none (`zyx`); `uint8`; or
- **their box tables** (`boxes: instance | semantic`): for each of the same images, the rows of its label file
  `class x_center y_center width height` painted on that image's grid (`zyx`, `uint16`, 0 = background).

An array has one shape, so a set of mixed shapes is bound as **one raw and one label per shape**, all with the
same url and `glob` and each with its `shape`. The existing box readers take one shape per array and need the
binding to name the files of each shape (`jpeg-yolo-boxes-glob` by `skip`, `jpeg-yolo-boxes-2` by one glob per
shape), which hashed names cannot do; `jpeg-yolo-polygons-zip-glob` selects by shape but refuses box rows.

- **URL.** One url, the zip: a plain `<zip url>`, or `<outer zip url>::<inner zip member>` for a zip inside
  another. The pattern for the images is a param, not a `::<glob>` part of the url (which raises): the zip is
  opened once and read in a few large requests, where a member glob is one request per file, and `harness
  fetch` takes the one zip whole.
- **`glob`** (required) picks the **images**, also for a label array: an `fnmatch` pattern over member names
  (`*` also crosses `/`), e.g. `*/images/*.jpg` for every split or `valid/images/*.jpg` for one. The matches,
  sorted by member name, are the planes. Missing, or matching nothing, it raises with the zip's folders that
  hold JPEGs and how many (`test/images/ (20), train/images/ (420), valid/images/ (40)`).
- **`shape: [Y, X]`** keeps the matched images of that stored shape, in name order. `open_array` reads the
  frame header of **every** matched JPEG, with or without `shape` (the first 4 KiB of each; nothing is
  decoded). Without `shape` all matched images must have one shape. When they have several, or none has the
  shape asked for, the error lists what the zip offers, the most frequent first:
  `The shapes: [720, 1280] (333 images), [1152, 2048] (97 images), [1080, 1920] (50 images)`.
  That error is how `shape` is chosen: open once without it, then bind one array per listed shape.
- **Label files.** The table of `<dir>/images/<stem>.jpg` is `<dir>/labels/<stem>.txt`: the last `images`
  folder of the path becomes `labels` and the extension `.txt` (the rule Ultralytics loads a set by). A raw
  and a label with the same `glob` and `shape` therefore hold the same images in the same order; nothing is
  paired by position. An **empty table is an all-background plane** (an image without objects). An image whose
  table is missing raises at open, naming the images: a missing file is not taken for an empty one.
- **`boxes`** and **`classes`** (both required for a label array, refused for a raw).
  - `classes`: the class names in class id order, the first is id 0 (`names` in the set's `data.yaml`). The
    tables hold ids only. A row whose id is past the list raises with the ids found and their box counts, and
    with the `nc` and `names` lines of the zip's `data.yaml` when it has one; so does `boxes` without
    `classes`.
  - `boxes: instance` fills each box with its 1-based row number in its table (ids restart in every plane);
    `boxes: semantic` fills it with class id + 1 (its position in `classes`, from 1).
  - A box covers every pixel it touches: its edges `(centre -+ size / 2) * image size` are moved outwards to
    pixel boundaries (an edge within 1e-6 px of a boundary is on it, since the fractions are rounded
    decimals). Boxes are painted largest first, so where two overlap the smaller one is on top (file order
    breaks ties).
- **`overhang`** (label arrays, default 0): how many pixels a box may reach past the image edge; such a box is
  clipped to the image. With the default, open raises when a box leaves its image, with a count of boxes per
  overhang in pixels and the furthest box. Set it to the largest overhang listed, not higher: boxes far outside
  mean the fractions are of another grid. A box wholly outside its image raises whatever the param.
- **Everything about the tables is checked at open**, for all kept images: every row has five fields (a row
  with more is a polygon or an oriented box and raises), the class is a whole number within `classes`, the
  numbers are finite, width and height are above 0, the box is on its image. A defect in file 300 is an error
  of `open_array` (and so of `harness smoke`), not of some later crop.
- **Exif orientation.** Images are returned as stored. A label array raises at open when an image with an Exif
  orientation of 2..8 has boxes: the table does not say whether its fractions are of the stored or of the
  displayed picture, and this snippet has no param to say it (`jpeg-yolo-boxes-2` has `drawn_on`). Roboflow
  exports are stored upright with the tag stripped.
- **Access.** `plane`: one image is one plane (all of its `c`); the last decoded plane is kept. A label plane
  is painted from the rows read at open and fetches nothing.
- **Requests.** The zip is read by range through `io.open`. Before the headers are read, `open_array` reads
  ahead in long reads over the parts of the zip that those header reads (and, for labels, the table reads)
  would ask for anyway: `io` caches a file in 1 MiB blocks and a short read asks for each missing block in a
  request of its own, while a long read is a few 8 MiB requests. Ranges are joined only where less than a
  block lies between them, so nothing is read that header-by-header reading would not read: a zip of small
  images comes nearly whole, of a zip of large images only the block with each header, and members that no
  glob matched are left out. On the example (51 MB, Zenodo, which answered most requests with 429) the same
  49 blocks took 10 minutes for the first 18 one at a time and 22 s for the other 31 in one long read.
  A zip that cannot be read by range (a deflated inner zip, a server without Range) is staged whole with
  `io.fetch`; one that `io` already holds whole is read in place.
- **dtype.** `uint8` images, `uint16` labels. **Voxel size:** `None`; a JPEG's JFIF density is a print size
  and the tables carry none.

## Known limits

- **The labels are boxes, not masks**: where a box was drawn, not the object's outline, and overlapping boxes
  hide each other (the smaller on top). Whether a binding may call that `instance` or `semantic` is a human's
  decision.
- Opening costs every matched image's header, which for a zip of small images is most of the zip (and for a
  label array every kept table). A set of one shape whose images are large is cheaper through
  `jpeg-yolo-boxes-2`, which reads the first header only.
- Images of a shape that `shape` does not name are not in the array; binding every shape of a very mixed set
  takes one raw and one label per shape.
- An image without a `.txt` raises (for a label array); the YOLO habit of leaving out the table of an image
  without objects is not read as background. An image that is not under an `images/` folder has no table.
- JPEG only: 8-bit, grey or three components (no CMYK, no 12-bit); PNG and TIFF images raise. Grey and colour
  images of one shape cannot share an array. YOLO polygon (segmentation), oriented-box and pose rows are not
  read. More than 65,535 boxes in a table raise.
- No `drawn_on`: a set whose images carry an Exif orientation of 2..8 and boxes is not read as labels.
- Instance ids are row numbers per table: ids restart in every plane.
- Tested on real data on stored JPEG members and stored and deflated tables in a plain zip, without Exif, with
  0 to 2 boxes per table and none past an image edge. Deflated images, nested zips, a server without Range,
  grey JPEGs, Exif orientations, long headers, `overhang`, overlapping boxes and every refusal were exercised
  on synthetic zips over the harness's local range server.

## Example

`examples/zenodo-18032045-devonian-miospores-yolo.yaml`: one 51 MB zip at zenodo.org, a Roboflow YOLOv11 export
of 480 brightfield micrographs of Devonian miospores with one class (`miospores`), in `train/` (420), `valid/`
(40) and `test/` (20). Every JPEG header and every table was read: the images come in three stored shapes, all
landscape (Roboflow's 90-degree rotations turn the content inside the canvas), bound as three `zcyx` raws with
one `boxes: instance` label each:

| `shape` | images (train / valid / test) | boxes | tables without a box |
|---|---|---|---|
| `[1080, 1920]` | 50 (45 / 4 / 1) | 50 | 0 |
| `[720, 1280]` | 333 (294 / 25 / 14) | 334 | 0 |
| `[1152, 2048]` | 97 (81 / 11 / 5) | 0 | 97 |

The 97 images of 1152x2048 are the set's background pictures (file names `<slide>-b<N>`, debris without a
miospore) and all their tables are empty, so that label is background throughout. All 384 rows have five
fields and class 0, and no box leaves its image.

While testing, every plane of the six arrays was read through the snippet and compared with a separate reading
of the same members (`imagecodecs.jpeg_decode` of the member; the rows painted by a second implementation):
all 480 image planes and all 480 label planes were equal, and every one of the 384 boxes keeps pixels of its
own. The boxes were looked at on the snippet's own planes: on `test/images/Er1-2-K72-2_png.rf.12ada….jpg`
(1080x1920, raw 0 z 0) and `train/images/Er17-1-3-G63-4-1-_png.rf.8a4d….jpg` (720x1280, raw 1 z 183, an
augmented copy turned by about 15 degrees) the box frames the one large spore of the picture;
`train/images/Er3-1-b1_png.rf.6b38….jpg` (1152x2048, raw 2 z 30) shows debris only and has no box. The example
binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit that adds
it); a binding written by the worker names a commit that contains the snippet.
