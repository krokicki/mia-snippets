# png-zip-csv-points-coco-boxes-krokicki-288

Reads RGB PNG images from one zip, one image per z plane, and two kinds of annotation of those images as labels
on the same planes: the **points** of one CSV table per image, and the **boxes** that MS COCO JSON files of the
zip hold for them. Written for "Data for: Deep-Learning based StomaDetector for Maize Leaf Imprints" (Mendeley
Data 2bfcpc6bpj, `data.zip`): 250 brightfield images of maize leaf imprints, each with the centres of its stomata
in a CSV and their bounding boxes in the COCO file of its split.

The catalog's point readers take one table for all images or headerless `x y class` lines, and its one COCO box
reader (`svs-coco-boxes-i308`) takes one image per array, which would make 250 raw and 250 label entries here.

## What it reads

```
data.zip
  data/images/imNNN.png             the images: 8 bit RGB, 2448 x 1920 pixels (im000 to im249)
  data/annotations/imNNN.csv        the stomata of image imNNN, one row each
  data/splits/{train,val,test}.json MS COCO: the boxes of the 150, 50 and 50 images of each split
  data/dataset.csv, data/splits/*.csv   not read (image_type per image; the image names of each split)
```

- **The url** is the zip: a plain URL read by range, or `<outer zip>::<inner zip member>`. Exactly one url; it
  takes no glob url. The files inside the zip are chosen by the params.
- **An image** is an 8 or 16 bit PNG with colour type RGB or RGB with alpha. The array is `zcyx`, c being red,
  green, blue as stored; an alpha sample is dropped. Every image that `images` matches is one z plane, in the
  order of the member names sorted as strings. The planes are separate fields of view, not a volume.
- **The size** (height, width, bit depth) is the first image's PNG header. The other headers are not read at
  open: each would cost one of `io`'s 1 MiB blocks, 250 MB for this zip. An image of another size or depth raises
  when it is read and names itself. A COCO entry states its image's size, which must be the array's.
- **A points table** (`params.points`) is a CSV with a header row and one row per point. `params.x` and
  `params.y` name the columns that hold the pixel column and the pixel row, counted from 0. A table belongs to the
  image of the same file name without folders and extension (`annotations/im209.csv` to `images/im209.png`). In
  this dataset:

  ```
  label,plant_id,x_slc,y_slc,slc_size,xmin,ymin,xmax,ymax
  S_i,1,1889,61,320,0,0,0,0
  S,5,563,86,320,0,0,0,0
  ```

  `x_slc`, `y_slc` are the centre of a stoma; `label` is `S` or `S_i`; `plant_id` is the row's number in its
  file; `slc_size` is 320 and `xmin` to `ymax` are 0 in every row of every file.
- **A COCO file** (`params.boxes`) is a JSON object with `images[]` and `annotations[]`. An entry of `images[]`
  belongs to the image whose file name is its `file_name`; the boxes of that image are the `annotations[]` of the
  same file whose `image_id` is the entry's `id`, in file order. Only `bbox` and, for `ids: semantic`,
  `category_id` are read; `segmentation` is not.
- **A label** is `zyx` uint16 on the raw's planes, 0 where nothing is annotated.
  - Points: each point marks its pixel `[y, x]`, or with `radius: r` every pixel within r pixels of it. Of two
    points that reach one pixel the nearer one is kept, the earlier row of two equally near.
  - Boxes: `bbox` is read as COCO's `[x, y, width, height]` and fills the pixels `[y, y+height) x [x, x+width)`;
    a fractional edge is moved outwards and a box over the image's edge is cut there. A box without width or
    height has no pixel. Boxes are painted largest first, so where two overlap the smaller is on top, the later
    one of two equally large.
  - `ids: instance`: a point holds its 1-based number among the rows of its table, a box its 1-based number
    among its image's annotations (not the annotation's `id`, which runs over all images). The numbers restart in
    every plane.
  - `ids: semantic`: a point holds the position of its `class_column` value in `classes`, from 1
    (`classes: [S, S_i]` gives 1 for `S` and 2 for `S_i`); a box holds its `category_id`, the file's own id.

`open_array` reads the zip's directory, the first image's header and, for a label, every table or the JSON files
(they lie together at the end of this zip: 1.6 MB with the directory, for all three arrays of the example).
`read` inflates and decodes the image of each plane it is asked for, so `access` is `plane`: a PNG is one
deflate stream and cannot be entered at a row. A label plane is painted from the annotations held in memory and
costs no bytes.

## Params and how each is chosen

None needs `harness describe`: every one is chosen from `harness list <zip url>` or from the error this snippet
raises at open (`harness smoke` shows it). A label takes its raw's `images` and `count`, so both hold the same
planes in the same order.

| param | chosen from |
|---|---|
| `images` | The folder of the images in the zip's listing, e.g. `data/images/*.png`. Without it, or when it matches nothing, the error lists the zip's folders with the number of files of each extension. It must match one folder: two images of one file name raise. |
| `count` | The number of planes smoke reports for the array, stated so that a changed zip is noticed. |
| `points` | Selects the points label: the pattern of the tables, e.g. `data/annotations/*.csv`. Every image needs exactly one table of its name; an image with none or several raises and says which folders the pattern matches. |
| `x`, `y` | The columns of the pixel column and the pixel row. Without them, or with a name the table does not have, the error lists the columns of the first table (`label, plant_id, x_slc, y_slc, slc_size, xmin, ymin, xmax, ymax`). Which pair is the position is read from the rows: here `xmin` to `ymax` are 0 everywhere and `x_slc`, `y_slc` run over the image. A value that is not a whole number or lies outside the image raises. |
| `boxes` | Selects the boxes label: the pattern of the COCO files, e.g. `data/splits/*.json`. When the images are split over several files the pattern takes them all: every image needs exactly one `images[]` entry. An image with none raises and says which files the pattern matches and how many images they name; one with several raises too. |
| `ids` | `instance` or `semantic`, in both label forms; a missing value raises and says what each does. |
| `class_column`, `classes` | Points with `ids: semantic` only. The column of the class, and its values in the order of their ids. A missing or unknown column lists the columns; a missing or incomplete `classes` states every value the tables hold with its number of points (`'S' (10063 points), 'S_i' (730 points)`). |
| `radius` | Optional, points only; 0 by default: a point marks its one pixel. It is a mark size the binding chooses, not the size of an object: the tables state positions only. |

