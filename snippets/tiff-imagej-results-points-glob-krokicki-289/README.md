# tiff-imagej-results-points-glob-krokicki-289

Reads a set of **single-image TIFFs**, one file per z plane, and, as its label form, the **ImageJ Results point
tables written for them**: the text ImageJ saves from its Results window after points were measured, one point
per row. Written for OC_Finder (Zenodo 5022015), whose zip holds per image `<image>.tif` and tables named
`<image> osteoclasts.xls`, `<image> posi.xls`, `<image> new posi.csv` and the like:

```
 	Label	Area	Mean	Min	Max	X	Y            (.xls: tab-separated text, not Excel)
1	#1.tif	0	88	88	88	71.927	113.028

 ,Label,X,Y                                  (.csv: comma-separated)
1,female KI R50 day3 (1).tif,203.333,696.000
```

The label is a points table, not a mask: it says where each marked point is, not which pixels a cell covers.

Urls are zip members (`<zip url>::<member>`), plain URLs, or globs (`<zip url>::<glob>` over a zip's members,
`<dir url>/::<glob>` over an HTTP directory index; `fnmatch` syntax, `*` also crosses `/`). Each glob stands for
its matches sorted by name; the urls are kept in binding order.

## Image form: `urls: [<TIFFs or globs>]`, no params

- **What is read.** Series 0 of each TIFF, which must be one page with axes `YX` or `YXS`. Any further series
  must be smaller in y and x and is not read: OC_Finder's files carry a 120 x 160 thumbnail as a second page
  beside the 1440 x 1920 image. A second series that is not smaller, a stack, or planar samples raise at open
  (first file) or at read, with the series the file has.
- **Array.** `zcyx` for colour files (the samples of an RGB page are `c` 0..2 = R, G, B), `zyx` for grey ones;
  z is the file, also when there is only one. Values and dtype are the file's own, nothing is rescaled.
- **One shape and dtype per array.** `open_array` reads the first file's header only. A file whose shape or
  dtype differs from the first raises when it is read, naming the file; bind such files as a second array.
- **Region reads.** Of a page stored in strips with its samples together (OC_Finder: LZW, 2 rows per strip)
  only the strips of the rows asked for are read and decoded. A tiled page is decoded whole.
- **Access** is `plane`: a region costs its file. A stored member or a plain file is read by range; a deflated
  member (all of OC_Finder's TIFFs) is staged whole with `io.fetch`, once per dataset cache.
- **Voxel size** is `None`: a plain TIFF's resolution tags are a print size (96 dpi here).

## Label form: `urls: [<tables or globs>]`, `params.images`

- **Planes.** The images `params.images` names, in that order. Give `images` the urls of the image array
  exactly as its binding lists them, and plane k of the label is the annotation of plane k of that array. Each
  plane is on the grid of its own TIFF, whose height and width are read from that TIFF's header (no pixel is
  decoded); all images must have the first one's height and width.
- **Which table is whose.** By file name, folders and extensions aside: a table belongs to the image whose
  name is the table's or starts it, the next character being neither letter nor digit. `#1 osteoclasts.xls`
  is of `#1.tif` and not of `#10.tif`; of several fitting images the longest name wins, and of two images of
  one name in different folders the one in the table's own folder. A table that fits no image raises at open.
  An image may have several tables in the urls; its points are then those of all of them, in url order.
- **`no_table`.** An image without a table raises at open (`error`, the default), listing such images. `empty`
  makes its plane all 0: for a set where a table was only saved for an image in which something was marked.
