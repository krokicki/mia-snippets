# csv-filename-boxes-plane-files-i891

Reads the boxes of **one stack's CSV table** as a label stack: `zyx`, `uint32`, each row's box filled on the z
plane of the image file that the row's `filename` names. The stack is kept as one image file per z plane, and
the label's planes are those files in the order in which the raw array's snippet takes them.

It was written for the S2D+T dendritic spine dataset: 180 two-photon stacks `fovNNN_tpK`, each 31 to 197 files
`fovNNN_tpK_layerLLL.png` and one table `time-tracked_csvs/fovNNN_tpK.csv`:

```
id,filename,xmin,ymin,xmax,ymax
0,fov020_tp1_layer008.png,407,661,419,673
1,fov020_tp1_layer008.png,428,664,440,680
2,fov020_tp1_layer012.png,472,651,487,662
```

The snippets that draw table boxes on image planes did not fit: `csv-box-columns-image-planes-i537` takes the
grid from columns of the table that state the image size, and this table has none;
`png-zip-csv-path-boxes-krokicki-124` opens the images as PNG, and these files, though named `.png`, are
uncompressed single-page TIFFs.

## What it reads

- **URLs.** First the table: a plain url or a zip member, one file, not a glob (a deflated member is staged
  whole). Then the stack's image files, written **exactly as the raw array's `urls`**: a zip member glob
  `<zip url>::<pattern>`, a directory glob `<dir url>/::<pattern>`, or plain urls. This snippet takes globs
  (`fnmatch` syntax, expanded with `io.expand`).
- **Planes.** The image files the urls stand for, the urls in binding order and each glob's files sorted by
  name: the order of `tiff-single-plane-glob-i540` (without `suffix`) and of the other one-file-per-plane
  readers. Nothing is left out or reordered, so with the raw's urls plane `z` of the label is plane `z` of the
  raw. A file named twice raises.
- **Table.** UTF-8, comma-separated, with a header (a BOM and CRLF line ends are read; blank lines are
  skipped). The columns are found by their headers, in any order, other columns ignored:
  - `filename`: the image file the row is on, by its name without folders. It must be one of the image files
    of the urls; a row that names another file raises, since a dropped row could not be told from a row of
    another stack.
  - `xmin`, `ymin`, `xmax`, `ymax`: two opposite corners of the box in pixels of that image, x across
    (columns) and y down (rows), 0-based.
  - `id` (optional): a whole number from 0, the object's identity.
- **Boxes.** The two corners are taken in either order: some rows of these tables have `ymin` greater than
  `ymax` (and one `xmin` greater than `xmax`), and the box is the same rectangle. Both corner pixels belong to
  the box: columns `min(xmin, xmax)` to `max(xmin, xmax)` and rows `min(ymin, ymax)` to `max(ymin, ymax)`,
  inclusive. A fractional corner is floored first, so a table of float corners
  (`morph_csvs/fovNNN_tpK.csv`: `407.27, 661.58, 419.26, 673.29`) gives every pixel the box touches. A box that
  reaches over the edge of the plane keeps its part inside; one that lies wholly outside raises, because the
  table is then not of these images.
- **Values.** With an `id` column a box is filled with **`id + 1`**. The ids start at 0, which is background in
  a label, so every id is moved up by one; the label value `v` is the table's id `v - 1`. In S2D+T the id is a
  spine's track number, the same in the tables of the four time points of a field of view and unique over the
  dataset (0 to 32 in `fov020`, 726 to 741 in `fov001`, 1438 to 1475 in `fov008`), so a spine has one value in
  the labels of all four time points. An id that two rows share is drawn in both places. Without an `id`
  column (`morph_csvs`: `filename,xmin,ymin,xmax,ymax,size,head_to_junction_distance`) a box is filled with
  its row's number from 1, in table order.
- **Overlap.** Where boxes of one plane overlap, the smaller one is on top (of two of equal area, the later
  row). A plane without rows, and every pixel outside the boxes, is 0.
- **Grid.** The table states no image size. The planes' height and width are read from the header of the
  **first image file**: the first page of a TIFF or the IHDR of a PNG, told apart by the file's first bytes
  and not by its name. Any other file raises with its first bytes. Only that one file is opened; the raw's
  snippet is the one that reads the others, and it refuses a file of another size.
- **Array.** `zyx` also for a stack of one file, `uint32`, access `plane`: the boxes are in memory after open,
  so a whole plane costs no more than a part of it and the harness can look over a plane for its few boxes.
  `voxel_size_nm` is `None`: a table of pixel boxes states none.

## Choosing params

There are none. The binding chooses the urls:

- the table of one stack, from the zip's listing (`harness list <zip url>`);
- then the urls of that stack's raw array, copied unchanged.