For boxes with `ids: semantic` an annotation whose `category_id` is not an id of its file's `categories[]`
raises and lists them. A raw with a label's param, a label with both `points` and `boxes`, or boxes with a
points param raise and say where the param belongs.

## What was checked on this dataset

All 250 planes of the three arrays of the example binding were read through the snippet; the tables and JSON
files were extracted and read separately.

- **Images.** Every image decodes to 3 x 1920 x 2448 uint8, values 0 to 255 over the set; in none are the three
  samples equal. im000, im082 and im209 are identical to a second decoding with another PNG decoder (pypng).
  im082 has values 43 to 255, mean 240.5, as the record's sample.
- **Points.** Every plane equals a plane painted separately from its CSV: 10,793 marked pixels, 10,063 `S` and
  730 `S_i`. All 250 tables have the same header; every `x_slc` (15 to 2438) and `y_slc` (3 to 1919) is a whole
  number inside the image; no two rows of a file share a pixel.
- **Boxes.** Every plane equals a plane from a separate painter (per pixel the smallest box, the later of
  equals): 10,793 boxes (6,546 train, 2,202 val, 2,045 test), all whole numbers, none past the image's edge,
  10.4% of all pixels. One box has no width and height and leaves no pixel (val.json annotation 51, the 51st of
  im003.png, `bbox [1543, 1919, 0, 0]`), so id 51 is missing from that plane. `categories` is
  `[{id: 1, name: Stoma}]` in train.json and val.json and `[{id: 1, name: S}]` in test.json.
- **x is the column and y the row, from the top left.** Laid over im003 and im209, each point sits on the pore of
  a stoma and each box frames one; the boxes that the image's border cuts are those of stomata it cuts.
- **The tables and the COCO files describe the same stomata in the same order.** Each image has as many rows as
  annotations, and each point lies in the box that carries its own number (10,792 of 10,793; the other is the
  empty box), within half a pixel of the box's centre. So with `ids: instance` id k of a points label and id k of
  the boxes label of a plane are one stoma. Read with `ids: instance`, every point of all 250 planes holds its
  row's `plant_id`.
- **`S` and `S_i`.** The files do not say what the two values mean, and nothing was found that does. 461 of the
  730 `S_i` boxes touch the image's border against 815 of the 10,063 `S` boxes, and the four `S_i` of im209 are
  stomata cut by the border, which fits "incomplete"; 269 `S_i` boxes lie inside the image. The COCO files keep
  no such difference: both are category 1.

## Limits

- **Voxel size is `None`.** Of the four PNGs whose chunks were looked at, im000, im003 and im209 carry a `pHYs`
  chunk of 3779 pixels per metre (96 dpi), beside the `gAMA`, `cHRM`, `bKGD` and `tIME` chunks that an image
  tool writes, and im060 has none. That is a print density, not the microscope's calibration (it would make a
  pixel 265 um at a 10x objective), so the snippet does not read it.
- **Points are positions, boxes are boxes.** A points plane is nearly all 0, and 0 means "no stoma centre here".
  A filled box is where a rectangle was drawn around a stoma, not the stoma's outline. Whether either may be
  called `instance` or `semantic` is the binding's decision.
- **Which split an image is in is not kept.** `data/splits/*.json` together cover every image once; one split
  alone is bound with an `images` pattern that matches its images only, which these file names do not allow.
- An image without rows or without annotations is an empty plane, not an error.
- `bbox` is read as `[x, y, width, height]` only. Corner boxes `[x1, y1, x2, y2]` would not fail by themselves
  (they give boxes as wide as their `x2`), so check the widths in the file before binding another dataset. In
  this dataset no box reaches the last column or row (`x + width` is at most 2447, `y + height` at most 1919),
  which suggests they were written from inclusive corners; the label follows COCO and does not add the pixel.
- At most 65,535 points or boxes per image, and category ids up to 65,535 (uint16).
- One zip per array; all images of an array must have one size and bit depth. Grey and palette PNGs, points with
  fractions, tables without a header, polygons and RLE masks are not read.
- 16 bit and RGBA PNGs, a nested zip, `radius`, fractional and overhanging boxes and `ids: semantic` boxes were
  tested on synthetic files only.
- A plane costs its whole image, 5 to 8 MB of this zip (7 of `io`'s 1 MiB blocks); all 250 planes are 1.50 GB,
  read in a little over two minutes. A job that fetches every binding url whole takes the same 1.50 GB.

## Example

`examples/mendeley-2bfcpc6bpj-stomadetector-maize-imprints.yaml`: all 250 images as one raw
(`zcyx` 250 x 3 x 1920 x 2448), their stoma centres as a points label holding the table's `label` (1 `S`,
2 `S_i`) and their boxes as an instance label. The zip is read from the S3 address of the record's sample urls;
the record's `download_url` on data.mendeley.com answers 403. The example binding's `snippets_commit` is the
commit before this snippet's own (a binding can't name the commit that adds it); a binding written by the worker
names a commit that contains the snippet.
