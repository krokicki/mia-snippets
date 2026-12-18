# tiff-crops-folder-points-csv-i985

Reads a set of **single-image TIFF crops kept in class folders**, one file per z plane, and, as its label form,
**the headerless point tables of those folders**: one text file per folder, one point per row as
`<crop file name>,<x>,<y>`, with no header line. Written for the lung squamous cell carcinoma H&E crops of
Zenodo 19209795: 11 zips `Patient<NN>.zip`, each with up to seven class folders

```
Patient03/SCC_cell/058b5316-0708-4ef6-8ccf-6cdbc3d2678d_237.tiff     1000 x 1000 x 3 uint8, 3,000,140 bytes
Patient03/SCC_cell/positions.csv                                     058b5316-0708-4ef6-8ccf-6cdbc3d2678d_237.tiff,499,499
Patient03/Lymphocytes/...                                            the same, for the next class
```

The class of a crop is nowhere but in its folder's name, and a table names its crops without their folders. The
label is a points table, not a mask: it says where the labelled cell is, not which pixels it covers.

Urls are zip members (`<zip url>::<member>`), plain URLs, or globs (`<zip url>::<glob>` over a zip's members,
`<dir url>/::<glob>` over an HTTP directory index; `fnmatch` syntax, `*` also crosses `/`). Each glob stands for
its matches sorted by name; the urls are kept in binding order.

## Image form: `urls: [<TIFFs or globs>]`, no params

- **What is read.** Series 0 of each TIFF, which must be one page with axes `YX` or `YXS`. A further series
  must be smaller in y and x (a thumbnail) and is not read; anything else raises with the series the file has.
- **Array.** `zcyx` for colour files (the samples of an RGB page are `c` 0..2 = R, G, B), `zyx` for grey ones;
  z is the file, also when there is only one. Values and dtype are the file's own, nothing is rescaled.
- **One shape and dtype per array.** `open_array` reads the first file's header only. A file whose shape or
  dtype differs from the first raises when it is read, naming the file; bind such files as a second array.
- **Region reads.** Of a page stored in strips with its samples together, only the strips of the rows asked for
  are touched: of an uncompressed strip only the bytes of those rows are read (these crops are one strip of all
  1000 rows), a compressed strip is decoded. A tiled page is decoded whole.
- **Access** is `plane`: a region costs its file. A stored member or a plain file is read by range; a deflated
  member (all of this dataset's TIFFs) is staged whole with `io.fetch`, once per dataset cache.
- **Voxel size** is `None`: these TIFFs carry no resolution tags, and a plain TIFF's resolution is a print size.

## Label form: `urls: [<the point tables or a glob of them>]`, `params.images`

- **Planes.** The images `params.images` names, in that order. Give `images` the urls of the image array
  exactly as its binding lists them, and plane k of the label is the annotation of plane k of that array,
  whatever order the tables have their rows in. Every plane has the height and width of the first image, read
  from its header (no pixel is decoded); a label read touches no file. An image of another size raises when the
  image array reads it.
- **A table** is text (UTF-8, a byte order mark is dropped, any line ends) **without a header line**. Every line
  that is not blank is three comma-separated fields, taken by their place: the crop's file name, x, y. A line
  that is anything else raises with its number and fields; for the first line the error says that a header line
  is not read. Quoted fields are honoured.
- **Which rows are whose.** A table's rows are the crops of **the table's own folder** (the same zip and the
  same path up to the last `/`), joined by file name, folders aside. So one label may take the tables of many
  folders and zips at once, and a file name used in two folders is not confused. Raises, with the names
  concerned: an image whose folder has no table among the urls; two tables in one folder; a table none of whose
  rows names an image of its folder; a url that is also one of the images. Rows of files that are not in `params.images` are passed over, so a binding
  may bind part of a folder, and a table whose folder holds none of the images is not read.
- **`no_rows`.** An image without a row raises at open (`error`, the default), listing those images. `empty`
  makes its plane all 0, which is right only where a crop without a row was looked at and has no point.
- **Placement.** A point at `(x, y)` marks pixel `(row, column) = (floor(y), floor(x))`: x runs right and y
  down from the upper left corner, and pixel `(i, j)` covers x in `[j, j + 1)` and y in `[i, i + 1)`. Points
  outside their image raise at open with their count and three examples; nothing is clipped.
- **Values.** With `classes` (the class folders' names in the order of their ids): `uint8`, a point's pixel is 1
  for a crop in the folder named first, 2 for the second, and so on; the folder is the one the crop and its
  table lie in (`SCC_cell` of `Patient03/SCC_cell/`). A name that no folder has may be listed, so a class that
  one zip lacks keeps its id; a folder whose name is not listed raises with the folder names and their image
  counts. Without `classes`: `uint32`, the pixel is the point's 1-based number among its plane's rows, in table
  order; numbers start again in every plane. Every other pixel is 0, which is "no point here", not background.
  Two points in one pixel: the later row is kept.
- **`radius`** (default 0) also marks every pixel whose centre is within that many pixels of a point's pixel (a
  disc), for a consumer that needs more than one pixel per point; a pixel in reach of several points takes the
  nearest. The tables state no size, so a disc is a drawing aid, not the cell's extent.
- **Reads.** The tables, the zip's directory and the first image's header are read by `open_array` (none is
  pixel data), so every error above shows in `harness smoke`. `read` draws only the rows asked for, from memory.

## Choosing the params

None needs another tool; each wrong choice raises at open with the choices.

- `images`: the image array's `urls`. The label's own urls are the tables of the same folders: where the images
  are `<zip>::Patient03/*/*.tiff`, the tables are `<zip>::Patient03/*/positions.csv` (`harness list <zip>` shows
  the member names).
- `classes`: when one label should say the class of every crop. Give any name; the error lists the folder names
  of the images. The order is the binding's choice (the record's class order), and it should be the same list
  in every label of a dataset so that an id means one class. Leave it out for a label of one class folder, whose
  points are then numbered.
