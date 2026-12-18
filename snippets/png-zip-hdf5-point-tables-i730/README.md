# png-zip-hdf5-point-tables-i730

Reads a set of **PNG images** that are members of a zip, one image per z plane, and, as its label form, the
**points that one small HDF5 file per image holds for it**, marked on the image's grid. Written for BCData
(Ki-67 stained breast tumour sections with the centres of positive and negative tumour cells), whose zip holds

```
BCData/images/<split>/<id>.png                      640 x 640 RGB
BCData/annotations/<split>/positive/<id>.h5         dataset "coordinates", int64, shape (N, 2)
BCData/annotations/<split>/negative/<id>.h5         the same, for the other class
```

The label is a points table, not a mask: it says where each cell's centre is, not which pixels the cell covers.
N differs from file to file, and a file may hold no point at all. `jpeg-png-zip-rgb-glob` reads the same
images but has no label form; `hdf5-dataset-zip-glob-i436` reads the tables as if they were images
(`[402, 32, 2]`), which is not a label of a 640 x 640 plane.

## Image form: `urls: [<zip url>]`, `params.glob`

- **URLs.** Each url names one zip: a plain `<zip url>`, or `<outer zip url>::<inner zip member>` for a zip
  inside another. Several urls are concatenated in binding order; a zip named twice raises. The url is the zip
  and the images are chosen by a param, so that the harness's own `fetch` and `stage` take the zip in a few
  large requests instead of one per image.
- **`glob`** (needed). An `fnmatch` pattern over the zip's member names (`*` also crosses `/`) that matches the
  images. Every match is one z plane, sorted by member name as strings (`0.png`, `1.png`, `10.png`,
  `100.png`, ...). Left out, or matching nothing, it raises with the zip's file counts by folder and
  extension, from which the pattern is written. A match that is not a PNG raises, naming it.
- **`count`** (optional). The number of planes the array must have; open fails on another number.
- **Array.** `zcyx` for RGB PNGs (c 0..2 = R, G, B), `zyx` for grey ones; `uint8` or `uint16` as the PNG's bit
  depth. z is the image, also when there is only one; it is a stack of independent images, not depth. Palette
  PNGs and PNGs with alpha are refused with their colour type.
- **One size per array.** `open_array` reads the header (IHDR) of the first image only; nothing is decoded. An
  image whose height, width, samples or bit depth differ raises when its plane is read, naming the file and
  both sizes: narrow `glob` to the images of one kind and bind the others as arrays of their own.
