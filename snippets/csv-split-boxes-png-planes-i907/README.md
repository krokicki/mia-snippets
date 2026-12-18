# csv-split-boxes-png-planes-i907

Reads the boxes of **a split's CSV table** as a label stack: `zyx`, `uint32`, each row's box filled on the z
plane of the PNG file that the row's `filename` names. The image stacks are kept as one PNG per z plane, and the
label's planes are those files in the order in which the raw array's snippet takes them.

It was written for the S3D dendritic spine dataset (Zenodo 17335417, one zip): 159 two-photon volumes
`s3d_fov<NNN>_tp<1|2>` of 5 to 71 layers, one PNG of 512 x 512 per layer, in three folders `S3D/train/`,
`S3D/valid/` and `S3D/test/`, and one table per folder in `S3D/annotations/`:

```
id,filename,xmin,ymin,xmax,ymax                       train.csv (10,585 rows), valid.csv (1,136 rows)
2,s3d_fov006_tp1_layer007.png,328.6470108829583,253.18842297060263,343.8412973179508,268.3827094055952
4,s3d_fov006_tp1_layer007.png,498.5577706535621,55.89364748333723,512.0,74.47030919854859

filename,xmin,ymin,xmax,ymax,id                       test.csv (883 rows)
s3d_fov001_tp1_layer006.png,230.0,479.0,243.0,490.0,3
```

A row is one box around a dendritic spine on one layer; `id` is the spine's number in its volume, the same on
every layer the spine is boxed on (depth tracking).

Why the snippets that draw table boxes on image planes did not fit:

- `png-zip-csv-path-boxes-krokicki-124` reads headerless tables `path,x1,y1,x2,y2,class` (its error is in
  issue 907).
- `csv-filename-boxes-plane-files-i891` reads the table of one stack with these column names. On these urls
  it reads `valid.csv` and `test.csv` over their whole folders, but it refuses `train.csv`, whose row 10580 has
  the id `-1`; it raises on a table that holds more stacks than the urls name, so one volume of a split cannot
  be bound; and it takes the four numbers as corner pixels, both included, where these are edges (a box of
  `230.0 .. 243.0` is 14 columns there and 13 here).

## What it reads

- **URLs.** First the table: a plain url or a zip member, one file, not a glob (a deflated member is staged
  whole). Then the image files, written **exactly as the raw array's `urls`**: a zip member glob
  `<zip url>::<pattern>`, a directory glob `<dir url>/::<pattern>`, or plain urls. This snippet takes globs
  (`fnmatch` syntax, expanded with `io.expand`).
- **Planes.** The image files the urls stand for, the urls in binding order and each glob's files sorted by
  name: the order of `png-zip-grey-glob-krokicki-92` (without `skip`) and of the other one-file-per-plane
  readers. Nothing is left out or reordered, so with the raw's urls plane `z` of the label is plane `z` of the
  raw. A file named twice raises.
- **The array is what the urls name**: a split's whole folder (`S3D/valid/*.png`, 551 planes of 22 volumes one
  after the other), or one volume (`S3D/valid/s3d_fov112_tp2_layer*.png`, 21 planes), or several globs.
- **Table.** UTF-8, comma-separated, with a header (a BOM and CRLF line ends are read; blank lines are
  skipped). The columns are found by their headers, in any order, other columns ignored:
  - `filename`: the image file the row is on, by its name without folders;
  - `xmin`, `ymin`, `xmax`, `ymax`: the box's edges in pixels of that image, x across (columns) and y down
    (rows);
  - `id`: a whole number, the object's track number (`3` or `3.0`).
- **Rows of other files.** A table of a split holds the rows of every stack of the split. A row whose file is
  not among the array's image files is left out **only when that file is found beside them**: in the zip's
  directory, in the folder of an image member, or in the index of a globbed directory. A row whose file is in
  neither place raises, because a dropped row could then not be told from a row of other images (the table of
  another split, a mistyped glob). Plain urls have no listing, so there every row must be on a file of the urls.
- **An array without rows raises.** When no row lies on an image file of the urls (a volume that the table
  does not mention, bound on its own), the error lists the stacks the table has rows for. Inside a wider array
  such planes are background.
- **Boxes.** The four numbers are edges, not pixel indices: pixel `i` spans `i` to `i + 1`, and a box holds
  every pixel that its inside reaches into, columns `floor(xmin)` to `ceil(xmax) - 1` and rows `floor(ymin)` to
  `ceil(ymax) - 1`. Whole numbers `230.0 .. 243.0` give columns 230 to 242; `328.65 .. 343.84` gives 328 to
  343; `xmax 512.0` ends at the last column, 511. The two edges of an axis are taken in either order. A box
  that reaches over the edge of the plane keeps its part inside (`xmin -1.06` starts at column 0); one that
  lies wholly outside raises, because the table is then not of these images, and so does one without width or
  height.
- **Values.** A box is filled with **`id + 1`**. The ids start at 0, which is background in a label, so every
  id is moved up by one; the label value `v` is the table's id `v - 1`. In S3D the ids are counted anew in
  every volume, so a spine has one value on all the layers of its volume, and the same value in two volumes is
  two spines. A row with a **negative id** (`-1`: a box without a track; `train.csv` has one) gets a value of
  its own: the first after the table's largest, the next such row the one after, in table order. Values are
  taken over the whole table, so a box has the same value whichever image files are bound.
- **Overlap.** Where boxes of one plane overlap, the smaller one is on top (of two of equal area, the later
  row). A plane without rows, and every pixel outside the boxes, is 0.
- **Grid.** The table states no image size. The planes' height and width are read from the IHDR chunk of the
  **first image file**, which must be a PNG; any other file raises with its first bytes. Only that one file is
  opened; the raw's snippet is the one that reads the others, and it refuses a file of another size.
