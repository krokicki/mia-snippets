# mrc-anylabeling-json-polygons-krokicki-505

Reads [AnyLabeling](https://github.com/vietanhdev/anylabeling) JSON annotation files (the LabelMe layout:
`shapes[].label / points / shape_type`, `imageHeight`, `imageWidth`), one `<stem>.json` per image, as label
planes, and the one-section MRC micrographs of the same stems as the raw planes they pair with. It was written
for EMPIAR-12287, whose ice outlines were drawn on 928 x 960 JPEG copies of 3710 x 3838 micrographs.

It differs from `labelme-json-polygons` in three ways:

- a `polygon` of fewer than 3 points does not refuse its file: it is **left out** (see Shapes);
- a `linestrip` is read as `linestrip` says, instead of refusing its file;
- with `.mrc` urls beside the `.json` urls it pairs the two by stem, reads the micrographs (`read: image`) and
  paints the polygons on the micrograph grid, their points multiplied by `scale`.

## URLs and planes

Each URL is a plain file, a zip member `<zip url>::<member>`, a zip member glob `<zip url>::<pattern>` or a glob
over an HTTP directory index `<dir url>/::<pattern>` (`fnmatch` syntax). Globs are expanded with `io.expand`. A
file is an annotation or a micrograph by its extension, `.json` or `.mrc`; any other file raises and is named,
so a glob is written `*.json` / `*.mrc`, not `*`.

- **Annotations alone** (`.json` urls only). One plane per annotation file, each glob's files sorted **by stem**
  (the url without its extension), the urls in binding order. The grid is the file's `imageHeight` x
  `imageWidth`. The raw is then bound through an image snippet over the images the annotations name
  (`imagePath`), and the binding's `reasons` say why the planes pair: this snippet cannot check another array.
- **Annotations and micrographs** (`.json` and `.mrc` urls, in any order). Each annotation takes the `.mrc` whose
  file stem (the name without directory and extension) equals its own; the planes are these pairs in annotation
  order. A micrograph without an annotation is **left out**: an image nobody annotated is not an image without
  objects. An annotation without a micrograph raises and is named. A stem named by two files of one kind raises.
  The raw and the label are bound with the **same urls** and differ in `read`, so both arrays hold the same
  pairs in the same order by the same code.

Axes are `zyx`, or `yx` when there is one plane.

## Params

- **`read`**: `label` (default) or `image`. `image` needs `.mrc` urls and takes no other param.
- **`scale`** (label with micrographs): micrograph pixels per annotation pixel. Every point is multiplied by it
  and the polygons are filled on the micrograph's grid. Default 1. It must fit each pair: on both axes
  `(m - 1) * scale < n <= m * scale` for `n` micrograph pixels and `m` annotation-image pixels, i.e. the
  annotation image reaches the micrograph's last pixel by less than one pixel of its own. A scale that does not
  fit raises, e.g. for a 3710 x 3838 micrograph and a 928 x 960 annotation image:
  `params.scale from 3.99792 to under 4.00209 fits; 4 is the whole number among them (the micrograph binned by 4)`.
  So the choice is read from the error of a smoke without `scale`. What the sizes cannot say is whether the
  reduced image was binned (scale a whole number, the last bin partial) or resized to fit (scale `n / m`,
  slightly different in y and x, which this snippet does not do); the two differ by at most `scale / 2` pixels at
  the far edge. See the example for how it was settled on real data.
- **`ids`** (label): `instance` (default) fills each polygon with its 1-based number in its file's `shapes` list;
  a shape that is left out keeps its number, so an id names a shape of the file. Ids restart in every file. A
  shape with a `group_id` raises in this mode. `semantic` fills each polygon with the 1-based position of its
  `label` in `classes`.
- **`classes`** (label): the labels in class id order; required for `ids: semantic`, where leaving it out raises
  with the first file's labels. When given, a shape whose label is not listed raises with the labels of its
  file, so a class the binding does not know is found, not dropped.
- **`linestrip`** (label): `fill` or `skip`, what a `shape_type: linestrip` is (see Shapes). Without it a file
  that holds one raises with the shape's number, label and point count and names the two choices, so the param is
  chosen on a file that needs it.

No param needs `harness describe`: each is chosen from the record or from the error `harness smoke` gives.

## Shapes

- `polygon` (and a shape without `shape_type`, as old LabelMe files have): filled.
- A `polygon` of **0, 1 or 2 points** is left out and paints nothing; the other shapes of its file are read. A
  click or a short drag that the tool saved as a polygon outlines no area: filled by the rule below, two points
  enclose no pixel centre, so leaving it out is what filling it gives. Its points are not painted as marks. In
  the tested dataset 65 of 15,358 shapes in 50 of 678 files are such 2-point polygons, 2.4 to 15.5 pixels long
  (median 6.7); 47 of them end within 5 pixels of a vertex of another shape of their file, and the one looked at
  (`..._00013gr_00003sq_v02_00002hln_v01_00005enn-a.json`, shape 7) lies inside the bounding box of shape 8, a
  triangle on the same speck: the annotator drew it again.
- `linestrip`: an outline drawn with the line tool, which the tool does not close. `linestrip: fill` fills the
  polygon its points outline, closed from the last point to the first; `linestrip: skip` leaves it out; without
  the param it raises. (A linestrip of fewer than 3 points is left out under `fill` as well.)
- Any other `shape_type` (`rectangle`, `circle`, `line`, `point`, ...), points that are not a list of finite
  x, y pairs, a shape without a string label: the file raises, and the error gives the shape's number, label,
  shape_type and point count, and for a foreign shape_type how many shapes of each type the file holds.