- **Access** is `plane`: a region costs decoding its whole image; the last decoded image is kept. The zip is
  read by range where `io.open` can (its directory at open, an image's bytes when its plane is read); a
  deflated inner zip is staged whole with `io.fetch`.
- **Voxel size** is `None`: a PNG's pHYs chunk is a print size, and the tables state none.

## Label form: the same `urls`, `glob` and `count`, plus `points`, `key` and `order`

- **`points`** names each image's table: a member name of the same zip with `{stem}` for the image's file name
  without its folder and extension. `BCData/annotations/train/positive/{stem}.h5` gives
  `BCData/annotations/train/positive/165.h5` for `BCData/images/train/165.png`. One label per folder of
  tables, so one per class. Every image must have its table: one without raises at open with the names looked
  for and the zip's file counts by folder and extension, from which the template is corrected.
- **Planes.** The images of `glob`, in the same order as the image form, so plane k of the label is the
  annotation of plane k of a raw bound with the same `urls` and `glob`. Pairing is by name, never by position
  in a second listing. The label is `zyx` `uint8` with the first image's height and width. When a plane is
  read, its own image's header is read too and must have that size (the same error as in the image form).
- **`key`** (needed) is the HDF5 path of the table's dataset, the same in every file (`coordinates`). Left
  out, or not in the file, open fails and lists the first table's datasets of numbers with dtype and shape;
  the key is one of them.
- **Table.** A dataset of numbers with shape (N, 2), one row per point. A dataset without elements, whatever
  its shape, is an image without points: its plane is all 0 (BCData writes such a table as shape `(0,)`,
  `float64`). Any other shape raises with the file's datasets. Floats are floored; a value that is not finite
  raises.
- **`order`** (needed): `xy` when the first column is x (the pixel column, from the left) and the second y (the
  pixel row, from the top), `yx` when the first is y. Nothing in an (N, 2) table says which, so the binding
  states it; see *Choosing the params*.
- **Placement.** Coordinates count pixels from 0: a point marks pixel `(row, column) = (y, x)`. A point
  outside the image raises when its plane is read (the first plane's when the array is opened), with the count
  and the first such row: the table is then not in this image's pixels, or `order` is the wrong way round.
- **Values.** 1 at a pixel that holds a point, 0 elsewhere. 0 is "no point here", not background. Two rows
  that name the same pixel mark it once, so a plane can have fewer marked pixels than its table has rows.
- **`radius`** (default 0) also marks every pixel whose centre is within that many pixels of a point's pixel
  (a disc 2r + 1 across, cut at the border; discs of near points merge), for a consumer that needs more than
  one pixel per point. The tables state no size: a disc is a drawing aid, not a cell.

## Choosing the params

None needs another tool. `glob` and `points` come from the zip's listing (`harness list <zip url>`; a `glob`
left out or matching nothing, and a `points` that names tables the zip does not hold, list the zip's folders).
`key` comes from the error that lists the first table's datasets. `count` is the number of images in the
listing.

`order` is the one choice the files do not make. Where the images are not square, the wrong order puts points
outside the image and raises. Where they are square, as BCData's are, take it from the dataset's own loader,
or look at the image under the points read each way: read a label plane with `xy` and with `yx` and compare
the raw's brightness at the marked pixels. For BCData the answer is `xy` (below).

## Known limits

- **Sizes and tables are checked at read, not at open.** Open reads the first image's header and the first
  table. `harness smoke` reads plane 0 only, so an image of another size or a malformed table further on shows
  when its plane is read (`harness crop`, `stage`, `describe --binding`). The example's planes were all read.
- One class per array: the label is 0 and 1. A set that keeps its classes in folders is bound as one label per
  folder; classes kept as a third column are not read.
- One table per image, named from the image's stem alone: `{stem}` is the only placeholder, so an array holds
  the images of one folder (one split) when the tables' folder names the split.
- A table of exactly two points stored as (2, 2) is read as two rows; nothing can tell a transposed table of
  two rows from it.
- 8 and 16 bit grey and RGB PNGs. Palettes, alpha and a transparent colour (tRNS) are refused.
- Nested zips, several urls, grey and 16 bit PNGs, float tables, `yx`, `radius` and the refusals were run on
  synthetic zips, not on real data.

## Tested on

`bcdata-ki67-breast-tumor-cells` (examples/): `BCData.zip` behind a Google Drive download link, 853,879,248
bytes, 4,029 entries: 1,338 images, 2,676 tables and 15 folders, every file deflated. The tables are the first
1.5 MB of the zip, the images follow.

- **Tables.** All 2,676 were read. Each holds exactly one dataset, `coordinates`, with no attributes. 2,673
  are `int64` (N, 2), N from 1 to 398; three (`test/positive/367.h5`, `378.h5`, `379.h5`) are `float64` of
  shape `(0,)`, images without a positive cell. 181,074 rows in all: train 33,058 positive and 60,780
  negative, validation 7,701 and 14,103, test 21,864 and 43,568. Both columns run from 0 to 639, so the
  coordinates count from 0 and none is outside its image. 424 rows repeat a row of their own table.
- **`order: xy`.** Taken from the data, on all 1,338 images. The mean of R, G, B under the positive points is
  30.0 (train), 31.9 (validation) and 32.0 (test) of 255 with the tables read as x, y: the dark brown Ki-67
  positive nuclei. Read as y, x it is 143.1, 132.3 and 139.1, the same as with x mirrored (144.9, 134.0, 140.6)
  or the points moved 40 px down (143.0, 130.4, 138.1), which is the tissue at large. In each of the 1,283
  images with five or more positive points the image is darker under x, y than under y, x. The negative points
  (pale blue nuclei) say the same more weakly: 145.8, 142.7 and 139.1 as x, y against 157.1, 150.8 and 149.7 as
  y, x, darker in 1,025 of 1,333 images. Rings drawn at the points of `test/165.png` sit on its six brown and
  nineteen blue nuclei as x, y and on empty background as y, x. In 1,462 of the 2,663 tables with more than one row the
  rows are sorted by their second column, as points listed from the top of the image down are.
- **Every plane was read**, through the snippet and the harness's `io`, by range from the Drive link
  (the whole zip, 854 MB). All 1,338 images decoded with the array's shape and dtype (`uint8`, 3 x 640 x 640),
  and every twentieth
  (69) equals the decode of an independent decoder (pypng), whole and on a 256 x 256 region of one channel. All
  2,676 label planes equal a plane painted from a plain h5py read of the image's own table, whole and on a 256 x
  256 region: 62,553 marked pixels for the 62,623 positive rows and 118,097 for the 118,451 negative ones (the
  424 repeated rows mark their pixel once); the three empty tables give planes without a point.
- **Harness.** `smoke` ok from an empty cache: raws `[803, 3, 640, 640]`, `[133, 3, 640, 640]` and `[402, 3,
  640, 640]`, six labels of the same planes, 6,629,840 bytes fetched; its only warnings are that the labels'
  dtype `uint8` is not the record's `int64`, which is the tables' dtype. `crop --n 8` wrote 8 crops (5 from
  train, 3 from validation), each with points of both classes (5 to 17 positive, 1 to 49 negative), and
  `preview` drew them. `verify` on the issue's record block reports only `crop.json has no licence` for each
  crop: that block has no `license`.
- The dataset page (`sites.google.com/view/bcdataset`) could not be reached from the job's sandbox, so the
  column order rests on the data above, not on the page's loader. Voxel size: the snippet reports none,
  the tables state none and the record's is null.

The snippet's own behaviour was tested with zips written for the purpose: the regions `read` is asked for
(steps, reversed and empty slices, negative and out-of-range indexes), grey 16 bit images, tables of whole
numbers, floats, `(0,)` and `(0, 2)`, both orders, `radius` at the border, several urls, a nested zip opened
and staged, and the refusals above. Those tests are not part of the snippet directory. The example binding's
`snippets_commit` is the commit before this snippet's own (a binding can't name the commit that adds it); a
binding written by the worker names a commit that contains the snippet.