- **Table.** Text; the header line names the columns and says by having a tab or not whether the fields are
  separated by tabs or by commas (the extension is not consulted: ImageJ's `.xls` is tab-separated text). The
  x and y columns are found by name, `X` and `Y` unless `x_column` / `y_column` say otherwise (exact, or else
  the one column that differs only in case); a name the table does not have raises with the table's columns.
  The other columns (`Label`, `Area`, `Mean`, ...) are not read. Blank lines are skipped; a row without two
  finite numbers raises with its line. A header alone is an image without points. Binary data (a TIFF named
  among the urls, a real Excel workbook) raises.
- **Placement.** A point at `(x, y)` marks pixel `(row, column) = (floor(y), floor(x))`: x runs right and y
  down from the upper left corner (the dataset's readme says so), and pixel `(i, j)` covers x in `[j, j + 1)`
  and y in `[i, i + 1)`. A point outside the image raises at read with the count and the first such point:
  the table is then not in this image's pixels.
- **Values.** `uint32`: the pixel holding a point is the point's 1-based number among its plane's points (row
  order, table after table), every other pixel 0. Numbers start again in every plane. 0 is "no point here",
  not background. Two points in one pixel: the later is kept.
- **`radius`** (default 0) also marks every pixel whose centre is within that many pixels of a point's pixel (a
  disc), for a consumer that needs more than one pixel per point; a pixel in reach of several points takes
  the nearest. The tables state no size, so a disc is a drawing aid, not the cell's extent.

## Choosing the params

None needs another tool. `images` is the image array's `urls`. Leave `x_column`, `y_column` and `no_table`
out: if the tables have other columns or some image has no table, the error at open lists the columns the
table has, or the images without one, and the choice is made from that. `radius` is a rendering choice.

## Known limits

- Pairing is by name only. The `Label` column, which names the measured image, is not checked against it.
- A point number is a point, not a cell. In OC_Finder's `Dataset_3` (`new posi`) several points lie inside one
  large osteoclast (see below), so the numbers there are neither a count nor instance ids of cells.
- Shape and dtype are checked against the first file when a plane is read, not at open.
- The label form reads each image's header to size its plane. For a deflated zip member that stages the whole
  member; in a binding that also binds the images as raw it is a cache hit.
- Quoted fields are honoured in comma-separated tables only. Excel workbooks, ImageJ `.roi` files and tables
  without a header line are not read. A table is parsed whole in memory.
- The glob forms, grey, tiled and uncompressed TIFFs, stored members, HTTP directory globs, `no_table`,
  `x_column` / `y_column` and `radius` were run on synthetic files over a local range server, not on real data.

## Tested on

`zenodo-5022015-oc-finder-osteoclast-points` (examples/): `OC_Finder.zip`, 5.9 GB, whose TIFFs and tables are
deflated members. Zenodo answered about four requests a minute while this was tested, so two images and their
four tables were read, not the 1339 tables of the zip.

- **Images.** `Dataset_3/female KI R50 day3 (1).tif` and `Dataset_1/#1.tif`: two pages each, 1440 x 1920 x 3
  uint8 RGB in LZW strips of 2 rows, then a 120 x 160 thumbnail. Read as `zcyx` (1, 3, 1440, 1920), equal to
  tifffile's decode of page 0 on the whole plane and on a 256 x 256 region; values 20..225 and 22..246.
- **Tables.** `new posi.csv` 17 points, `new nega.csv` 6 (comma-separated, columns ` `, `Label`, `X`, `Y`;
  the record's 18 counts the header line); `#1 osteoclasts.xls` 35, `#1 non-osteoclast.xls` 39 (tab-separated,
  columns ` `, `Label`, `Area`, `Mean`, `Min`, `Max`, `X`, `Y`). CRLF lines. Every point is in the pixel
  `(floor(y), floor(x))` with its row number and none share a pixel. `Label` names the bound TIFF in all four.
- **Frame.** Mean of the three samples at the points against 164 (Dataset_3 image) and 188 (`#1.tif`) over
  the image: `new nega` 85, `#1 osteoclasts` 88, `#1 non-osteoclast` 84, and 152 to 209 with x or y mirrored,
  x and y exchanged, or the points moved 60 px: the points lie on the dark stained cells with no flip,
  transpose or offset. `new posi` reads 183 because its points lie in the pale cytoplasm of large osteoclasts:
  drawn on the image, they are one to three further points inside cells that `Dataset_2`'s `posi.xls` of the
  same image already marks.
- **Pairing on the zip's real listing** (names only, no table read): `Dataset_1/* osteoclasts.xls` and
  `Dataset_1/* non-osteoclast*.xls` (one file is spelt `non-osteoclast`, 169 `non-osteoclasts`) give each of
  the 170 TIFFs one table; `Dataset_2/* posi.xls` and `* nega.xls` each of the 288 one. In `Dataset_3`, 141
  TIFFs have a `new posi.csv` and 278 a `new nega.csv`, so those globs need `no_table: empty`. 252 of the
  `Dataset_3` TIFFs have the name, size and CRC of a `Dataset_2` TIFF; the other 36 are named differently
  there (`malewtR50 (10)`), so `Dataset_3` tables do not all pair with `Dataset_2` images by name.
- **Harness.** `smoke` ok (8,321,422 bytes beyond the files already cached; warnings only: the record gives
  the labels no dtype). `crop --n 4` made 4 crops, two placed on an annotation, and `preview` drew them.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