- A file whose `shapes` list is empty is a plane of background.

## Pixels

`points` are x, y in image pixel coordinates with pixel (row r, column c) covering `[c, c+1) x [r, r+1)`. A
pixel belongs to a polygon when its centre `(c + 0.5, r + 0.5)` is inside the closed outline by the even-odd
rule (a centre exactly on an edge belongs to the polygon on its right or below), as in `labelme-json-polygons`.
Polygons are painted largest first by area (file order breaks ties), so where two overlap the smaller is on top.
Parts outside the grid are clipped. With `scale`, the points are multiplied first and the same rule is applied
on the micrograph grid, so the outline keeps its sub-pixel shape instead of becoming blocks of `scale` pixels.
Background is 0, dtype `uint16`; more than 65,535 shapes in a file raise.

## Micrographs

One-section MRC files (`nz` = 1) of mode 1, 2, 6 or 12 (`int16`, `float32`, `uint16`, `float16`), either byte
order (machine stamp), with or without an extended header; axis order `mapc/mapr/maps` must be 1 2 3. Mode 0 and
volumes raise (`mrc-http-3` reads them). Stored row 0 is image row 0, as `mrc-http` reads rows: no flip. A read
is one range, the full-width rows the region spans (`access: chunk`); the header (1024 bytes) of each file is
read when its plane is first asked for and must give the first file's size and dtype, else the file raises.
Voxel size is the header's cell over its sampling, in nm, or `None` when the cell is 0; the label array on the
micrograph grid reports the same.

## Access and cost

- `open_array`: the directory listings of the globs, the first annotation whole, and with micrographs the first
  header. Nothing is painted.
- Label `read` (`access: plane`): the plane's annotation file whole (a JSON has no header to read by range; the
  files of the example are 0.2 to 91 kB, 16 MB in all) and, with micrographs, that plane's 1024-byte header, to check the grid
  and the scale against every pair. It paints only the region asked for: a whole 3710 x 3838 plane of 173
  polygons took 0.02 s, a 256 x 256 region 0.004 s. The last parsed file is kept.
- A deflated zip member or a server without Range (`NeedsFetch`) is staged with `io.fetch`.

## Known limits

- The convention that a pixel covers `[c, c+1)` is LabelMe's canvas. Whether a tool's automatic outlines (the
  integer coordinates in the tested files) mean pixel corners or pixel centres is not in the file: the outline
  may sit half an annotation pixel off, `scale / 2` micrograph pixels.
- One `scale` for both axes, and no offset: an annotation image that was cropped, padded or resized unequally is
  not placed.
- Checks beyond the first file (grid, scale, classes, shapes) happen at `read`, not at `open`: opening every
  file of a set would fetch all of it. A bad file fails the reads of its plane and names itself.
- Self-intersecting outlines follow the even-odd rule: a loop an outline makes over itself is a hole.
- `imagePath` is not read: files pair by stem. `imageData`, when a file embeds the image, is parsed with the
  JSON and never decoded. Shape `flags`, `text`, `description` and the tool's `version` are not read.
- Tested on real data: AnyLabeling 0.3.3 files, mode 2 little-endian micrographs without an extended header, an
  HTTP directory index. Zip member urls, modes 1, 6 and 12, big-endian files, an extended header, a header that
  states a pixel size and a class list of more than one label were tested on synthetic files only.

## Example

`examples/empiar-12287-cryoem-ice-contamination-labels.yaml`: EMPIAR-12287, `data/ice_images/`, 678 micrographs
(3710 x 3838 `float32`, 57 MB each) and their 678 annotation files. Raw is `read: image` (`zyx` 678 x 3710 x
3838), the label `read: label` with `scale: 4`, `ids: semantic`, `classes: [ice]`, `linestrip: fill` on the same
grid. What was checked on the data:

- All 678 annotation files were read: AnyLabeling 0.3.3, `imageHeight` x `imageWidth` 928 x 960, 15,356
  `polygon` and 2 `linestrip` shapes, every label `ice`, no `group_id`; 65 two-point polygons in 50 files; 2
  files without shapes. Every plane paints; 1.9 % of the pixels are ice.
- **Scale 4, not 3710 / 928.** The annotated JPEG of one micrograph was compared with the micrograph: the
  JPEG correlates best with the 4 x 4 block means of the MRC at an offset of 0 MRC pixels in y and x in all four
  corners (correlation 0.63 to 0.68 at 0, 0.52 to 0.60 one MRC pixel either way), so JPEG pixel j is MRC pixels
  4j to 4j + 3, the last row and column of bins being half a bin. A resize to fit would put the far corner 2 MRC
  pixels off.
- **No flip.** The same comparison gives correlation 0.41 as stored and 0.00 flipped up-down or left-right.
- The polygons at scale 4 against the same file painted on the 928 x 960 grid: 3 of 890,880 JPEG pixels differ
  from the majority of their 4 x 4 block. Drawn over the micrograph binned by 4, the largest outline of that
  plane lies on a dark patch of ice.
- The two linestrips are 4- and 5-point outlines 7 and 11 pixels across whose ends are 2.3 and 3.3 pixels
  apart; drawn over its JPEG, the 5-point one encloses an ice speck that a neighbouring polygon also marks.
- `jpegs_for_labeling/` holds the same 678 annotation files (two compared byte for byte) beside 900 JPEGs, 222
  of them unannotated. `jpegs_for_labeling/::*.json` alone reads as `zyx` 678 x 928 x 960; plane 3
  (`...00005enn-a.json`, which `labelme-json-polygons` refuses for shape 7) gives instance ids 1 to 6 and 8.
