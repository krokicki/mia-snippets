# jpeg-zip-csv-listed-class-canvas-i1070

The grey JPEGs that a CSV table inside a zip lists, one image per z plane on a canvas the binding gives (`zyx`
uint8), and the class name the table gives each image as a label on the same planes (`zyx` uint16).

Written for `seanoe-73002-uvp5-plankton-morphocluster` (issue #1070): one zip of 6.08 GB with 1,588,120 UVP5
vignettes in 256 hashed folders (`00/` to `ff/`) and four tables at its root (`training.csv`, `validation.csv`,
`unlabeled.csv`, `morphocluster.csv`; header `label,image_fn`). The folders separate nothing: the tables are the
splits and hold the classes. No other snippet takes its images from a table of member names or paints a class
from one, and the glob snippets either read every matched image's header at open
(`jpeg-zip-grey-canvas-glob-krokicki-91`: 1.9 GB in 20 minutes for one folder, not opened) or need a canvas that
holds every image (`jpeg-zip-canvas-glob`).

## What it reads

- **url**: one, the zip. No `::`.
- **the table** (`table`, a member of the zip): UTF-8 CSV whose first line names the columns. `image_fn` is the
  member name of an image (`fe/65341786_t_m119_009_7227.jpg`), `label` its class name, which may be empty. The
  columns are found by name; others are ignored. Every row must name a member of the zip, and none twice.
- **the planes**: the table's rows in the table's order. Plane k is data row k, line k + 2 of the file. Nothing
  is sorted and no glob is used.
- **an image**: a JPEG of 8 bits a sample with one component, or with three that hold a grey picture (grey
  stored as RGB). The plane is its luminance (Y) component, which the decoder gives without colour conversion
  and which is the value R, G and B share in such a file. Anything else (4 components, 12 bits, not a JPEG)
  raises and says what the file is.
- **the raw** (no `classes`): `zyx`, `(rows, canvas height, canvas width)`, `uint8`. Plane k is image k
  unchanged at the top left of its plane, rows 0 to h-1 and columns 0 to w-1, and 0 beyond.
- **the label** (`classes` given): `zyx`, same shape, `uint16`. Plane k holds the id that `classes` gives row
  k's class name over the height x width of image k and 0 beyond; a row with an empty label cell gets 0. The
  size comes from the image's frame header; the label decodes nothing.
- **an image larger than the canvas** is met when its plane is read. With `larger: error` (the default) the
  read raises and names the image, its plane and its size; with `larger: empty` the plane is 0 in the raw and
  in the label.
- `access` is `plane`; `voxel_size_nm` is None (a JFIF density is a print size, and the table states none).

`open_array` reads the zip's directory (through `io.list`, shared by all arrays of a job), the table, and the
frame header of the first image. No other image is touched until its plane is read: `read` fetches the member
of each plane it is asked for with `io.fetch`, which is one request for the member's local header and data
together, and returns the region asked for. The last plane is kept, so the patches of one image cost one
request and one decoding; a label and its raw fetch the same member, which the second finds in the cache.

## Params, and how each is chosen

None needs `harness describe`: bind without a param and the error of `harness smoke` says what the zip offers.

- `table` (needed): the member name of the table. Without it, or with a name that is no member, the error
  lists the zip's `.csv`, `.tsv` and `.txt` members (`['morphocluster.csv', 'training.csv', 'unlabeled.csv',
  'validation.csv']`). A table without an `image_fn` column raises with its header line; a row that names no
  member raises with the count, examples and what the zip's JPEG members are named like.
- `canvas` (needed): `[height, width]` of every plane. The sizes are in the images' frame headers only, so no
  open reads them all. Bound without it, open fetches 256 images evenly spaced through the table's rows (about
  10 s, 1.3 MB) and fails with e.g. `of the table's 392101 images, 256 evenly spaced through its rows were
  measured ...: heights 43 to 895 (median 73, 90% up to 109, 99% up to 253), widths 87 to 672 (median 98, 90% up
  to 101, 99% up to 360); 234 fit [128, 128], 252 fit [256, 256], 254 fit [512, 512], 256 fit [1024, 1024]; the
  tallest of them is 4d/65641340_t_msm049_023_11660.jpg (895x672), ...`. Choose the canvas from that: one that
  holds the bulk of the images keeps the planes from being mostly 0, one that holds the largest loses nothing.
- `larger` (optional, default `error`): `empty` where the canvas is meant to hold most images and not all. The
  measure is a sample, so with `error` an image that was not measured can end a crop job when its plane is
  drawn.
- `classes` (on a label): class name -> id, 0 to 65535. Every name the table holds needs an entry; names it
  does not hold are allowed, so one mapping serves the tables of several splits. 0 leaves a name's images
  unlabelled; two names may share an id. Bind with a mapping that lacks a name (`{x: 1}`) and the error lists
  every class name of the table with its number of rows (`'Annelida_Polychaeta' (13), 'Appendicularia_body'
  (7), ...`). A table whose label cells are all empty (`unlabeled.csv`) raises: bind it as a raw without a
  label. The label takes the `table`, `canvas` and `larger` of the raw it pairs with.

## What the example was tested on

The example binds `training.csv` (392,101 rows) and `validation.csv` (196,019) each as a raw and its label,
with the 65 class names both hold as ids 1 to 65 in sorted order, and `unlabeled.csv` (1,000,000) as a raw
alone: three tables that share no image and together name every JPEG of the zip. Canvas `[256, 256]`, `larger:
empty`.

Looked at while the snippet was written:

- the zip's directory: 1,588,124 members, all deflated, 134 MB to read; the four tables, compared with it and
  with each other (no image named twice in a table; no row without a member; `morphocluster.csv`'s 1,179,619
  rows name 194,290 images of `validation.csv` and 985,329 of `unlabeled.csv`, with 280 class names);
- 1,500 images drawn at random from the whole zip and the 60 largest files: all baseline JPEGs of 3 components,
  8 bits, R = G = B at every pixel, and the Y component equal to them. Heights 43 to 859 (median 73), widths 87
  to 420 (median 98) in the random draw; 99.0% fit `[256, 256]`, 91% `[128, 128]`. The largest files are whole
  camera frames, 1947x2556;
- read back through the snippet and compared with a separate decode of the same member: plane 0 of
  `unlabeled.csv` (`83/65338320_t_m119_014_10178.jpg`, 103x96, the record's sample) and then plane 0 of
  `training.csv` (`fe/65341786_t_m119_009_7227.jpg`, 79x96, a second folder), whose label is the id of
  `Retaria_Acantharea` over 79x96 and 0 beyond; 150 random planes of `training.csv` from 110 folders with
  their labels (4 of them larger than the canvas, and empty in both); planes of `validation.csv`; plane 2 of
  `training.csv` (`22/65342303_t_m119_009_2112.jpg`, 1947x2556), which is empty with `larger: empty`, raises
  with `larger: error` and reads whole with `canvas: [1947, 2556]`; a plane of `morphocluster.csv` with a
  mapping of its 280 names;
- `harness smoke` on the example: ok, 148 MB (the directory and three tables), 37 s from an empty cache.
  `harness crop --n 8`: 8 crops, 36 kB fetched beyond the open.

## Known limits

- **The sizes are not known at open.** With `larger: empty` about 1% of this deposit's images are left out by
  canvas `[256, 256]`, and they are its largest objects, among them classes of large animals (the first rows of
  `training.csv` are `Mollusca_Cephalopoda` frames of 1947x2556 and 529x1424). A plane left empty is not told
  apart from the table: the shape counts every row.
- **The 0 beyond an image is not data**, and it is black beside vignettes whose own background is white. The
  median image (73x98) fills 11% of a 256x256 plane. The label says where the image is: it is nonzero exactly
  over the image's height x width (for a class with a nonzero id).
- **The label is a class of the whole picture**, painted as a rectangle. It outlines no object: the background
  around the object carries the id, and so does the legend that these vignettes have burned in at their lower
  edge (a scale bar and two lines of text, the sample's name among them).
- **No pixel size.** The burned-in scale bar is pixels of the picture, not metadata; the snippet does not read
  it and reports None.
- **Luminance only.** A three-component JPEG that is really coloured is read as its Y component, without a
  warning; this snippet is for grey pictures.
- **One request per plane.** A plane costs its member, 4 kB at the median and up to 2.5 MB for a whole frame,
  which is fetched even when `larger: empty` then leaves the plane 0 (the size is in the member). About 30
  images a second came from this host with 8 requests at once, 7 a second one after another.
- **The directory of a large zip is held in memory**: 1.6 million members take about 1.2 GB in the harness, once
  for all the arrays of a job, and 20 s to read.
- **Row order is the table's.** A table that changes changes the planes; the shape shows the number of rows.
