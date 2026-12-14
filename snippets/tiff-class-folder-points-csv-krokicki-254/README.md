# tiff-class-folder-points-csv-krokicki-254

Reads **single-page TIFF crops kept in one folder per class**, one crop per z plane, and, as its label form,
**the point each crop is labelled with**, from the one headerless table of the crop's folder. Written for the
lung squamous cell carcinoma H&E crops of Zenodo 19209795:

```
Patient03.zip
  Patient03/SCC_cell/058b5316-0708-4ef6-8ccf-6cdbc3d2678d_237.tiff     1000x1000 RGB, uncompressed
  Patient03/SCC_cell/058b5316-0708-4ef6-8ccf-6cdbc3d2678d_238.tiff
  ...
  Patient03/SCC_cell/positions.csv        058b5316-0708-4ef6-8ccf-6cdbc3d2678d_237.tiff,499,499
                                          058b5316-0708-4ef6-8ccf-6cdbc3d2678d_238.tiff,499,499
  Patient03/Lymphocytes/...               the same, for another class
```

The table has no header and no class column: a row is `<crop file name>,<x>,<y>`, the labelled cell's position
inside that crop, and **the class of a crop is the name of the folder it is in**. The label is a points table,
not a mask: it says where the cell is and what it is, not which pixels it covers.

**Both forms take the same urls: the crops.** They are zip members (`<zip url>::<member>`), plain URLs, or globs
(`<zip url>::<glob>` over a zip's members, `<dir url>/::<glob>` over an HTTP directory index; `fnmatch` syntax,
`*` also crosses `/`). Each glob stands for its matches sorted by name, and the urls are kept in binding order,
so several class folders, and several zips, make one array. A label bound with the urls of its raw has the
raw's planes in the raw's order: plane k of the label is the point of the crop that is plane k of the images.

## Image form: no params

- **Array.** `zcyx` for colour files (the samples of an RGB TIFF are `c` 0..2 = R, G, B), `zyx` for grey ones;
  z is the file, also when there is only one. Values and dtype are the file's own, nothing is rescaled. z is a
  stack of independent crops, not depth.
- **One shape and dtype per array.** `open_array` reads the first crop's header only. A crop whose shape or
  dtype differs from the first raises when it is read, naming the file.
- **What is refused.** A TIFF with more than one page or series, or whose axes are not `YX`, `YXS` or `SYX`.
- **Access** is `plane`: one file per plane. A stored member or a plain file is read by range, a deflated member
  is staged whole with `io.fetch` (once per dataset cache). From an uncompressed file `read` takes only the rows
  it is asked for, straight from their offset in the file; a compressed page, or one with its samples in
  separate planes (`SYX`), is decoded whole and kept while its `c` planes are read.
- **Voxel size** is `None`: a plain TIFF's resolution tags are a print size (these files have none).

## Label form: `params.classes`

- **Array.** `zyx` on the grid of the first crop (its height and width, from its header), one plane per crop.
- **Class.** A crop's class is the name of its folder, the last folder of its url
  (`...Patient03.zip::Patient03/SCC_cell/<file>` is `SCC_cell`). Its id is the 1-based position of that name in
  `classes` (`uint8`, `uint16` from 256 classes; bind as `semantic`). A crop in a folder that `classes` does
  not list raises at open and names the folders the urls have, so no crop is labelled by guess; a listed class
  that has no folder among the urls marks nothing (not every patient has every class).
- **Table.** Each folder's table is `<folder>/<table>` (`positions.csv` unless `params.table` says otherwise),
  beside the crops: UTF-8, no header, rows `<crop file name>,<x>,<y>`, `\n` or `\r\n` line ends, blank lines
  skipped. A row belongs to the crop of that file name in the same folder.
- **Placement.** A row marks pixel `(row, column) = (y, x)` of its crop: x runs right and y down from the
  top-left pixel, which is `(0, 0)`. Every other pixel is 0, which means "no point here", not "background".
  Coordinates must be whole numbers; one that is not, or text where a number belongs (a header line), raises.
  The format does not say whether its authors counted from 0 or from 1; if from 1, a mark sits one pixel right
  and below.