- **Array.** `zyx` also for one file, `uint32`, access `plane`: the boxes are in memory after open, so a whole
  plane costs no more than a part of it and the harness can look over a plane for its few boxes.
  `voxel_size_nm` is `None`: a table of pixel boxes states none.

## Choosing params

There are none. The binding chooses the urls:

- the table of a split, from the zip's listing (`harness list <zip url>`);
- then the urls of the raw array, copied unchanged: the split's folder, or the glob of one volume.

Nothing has to be known about the files beforehand, and `harness describe`'s format parsers are not needed.
What does not fit is said by the error that `harness smoke` shows:

- a table without the columns lists the table's columns, each with its first row's cell;
- rows whose file is neither among the urls nor beside them are listed, with the first and last image file the
  urls stand for (the table of another split);
- an array on which no row lies lists the stacks the table has rows for, as
  `'s3d_fov006_tp1_layer*.png' (22 files)`: the file names with their last number left out;
- a glob that matches nothing lists the zip's folders with their file counts;
- a first image file that is not a PNG is named with its first bytes.

## What open and read cost

- **Open:** the table (78 to 762 kB in S3D), the zip's directory (once per job, kept by the harness), and the
  first image file: a deflated member is staged whole (about 0.4 MB), the same file that the raw's snippet
  stages when it opens.
- **Read:** nothing. A region is painted from the boxes in memory; only the boxes that the region touches are
  drawn.

## Known limits

- The labels are filled rectangles around spines, not outlines; the dendrites are background.
- A plane without rows is background whether or not anybody looked at it. In S3D 1,336 of the 3,558 PNGs have
  no row, among them all the layers of 25 volumes (18 in train, 5 in valid, 2 in test). The tables do not say
  whether those volumes hold no spine or were not annotated. Bound alone such a volume raises; in a split's
  array it is background.
- In an array of several volumes the values are per volume: value 1 in the planes of two volumes is two
  spines, and z is not continuous from one volume to the next. One array per volume has neither property.
- The plane order is the raw's only while the image urls are the raw's and the raw's snippet orders its files
  as described above. A raw bound with a snippet's own choice of files (`skip`, a suffix, a key) is not
  followed. The harness compares shapes, not names; the `filename` of each row ties it to a file, so a row
  cannot land on a plane of another file.
- One table per array. A row's file is found by its name without folders, so two image files of one name (in
  two folders) raise.
- The grid is the first image file's. Files of differing size are not noticed here.
- The header names are fixed (`id`, `filename`, `xmin`, `ymin`, `xmax`, `ymax`); a table that names them
  otherwise, or has no `id`, needs another snippet.
- The id is not checked for being unique on a plane (in S3D no file has an id twice); two rows that share one
  are drawn in both places.
- That the numbers are edges is a reading of the data, not a statement of the dataset: over the three tables
  they run from 0 (twice a little under) to exactly 512.0 (24 times) and never beyond, on planes 512 wide and
  high, which is the range of edges; pixel indices would end at 511. The boxes are 6 to 59 pixels wide; the
  other reading moves the right and bottom edge by one pixel where the number is whole.

## Example

`examples/zenodo-17335417-s3d-dendritic-spines-two-photon.yaml`: the three splits, each folder's PNGs as a raw
(`png-zip-grey-glob-krokicki-92`) and its table as the label: `(551, 512, 512)`, `(331, 512, 512)` and
`(2676, 512, 512)`, all 3,558 PNGs and 12,604 boxes.

What was checked, through the harness's `io` and loader:

- `harness smoke`: ok, raws and labels of the three shapes above, 2,109,432 bytes fetched from an empty cache;
  the warnings are that the record gives a table's dtype as float64 (`label 0: dtype uint32 is not the record's
  ['float64']`, and the same for labels 1 and 2). A binding of one volume
  (`S3D/valid/s3d_fov112_tp2_layer*.png`, raw and label `[21, 512, 512]`) passes smoke as well.
- Tables: the three real tables and the zip's real listing, with a stand-in `io`. For each split the whole
  label equals an independent rasterisation (pixel by pixel, smallest box on top), 60 random regions (single
  indices, negative indices, steps, runs of planes) equal the same part of it, and every row's value is
  present on its plane. Each of the 134 volumes with rows, bound alone, equals its planes of the split's
  array; each of the 25 without rows raises. Planes with boxes: 285 of 551 (valid), 179 of 331 (test), 1,758
  of 2,676 (train); values 1 to 55, 1 to 99 and 1 to 321, 321 being the row with id `-1`.
- Pixels, on 8 planes with 37 boxes fetched from the three folders: the raw's mean inside the boxes is 14 to
  118, against 8 to 40 with x and y exchanged and 8 to 21 over the whole plane; drawn on the planes, the boxes
  frame the spines beside the dendrite. Of the 12 planes decoded 4 are grey PNGs and 8 RGB with identical
  samples.
- Variants and refusals with a stand-in `io`: both column orders, an extra column, a BOM with CRLF, a path in
  `filename`, a stored table member, plain urls in url order, several globs, a directory glob with its index,
  ids written `3.0`, two rows with negative ids, boxes over the edge and overlapping, edges in either order,
  and every error named above.
- `harness crop --n 4`, `preview`: four crops from three planes of the train array, two of them placed on
  annotation, all four holding boxes (values 126; 1; 2, 80, 81, 82; 78, 93); in the two overlays looked at the boxes lie on spines. `harness verify` found the PNGs and boxes in order; its
  one complaint, `crop.json has no licence`, comes from the record excerpt of the issue, which carries no
  licence field.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
