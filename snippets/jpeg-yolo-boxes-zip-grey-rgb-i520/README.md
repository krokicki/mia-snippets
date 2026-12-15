# jpeg-yolo-boxes-zip-grey-rgb-i520

Reads the 8-bit JPEG images of one zip as one array, one image per z plane, and the YOLO box tables that belong
to them (one `.txt` per image, rows `class x_center y_center width height`, the four numbers as fractions of the
image's width and height) as label planes on the same grids.

Written for a set (issue 520) that two things kept every other YOLO reader from reading whole:

- **One folder mixes one-component (grey) and three-component JPEGs.** `grey_as_rgb: true` makes the array
  three channels whatever a file holds.
- **A table holds a row of zero width.** Such a row covers no pixel and is left out, and `zero_area_rows` says
  how many there are, checked against every table at open.

## What it reads

- **One url: the zip** (a plain URL, read by range; no `::member`). `params.images` and `params.tables` are
  `fnmatch` patterns over its member names (`*` also crosses `/`). Anchor them at the folder
  (`set/train/images/*.jpeg`): a bare `*.jpeg` also matches macOS sidecars (`__MACOSX/.../._a.jpeg`), which are
  not JPEGs and raise.
- **Planes**: the members `images` matches, sorted by member name as strings (`Image10.jpeg` before
  `Image2.jpeg`). z is a stack of independent images, not depth.
- **Images** (no `boxes`): `uint8`, decoded by libjpeg (`imagecodecs`) and returned as stored. With
  `grey_as_rgb: true` the axes are `zcyx` with c = R, G, B; a three-component file gives its three samples and a
  one-component file its grey values in each of the three, unchanged. Without it the first image decides (`zyx`
  for grey, `zcyx` for colour) and a file of the other kind raises at read, naming the param.
- **Boxes** (`boxes`, `tables` and `classes` set): axes `zyx`, `uint16`, 0 where no box is. Plane k is the table
  with the file name stem of image k (`labels/Image7.txt` with `images/Image7.jpeg`), painted on that image's
  grid, which is read from the image's header. Every image must have exactly one table and every table an image,
  or open raises and names the files. An empty table is an all-background plane.
- **Voxel size** `None`: a JPEG's density is a print size and a box table has none. **Access** `plane`.

Give a raw and its labels the same `images`, `canvas` and `count`: plane k of both is then image k.

## Boxes

- A box covers every pixel it touches: its edges, in pixels of **its own image**, are moved outwards to pixel
  boundaries. An edge within 1e-6 px of a boundary is on it. When every number of a table has the same count of
  decimals (up to 12) the table is rounded to that many, and an edge within that rounding of a boundary (at
  most 0.005 px) is on it too, so a 6-decimal box that ends at pixel 463.0008 ends at 463.
- `boxes: instance` fills each box with its 1-based row number in its table (ids restart in every plane; blank
  lines are not counted, rows without area are). `boxes: semantic` fills it with its class id + 1, the 1-based
  position of the class in `classes`.
- Boxes are painted largest first, so where two overlap the smaller one is on top; of two equal ones the later
  row. A pixel carries one value, and a box that others cover completely is not in the plane.
- **Rows without area.** A row whose width or height is exactly 0 is not a box: it covers no pixel. It is left
  out, and the other rows keep their row numbers (a table whose row 7 is such a row has ids 1..6 and 8..). Open
  reads every table and counts these rows; `zero_area_rows` must be that count (default 0), or open raises with
  each such row (table, row number, its numbers) and the number to set. So none is left out unseen, and a zip
  whose tables changed is noticed.
- **No clipping.** A box that reaches past its image by a pixel or more raises at read, with how far. So does a
  box with a width and a height whose two edges fall on one pixel boundary. Tables with boxes that the frame
  cuts are read by `jpeg-yolo-boxes-canvas-i457`.
- A row that is not five fields (a polygon row has more), a class id that is not a whole number, a number that
  is not finite or a negative width or height raises at open with the file and line. So does a class id that
  `classes` does not name, with every id the tables use.
- An image with an Exif orientation of 2..8 whose table has boxes raises: its stored pixels are turned against
  the picture a viewer shows, and this snippet does not turn boxes.
- **The labels are boxes, not masks.** A plane says where a box was drawn, not where an outline is.

## Params

No param needs a look into the files with another tool: each is given by the record, by `harness list` of the
zip, or by this snippet's own errors.

| param | for | how it is chosen |
|---|---|---|
| `images` | every array | Pattern for the JPEGs. Leave it out and the error lists the zip's folders and extensions with their file counts. |
| `tables` | boxes | Pattern for the box tables, chosen from the same error. |
| `boxes` | boxes | `instance` or `semantic`, from what the labels are to say. One raw can have a label array of each. |
| `classes` | boxes | Class names in id order, the first is id 0, from the record or the set's `data.yaml`. The tables hold ids only. Leave it out, or name too few, and open lists every id the tables use with its row count, and the tables of an id that is in three tables or fewer. |
| `zero_area_rows` | boxes | Leave it out first. If the tables hold rows of zero width or height, open lists them and says the number to set. |
| `grey_as_rgb` | images | Leave it out first. A file whose components differ from the first image's raises at read, naming the file and this param; set it to `true` then. Open reads one header, so a mix shows only when a read meets a file of the other kind. |
| `canvas` | every array | `[Y, X]`. Leave it out first: an image that differs from the first image's shape raises at read with its shape and the canvas that holds both. Each image and its boxes sit unchanged at the top left of the plane, 0 beyond. A canvas that is too small raises the same way. |
| `count` | every array | The number of images, from a complete listing. Open raises on another number and says what the patterns match. |

`tables`, `classes` and `zero_area_rows` on an array of images, and `grey_as_rgb` on an array of boxes, raise:
they would say nothing there.

## What `canvas` means

With `canvas` the snippet **adds pixels the files do not hold**: the 0 beyond a smaller image is not data, a
crop can show an image's right or bottom edge with black beyond it, and a crop wholly in the fill is constant.
Nothing is cropped or resampled. Without `canvas` no pixel is added.

## Cost

- **Open**: the zip's directory, the first 64 KiB of the first image and, for boxes, every table, by range in
  the 1 MiB blocks `io` keeps. Tables are small and usually lie together in the zip: the six arrays of the
  example open in 4 MB, four blocks (the directory with the val tables, the train tables, and each split's
  first image). Reading the tables at open is
  what lets class ids and rows without area be checked before any plane is read; a zip whose tables are
  scattered among large members would pay a block per table.
- **Read** of an image plane: that member whole, decoded whole, whatever the region; the last plane built is
  kept, so the c planes of one image cost one read. A label plane: the first 64 KiB of its image (the whole
  member when the frame header comes later). Four test crops of the example cost 2 MB more.
- `harness fetch` caches the zip whole, in pieces of 8 MiB, and every read is then local. Per-member requests
  are avoided on purpose: the example's host limits requests.

## Known limits

- One zip, plain URL. No HTTP directory, no nested zip, no member urls.
- 8-bit baseline or progressive JPEG with one or three components only: no 12-bit, no CMYK, no PNG.
- `grey_as_rgb` goes one way: a grey file becomes three equal channels. A colour file is never reduced to grey.
- Boxes are not clipped and not turned (above). YOLO polygon rows are not read.
- A row with a width and a height that is thinner than the rounding is not a row without area: where its two
  edges fall on one pixel boundary it raises at read.
- Shapes and component counts are not listed at open: an array learns of a second shape, or of the other kind
  of JPEG, when `read` meets it.
- Each plane is a whole image in memory; reading a z range stacks that many. More than 65,535 rows in one
  table raise.
- `canvas`, tables rounded to a fixed number of decimals, empty tables, stored (uncompressed) members, a zip
  without Range support and an Exif orientation were exercised on hand-made zips only; the example has none of
  them.

## Tested on

`zenodo-6768583-mouse-intestinal-organoids-yolo`: one 194 MB zip, every member deflated.
`OrganoidDataset/{train,val}/images/Image<n>.jpeg` and `.../labels/Image<n>.txt`, 756 and 84 pairs.

Read from every file, with a script that does not use the snippet:

| | train | val |
|---|---|---|
| images, all 8-bit baseline 960x1280, no Exif | 756 | 84 |
| three components / one component | 300 / 456 | 31 / 53 |
| rows in the tables | 20,596 | 2,469 |
| rows per class id 0 / 1 / 2 / 3 | 10,627 / 4,962 / 2,966 / 2,041 | 1,295 / 548 / 401 / 225 |
| rows of zero width | 1 (`Image18.txt` row 67) | 1 (`Image710.txt` row 7) |
| empty tables, boxes past the image | 0, 0 | 0, 0 |

- Both rows of zero width are 0 px wide and 1 px high. The numbers are written in full, and all 92,260 box
  edges lie on pixel boundaries (within 1e-12 px).
- The three-component files are grey pictures too, apart from the label of a burnt-in "1000 um" scale bar: in
  the four looked at, R, G and B differ in 838 to 1,442 pixels, all within a 72 px wide box at that label.
- **Every plane was compared.** All 840 image planes read through the snippet (the harness loader, the example
  binding) equal a separate `imagecodecs` decode of the same member, a one-component file in each of the three
  channels; all 1,680 label planes equal a separately written rasteriser (a z-buffer by box area); region reads
  equal the same cut of the whole plane. 23,063 boxes are painted and none is hidden altogether.
- The planes the issue names, read in its order by range from zenodo.org: train plane 0 (`Image0.jpeg`, three
  components) then plane 378 (`Image46.jpeg`, one component); val labels plane 64 (`Image758.txt`, 34 ids) then
  plane 57 (`Image710.txt`, 32 ids of 33 rows, id 7 absent).
- `harness smoke`, `harness crop --n 4` (4 crops made, boxes on organoids in the previews) and `harness describe
  --binding --planes 8` pass on the example binding.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