- **`radius`** (default 0) also marks every pixel whose centre is within that many pixels of the point (a disc,
  cut at the crop's border), for a consumer that needs more than one pixel per cell. The table states no size,
  so a disc is a drawing aid, not the cell's extent.
- **What is checked, and when.** The first folder's table is read and checked at open; the table of another
  folder when the first plane of that folder is read, once. The whole table is checked then, and each of these
  raises, naming the table, the line or the file:
  - a crop of the array without a row in its folder's table;
  - a row that names no file of the folder. A row for a file the urls leave out is not an error, so a glob may
    select part of a folder; the folder's listing is asked for only when such a row is met;
  - a point outside the grid (`x` not in `0..width-1`, `y` not in `0..height-1`);
  - a row that does not have three fields, a folder without the table (the error lists the folder's other
    files).

  A crop named by several rows gets a mark for each.
- **Access** is `plane`. A label plane costs no bytes once its folder's table is read: `read` paints only the
  window it is asked for and does not open the crop.
- **Voxel size** is `None`: the table has none.

## Params

All three belong to the label; the image form takes none. None needs `harness describe`:

- `classes`: the class folder names, in id order. `harness list <zip url>` shows the folders
  (`Patient03/SCC_cell/`); the order is the binding's choice, normally the order of the record's classes. A
  wrong or missing name fails at open with the folders the urls have.
- `table`: the table's file name, when it is not `positions.csv`; it is the one file in a class folder that is
  not a crop, in the same listing. A wrong name fails with the folder's other files.
- `radius`: see above; leave it out unless a consumer needs discs.

## Known limits

- **The label does not open the crops.** Its grid is the first crop's, and points are checked against that. A
  crop of another size is refused by the image form when it is read, so no pair comes out with a wrong grid,
  but a label bound without its raw would not notice. (Opening each crop for its header would cost a whole
  deflated member per label plane.)
- A later folder's table is checked when a plane of that folder is first read, not at open: a bad table in the
  third folder lets the array open. Reading every table at open would cost one request per folder (66 here).
- Columns are fixed: file name, x, y. A table with a header, other columns, a class column, or fractional
  coordinates needs another snippet. x and y cannot be told apart in the tested deposit (every row is
  `499,499`); the order is the one the record's notes give.
- A class is one folder name: two folders of the same name in different parents (`Patient01/SCC_cell`,
  `Patient02/SCC_cell`) are the same class. Names are compared as the urls spell them (percent-encoded for
  plain URLs).
- For a plain URL (no zip), a row for a file the urls leave out needs the folder's HTTP directory index to tell
  it from a row of no file; without an index that read raises.
- Compressed pages are decoded whole; pyramids, stacks and tiled whole-slide files are not read.

## Tested on

`zenodo-19209795-lung-scc-cell-phenotype-crops` (examples/): 11 zips `Patient01.zip` .. `Patient11.zip` on
zenodo.org, bound as one raw and one label over all of them.

- **Listing (all 11 zips).** 19,744 members: 19,678 TIFFs, every one deflated and 3,000,140 bytes inflated,
  and 66 `positions.csv`, one in each class folder that holds crops (an empty folder entry such as
  `Patient03/Chondrocytes/` has none). 5 to 7 of the 7 class folders per patient.
- **Tables.** All 66 were read: 19,678 rows for 19,678 crops. In every folder the row names are exactly the
  folder's TIFF names (in name order, none twice), every row has three fields, line ends are CRLF, there is no
  header or BOM, and every row is `499,499`.
- **Label.** Every one of the 19,678 planes was read through the snippet (the 20x20 window around the centre;
  a whole plane for one crop of each of Patient03's five folders): each has its one marked pixel at
  `(499, 499)` with the id of its folder's class. Planes per id: 1 Chondrocytes 676, 2 Lymphocytes 2,767, 3 Mitotic_SCC_cell 1,463, 4 Necrosis
  1,554, 5 Other_non_neopl_cells 7,200, 6 Plasma_cells 2,320, 7 SCC_cell 3,698, the record's counts. With the
  66 tables in the cache this read cost 0 bytes.
- **Images.** The record's sample crop (`Patient03/SCC_cell/058b5316-0708-4ef6-8ccf-6cdbc3d2678d_237.tiff`,
  plane 404 of Patient03's 727) is single-page RGB, 1000x1000x3 uint8, one uncompressed strip at offset 140;
  read through the snippet it equals a direct `tifffile` read (values 0..255, mean 203.96; the record says
  204), as a whole plane and as a 256x256 region of one sample. Only the handful of crops these tests touched
  were decoded; that the others are 1000x1000x3 uint8 rests on their size in the zip directory.
- **Frame.** x and y, and counting from 0 or from 1, cannot be checked on this deposit: every point is the
  crop centre `499,499`, and a 1000-pixel crop has no centre pixel. In the aimed test crops the mark lies on
  tissue; a 256-pixel crop of one sample shows no more than that.
- **Harness.** From an empty cache `smoke` is ok (raw `[19678, 3, 1000, 1000]`, label `[19678, 1000, 1000]`,
  9,808,533 bytes: the 11 zip directories, one crop and one table; one warning, the record gives the label no
  dtype). `crop --n 4` made 4 crops (3,860,195 more bytes), two aimed at the annotation with the point in
  `labels/manual_gt-cell-points.png` at source pixel `(499, 499)`, class id 5, and two as drawn, without it:
  with one marked pixel per 1000x1000 plane, a 256-pixel crop drawn at random holds it about one time in eight.
  `verify` passed every check but the licence (the record block of the issue has none), and `preview` drew
  them. zenodo.org answered most requests with 429 while this was run; the harness waited them out (about 5
  minutes for each command).
- **Synthetic files** over a local range server, through the loader: deflated and stored zip members, an HTTP
  directory glob and a plain URL; uncompressed (one strip, several strips, big-endian uint16), zlib-compressed
  and planar-sample RGB TIFFs, grey uint16; regions with steps, negative steps and indices against numpy;
  several urls and class folders in binding order; `radius`; `table`; a stored 9 MB crop read by rows for less
  than 2 MiB; and every error named above.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