Nothing has to be known about the files beforehand. What does not fit is said by the error that
`harness smoke` shows:

- a table without the columns lists the table's columns, each with its first row's cell;
- rows that name a file outside the urls are listed, with the first and last image file the urls stand for
  (the table of another stack, or urls that are not the whole stack);
- a glob that matches nothing lists the zip's folders with their file counts;
- a first image file that is neither TIFF nor PNG is named with its first bytes (a macOS sidecar `._name`
  matched by a wide glob, for example).

## What open and read cost

- **Open:** the table (S2D+T's are 0.5 to 2 kB), the zip's directory or the directory index (once per job,
  kept by the harness), and the header of the first image file: one 1 MiB block, the same block that the raw's
  snippet reads when it opens.
- **Read:** nothing. A region is painted from the boxes in memory; only the boxes that the region touches are
  drawn.

## Known limits

- The labels are filled rectangles on **one plane per object**: the layer that the table names, in S2D+T the
  spine's representative 2D instance. A spine's other layers are background, and so are the dendrites.
- The plane order is the raw's only while the image urls are the raw's and the raw's snippet orders its files
  as described above. A raw bound with a snippet's own ordering (`suffix`, `skip`, a key) is not followed. The
  harness compares shapes, not names; the `filename` of each row ties it to a file, so a row cannot land on a
  plane of another file.
- One table and one stack per array. A row's file is found by its name without folders, so two image files of
  one name (in two folders) raise.
- The grid is the first image file's. Files of differing size are not noticed here.
- The header names are fixed (`filename`, `xmin`, `ymin`, `xmax`, `ymax`, `id`); a table that names them
  otherwise needs another snippet.
- Rows are not filtered and ids are not checked for being unique.
- Which pixel a corner means is a reading of the data, not a statement of the dataset: the whole-number
  corners are the floors of the float corners of the same spines in `morph_csvs`, so both corner pixels are
  taken as inside. The boxes are 6 to 38 pixels wide; the reading moves an edge by at most one pixel.

## Example

`examples/zenodo-17990626-s2dt-dendritic-spines.yaml`: S2D+T (Zenodo 17990626, one zip of 8.76 GB), stack
`fov020_tp1`: 138 layer files of 1024 x 1024 `uint8` as the raw (`tiff-single-plane-glob-i540`) and the 30
rows of `time-tracked_csvs/fov020_tp1.csv` as the label, values 1 to 33 on 25 of the 138 planes.

What was checked, through the harness's `io` and loader:

- `harness smoke`: ok, raw and label `[138, 1024, 1024]`, 3,042,174 bytes fetched from an empty cache for the
  raw and the label together; the one warning is that the record gives no dtype for a table (`label 0: dtype uint32 is not the record's ['unknown']`).
- Pixels, on 14 rows of `fov020_tp1` and `fov008_tp1` read through both snippets: the label holds `id + 1` in
  exactly the row's rectangle on the plane of the row's file, and the raw's mean inside it is 13 to 59,
  against 8 to 10 with x and y exchanged (one box on the image diagonal aside), 9 to 12 in the same rectangle
  15 layers away and 9 over the whole plane. Five of the rows are ones with `ymin > ymax` (for example
  `332, 212, 344, 200`): their rectangles lie on spines like the others.
- Tables. Zenodo answered most requests of the session with 429, so 30 of the 180 `time-tracked_csvs` tables
  (the four time points of `fov001` to `fov004` and `fov006` to `fov008`, and `fov010_tp1` and `fov020_tp1`; 893
  rows) and one `morph_csvs` table were fetched, not all. On each,
  with the zip's real listing and a stand-in `io`, the whole label equals an independent rasterisation, 40
  random regions per table (single indices, negative indices, steps, runs of planes) equal the same part of
  it, and every row's value is present. In those tables every `filename` is a layer file of the table's own
  stack, no id occurs twice in a table, no box leaves the 1024 x 1024 plane, and 37 rows have a corner pair
  the other way round. The 150 tables that were not fetched are read by the same rules; a row of theirs that
  names no file of its stack, or lies outside the plane, raises.
- Variants and refusals on the real tables with a stand-in `io`: a BOM with CRLF, a deflated image member, a
  real PNG header, a big-endian TIFF, plain urls in url order, a table without `id`, boxes over the edge and
  overlapping, and every error named above.
- `harness crop --n 4`, `preview`: four crops from the planes of layers 18 and 50, two of them holding boxes
  (values 7 and 8, the table's ids 6 and 7 on `layer018`); in their overlays the boxes frame spines beside the
  dendrite. `harness verify` found the PNGs and boxes in
  order; its one complaint, `crop.json has no licence`, comes from the record excerpt of the issue, which
  carries no licence field.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