- `no_rows`: only after the error that names it, and for the reason it states.
- `radius` is a rendering choice.

One raw with the globs of several zips (and one label with their table globs) is one array over all of them;
`open_array` then reads every zip's directory and every table, about 80 requests for the 11 zips of Zenodo
19209795, which that host's rate limit spreads over many minutes from an empty cache. A raw and a label per zip
open only what a job reads.

## Zenodo 19209795: what the files hold

Seen in `Patient03.zip` (738 members: 727 TIFFs, 5 tables, 6 folder entries):

- **Folders.** `Lymphocytes` 167 crops, `Mitotic_SCC_cell` 19, `Other_non_neopl_cells` 173, `Plasma_cells` 45,
  `SCC_cell` 323, each with a `positions.csv`; `Chondrocytes/` and `Necrosis/` are empty folder entries (no crop,
  no table), which no glob matches. No file name is used in two folders.
- **TIFFs.** One page, 1000 x 1000 x 3 uint8 RGB (`YXS`), uncompressed, one strip of all rows at offset 140, no
  resolution or description tags; deflated members (about 2.3 MB of 3,000,140 bytes).
- **Tables.** CRLF line ends, no header, no byte order mark, exactly one row per crop of the folder and no row
  for any other file (323 rows and 323 TIFFs in `SCC_cell`). **Every row of the five tables is `<name>,499,499`**:
  the labelled cell is the crop's centre pixel (row 499, column 499 of 0..999), as "cell-centred" says. So a plane
  holds one marked pixel, and what the label tells apart is the class. 0-based or 1-based cannot be told from one
  value in the middle of a 1000-pixel axis; the coordinates are read as 0-based pixel indices, and one pixel is
  the most the other reading would differ by.
- **Unannotated area.** A crop shows many cells and only the centred one is labelled; 0 is "no point here".

## Known limits

- The class is the name of the folder directly above the crop; no other naming is read.
- A table is three comma-separated fields per line. Tables with a header line, other separators, more columns
  or a class column are not read.
- Tables are joined to images by folder: a table that lies elsewhere than its crops is not read.
- All planes take the first image's size and dtype; an image that differs raises when the image array reads
  it, not at open, and a label plane is drawn without looking at its image.
- A point number is a row, not a checked object. No offset, scale, flip or rotation is applied.
- The tables are parsed whole in memory at open, one request each.
- Run on synthetic files over a local range server only, not on real data: grey, 16-bit, big-endian, tiled,
  multi-strip and compressed TIFFs, stored members, several points in one plane, fractional coordinates,
  `no_rows: empty`, `radius`, rows of files that are not bound, and every error.

## Tested on

`zenodo-19209795-lung-scc-cell-phenotype-crops` (examples/): the 727 crops of `Patient03.zip` by glob as one raw,
and the five tables of its class folders by glob as one label with the record's seven classes.

- **Images.** Raw (727, 3, 1000, 1000) uint8, `plane`. Plane 404, `SCC_cell/058b5316-0708-4ef6-8ccf-6cdbc3d2678d_237.tiff`,
  equals tifffile's decode of the member, whole and on a 256 x 256 region of one sample; values 0..255.
- **Label.** (727, 1000, 1000) uint8. Every one of the 727 planes has its one point at row 499, column 499 with
  the id of its folder's class: 167 planes of 2 (Lymphocytes), 19 of 3, 173 of 5, 45 of 6 and 323 of 7
  (SCC_cell), the folders' crop counts; 11 planes read whole (the first and last of each folder) hold exactly one
  marked pixel.
- **Other params.** The `SCC_cell` table alone on `SCC_cell/*.tiff` without `classes`: (323, 1000, 1000) uint32,
  every point number 1. `radius: 3` marks 29 pixels of the plane's class id.
- **Errors**, each raised on the real files: the `SCC_cell` table for the images of all folders (404 of 727
  images in 4 folders without a table, listed); `classes` without three of the folder names (the 5 folder names
  with their image counts); a table bound as an image and the TIFFs given as a label's urls.
- **Harness.** `smoke` ok on the example binding: raw (727, 3, 1000, 1000), label (727, 1000, 1000), 2,545,756
  bytes from an empty cache (the zip's directory, 5 tables, one crop), one warning (the record gives the label
  no dtype); run again on the final code from the warm cache, the same result with 0 bytes. `crop --n 4` made 4
  crops on planes 45 (Lymphocytes) and 518 (SCC_cell), 4,986,851 bytes: three hold the point, as id 2, 2 and 7
  at the crop pixel of (499, 499), and one lies beside it and is all 0. `verify` reported only `crop.json has no
  licence` on each: the record block of the issue carries no licence. `preview` drew the 4 overlays.
- A binding naming all 11 zips in one raw and one label was started and stopped after some minutes: zenodo.org
  answered about 19 of 24 requests a minute with 429, which the harness waits out. It is not tested.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
