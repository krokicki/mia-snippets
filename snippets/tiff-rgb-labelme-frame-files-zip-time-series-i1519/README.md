# tiff-rgb-labelme-frame-files-zip-time-series-i1519

Reads a time-lapse kept as **one single-page RGB TIFF per frame**, and the
[LabelMe](https://github.com/wkentaro/labelme) JSON of each frame (one `<stem>.json` per image, named like it),
each as **one array with a t axis**:

| urls name | array | axes | dtype |
|---|---|---|---|
| the frames' `.tif` / `.tiff` files | the images, values as stored | `tcyx`, c = the R, G, B samples | the files' (uint8, uint16) |
| the frames' `.json` files | the outlines, filled on `imageHeight` x `imageWidth` | `tyx` | uint16, 0 = background |

Both keep the t axis for a series of one frame. Written for Zenodo 19571835 (*Pyropia haitanensis* cell tracking):
16 plants, each imaged at 0 h and 24 h, `data/plant_N/img/X.tif[f]` with `data/plant_N/json/X.json`, all deflated
members of one zip.

## urls

The urls of an array name the files of **one series**: a glob over the members of a zip
(`<zip url>::data/plant_10/img/*.tiff`; `*` also crosses `/`), a glob over an HTTP directory index
(`<dir url>/::*.tif`), or the files one by one, in any order. Whether the array is the images or the outlines
follows from the files' extension; urls that mix the two are refused. macOS sidecar files (`__MACOSX/`, `._x`) are
passed over.

## Frame order

Frame i is the file with the i-th earliest time, and the time is read **from the file's name** (without folder and
extension), never from the order of the urls or the names as text:

- `T<hours>`, set off from the rest of the name by anything but a letter or digit: `250102-1-1_T0` is 0 h and
  `250102-1-1_T24-1` is 24 h (what follows the hours is not read; where a name holds several, the last counts);
- otherwise the month and day the name ends in, `<MM><DD>` set off likewise: `A2_0808` is 8 August, `A2_0809` the
  day after.

The files of one array must state their time in one of the two ways and be the same name up to it (`250102-1-1_`,
`A2_`). Refused, with the names and what they hold: a name without a time, the files of two series (the error
lists each series with its files), two files of one time.

## Label frames and raw frames

A JSON belongs to the image of its file name. A label gives the urls of its raw as `images`; `open_array` reads
the names both stand for (no image is opened) and raises unless every JSON has an image of its name and every
image a JSON, listing the names found on one side only. Both are then in the order of the same times, so frame i
of the label is frame i of the raw. On the tested dataset this is confirmed by the files themselves: the image a
JSON embeds (`imageData`, a PNG) is pixel for pixel its TIFF (checked on two files), and every `imagePath` is the
image's file name with a space for the underscore. The snippet reads neither field.

## Params

| param | on | how it is chosen |
|---|---|---|
| `images` | label, needed | The urls the binding gives the label's raw, copied: one url or a list. Left out, the error lists the TIFFs in the same zip that are named like the JSONs. |
| `ids` | label | `instance` (default): a shape is filled with its 1-based number in its file's `shapes` list. Every outline of a frame has an id of its own; a cell has another id in the next frame. `lineage`: with the cell number its label starts with, for labels written `<number>` or `<number>-<daughter>`. Choose it only where the record or the data's documents say the labels track cells this way, and where one id for both daughters is wanted. |

Neither is accepted on an array of images. No param needs `harness describe`: a wrong or missing value raises
with what the files offer.

### `ids: lineage`

In the tested dataset a cell's label is its number, kept through time: cell `12` at 0 h is `12` at 24 h, or, when
it divided, the two polygons `12-1` and `12-2`. `lineage` paints all of them 12, so an id is the same cell, or its
descendants, in every frame, and the two daughters of a division share their mother's id (one id can be two
regions of a frame). Checked against the data's README: over the 32 files the labels give 3,359 shapes, 1,255
numbers present undivided in both frames and 283 numbers with two daughters, which are its counts of cell
instances, tracking pairs and division events. A file with a label of another form raises with those labels;
cell numbers go from 1 to 65535.

## How the outlines are painted

As `labelme-json-polygons-rectangles-i545` paints them. A `polygon` is its points and a `rectangle` the box
between its two corners; any other `shape_type` raises with the types of the file. A pixel is a shape's when its
centre (x + 0.5, y + 0.5) lies inside the outline by the even-odd rule. Shapes are painted largest first, so the
smaller of two that overlap is on top. With `ids: instance` a shape with a `group_id` raises (shapes grouped into
one instance are not read). The label array is of the grid the first frame's JSON states; a frame of another
size raises when it is read.

## What is read, and when

- **open**: the listing the globs need, and the first frame's file: a TIFF's tags (through the file, where the
  IFD is at its end), or the JSON, parsed (LabelMe writes `imageHeight` and `imageWidth` after the embedded image,
  so the size is at the end of a file of several MB). Nothing is decoded or painted.
- **read**: the file of the frame asked for and no other. A deflated zip member is taken whole with `io.fetch`
  (`access: plane`); a stored member or a plain url is read by range (`access: chunk` for the images). Only the
  strips or tiles under the box are decoded, and only the shapes that reach it are painted. A box asked for
  once per channel is decoded once. Each frame's TIFF is checked against the first frame's size and dtype.

`voxel_size_nm` is `None`: a plain TIFF's resolution tags are a print size (300 dpi here), and a LabelMe file
states none.

## Limits

- RGB only: photometric RGB, 3 unsigned samples stored together, one page per file. Grey, palette, alpha, planar
  and multi-page files raise with what the file is; a series of grey frames is
  `tiff-frame-files-zip-glob-time-series-i1376`'s.
- The time is read from the two name forms above and no other. A month-and-day name has no year, so a series that
  runs over a new year (`_1231`, `_0101`) would be put in the wrong order; such a series needs another reader.
- Frames may be unevenly spaced in time; the array says nothing about the interval.
- `ids: lineage` ids are not instance ids: daughters share one. `ids: instance` ids are not tracks.
- Records without time are not this snippet's: `tiff-rgb-zip-sizes-glob-i412` and
  `labelme-json-polygons-rectangles-i545` read the same files one per z plane.

## Tested on

`zenodo-19571835-pyropia-cell-tracking` (`examples/`): all 16 plants, raw `tcyx (2, 3, 2160, 3840)` uint8 and
label `tyx (2, 2160, 3840)` uint16 each. `harness smoke` passes; on plants 1, 6, 9 and 10 every frame equals
`tifffile.imread` of its file, and every shape of every JSON is present in its frame.
