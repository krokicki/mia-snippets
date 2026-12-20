# csv-comma-points-png-stem-planes-i1592

Reads **headerless comma-separated point tables, one per PNG image of the same zip and named by the image's
stem**, as a points label on the planes of those images. Written for the spot coordinates of the DeepSpot
smFISH training set (Zenodo 5724466), whose one zip holds three folders of 1,999 files each:

```
data_xenodo/hybrid_simulated/train/
  original/27.png     the image, 256x256 grey          (the raw, read by png-zip-grey-glob-krokicki-92)
  GT/27.png           the image with a kernel written at every spot (a target, not a label)
  csv/27.csv          54,4         one spot per line: two whole numbers with a comma between them
                      213,78       no header line, no image size, no word on which number is x
```

The label is a points table, not a mask: it says where each spot is, not which pixels it covers.
`txt-points-planes-i398` reads such tables only when the numbers are separated by spaces or tabs, and takes
the grid and the plane order from the binding. `tiff-pages-glob-txt-points` reads `a,b` lines, but beside TIFF
images. This snippet reads the comma-separated tables, and takes the planes, their order and the grid from the
PNG images themselves.

## What it reads

- **URLs.** The tables: members of one zip, `<zip url>::<member>`, or a glob over them
  (`<zip url>::<folder>/*.csv`, `fnmatch` syntax, `*` also crosses `/`). A plain url, members of two zips or a
  table named twice raise. The order of the urls means nothing: the images give the order.
- **Planes.** `params.images` is a glob over the members of the same zip that names the PNG images the tables
  annotate. The planes are its matches sorted by name, which is the order `io.expand` gives a reader bound to
  the same glob, so plane k of the label is plane k of a raw bound to `<zip url>::<images>`. Sorted as text
  that is `1.png, 10.png, 100.png, ...`, for both. Plane k holds the table whose **stem** (file name without
  folders and last extension) is the stem of image k: `csv/27.csv` goes with `original/27.png`.
- **Pairing is one for one.** Every image must have a table and every table an image, and a stem must name one
  table and one image; otherwise `open_array` raises and names the files without a partner. A missing table is
  not read as an image without points: it may as well mean an image that was not annotated.
- **Grid.** The height and width in the PNG header (IHDR) of the first image; no pixel of an image is decoded.
  The other images are not opened: the reader of the raw checks that they have one size, and the harness
  that label and raw have one shape.
- **Table.** UTF-8 text (a byte order mark is skipped), LF or CRLF lines. Every line that is not blank is one
  point: two whole numbers with a comma between them (spaces or tabs around the comma are allowed), and nothing
  else on the line. A header line, another separator, a third column or a fractional number raises with the
  line and its number. Blank lines are skipped. A file without points is an image without points. At most
  4 MiB and 65,535 points per file.
- **Array.** `zyx` `uint16`, `(images, height, width)`; z is the image, a stack of independent images and not
  depth. One image is still `zyx`, with one plane, as the raw's reader has it.
- **Placement.** With `columns: xy` a line `a,b` is the pixel in column `a - origin` and row `b - origin`; with
  `yx` it is row `a - origin` and column `b - origin`. Rows count down from the top row, columns right from the
  left one, as the images are stored.
- **Values.** The pixel of a point holds the point's 1-based number among its file's points (its line number
  when the file has no blank lines); every other pixel is 0. Numbers start again in every plane. 0 is "no point
  here", not background. Of several points in one pixel the first is kept.
- **Access** is `plane`. `open_array` reads the zip's directory and the first image's header (33 bytes of a
  stored member; a deflated member is staged whole with `io.fetch`, the file the raw's reader opens first as
  well). A table is read whole, once, when a region of its plane is first asked for, by `io.open`, or
  `io.fetch` for a deflated member; `read` then places only the points inside the region.
- **Voxel size** is `None`: neither the tables nor a PNG header state one.

## Choosing the params

All three are required, and each needs a reason in the binding. They are declared optional in `snippet.yaml`
only so that the snippet's own error can answer instead of the loader's: with one missing or wrong,
`open_array` raises naming each and says what the zip and the first table hold. On the example's zip, with no
params:

```
params.images must be the glob of the PNG images the tables annotate, over the members of the tables' zip
(fnmatch; '*' also crosses '/'), e.g. 'folder/*.png': it gives the planes, their order and the grid; got None.
The zip has data_xenodo/hybrid_simulated/train/GT/ (1999 .png); data_xenodo/hybrid_simulated/train/csv/ (1999
.csv); data_xenodo/hybrid_simulated/train/original/ (1999 .png); params.columns must be 'xy' (...) or 'yx'
(...); got None. The files do not say which; params.origin must be 0 (...) or 1 (...); got None. [...] The
first of the 1999 tables, 1.csv, has 78 points and starts with the lines '54,4', '111,5', '116,10'. The file's
first numbers run from 2 to 250 and its second numbers from 4 to 251
```

No other tool is needed.

- **`images`**: the member part of the url the raw is bound with (`<zip url>::<images>` is that url), so that
  label and raw have the same planes in the same order. A glob that matches nothing gets the list of the zip's
  folders with their file counts by extension; one that matches two folders with the same stems
  (`train/*.png`) raises naming two files of one stem.
- **`columns`**: `xy` or `yx`. Take it from the documentation of the program that wrote the files; without
  one, lay the points over the images both ways (bright spots under them one way, background the other), or
  over a picture of the deposit that marks the points.
- **`origin`**: `0` when the numbers are pixel indices from 0, `1` when the first row and column are 1
  (MATLAB). A 0 anywhere in the files means 0, a number equal to the height or width means 1; otherwise the
  program that wrote them decides, or a picture that marks the points to the pixel.

A point that is not on its image raises when its plane is read, with the number of such points, the first one's
line, the file's range of each number, and which of the four choices of `columns` and `origin` put every point
of the file on the image.

## Known limits

- **A wrong `columns` or `origin` is silent where the points still fit.** On square images, with points away
  from the border, all four choices fit (the example's numbers run from 2 to 253 on 256x256): `origin` then
  moves every point by one pixel and `columns` mirrors them across the diagonal, and nothing in the tables or
  in this snippet can tell. The binding's reasons carry the evidence.
- **Tables are checked when their plane is read, not at open.** `harness smoke` reads one plane, so a malformed
  line or a point off the image in another file is met by `crop` or `stage`. Reading every table at open would
  be one request per file before anything is known to be needed.
- **The raw's reader must stack the same images in name order.** The label's order is that of one glob's
  sorted matches. A raw bound to several urls in another order, or one that leaves files out (`skip`), has
  other planes; where the counts differ the harness refuses the pair, where they do not nothing does. Bind the
  raw to the one glob `images` names.
- Tables and images are members of one zip, the images are PNG (only their header is read), and all images
  have the first one's size. Tables at plain urls, beside TIFF images, with a header, with more columns (a
  class, a radius), with fractional numbers or with other separators are other snippets' (see the top).
- Whole numbers only: which pixel `12.5` is in depends on where the writer put the centre of a pixel, which
  these files do not say.
- Stored members, `yx`, `origin: 1`, CRLF lines, a byte order mark, blank lines, an empty table, two points in
  one pixel and the errors were run on synthetic zips only (through the harness's `IO` over a local range
  server); the example's members are deflated, its lines end in LF, and it uses `xy` and origin 0.

## Tested on

`zenodo-5724466-deepspot-smfish-hybrid` (examples/): the 1,999 tables `csv/<n>.csv` (73 to 665 bytes, deflated,
LF lines, 11 to 91 spots a file, 102,602 in all, no blank line and no empty file) as one `zyx`
`(1999, 256, 256)` label paired with the raw `original/<n>.png`.

- **Pairing.** The zip's `csv/`, `original/` and `GT/` hold the same 1,999 stems, the numbers 1 to 1999, and the
  record says the three pair by stem. Plane 0 is `1`, plane 1 is `10`, plane 2 is `100`.
- **`columns: xy`, `origin: 0`.** The files do not say, and the record says it is not documented. The deposit
  decides both: `GT/<n>.png` is the image with a kernel written at every spot, and every one of the 95,142
  spots that has no other spot within 4 pixels has exactly this 3x3 block of GT centred on column `a`, row `b`
  counted from 0:

  ```
  200 230 200
  230 255 230
  200 230 200
  ```

  Over all 102,602 spots, GT at (row `b`, column `a`) is 255 for 102,226 (the others lie under the kernel of an
  adjacent spot written later). With origin 1 every spot would be on a corner of its kernel (GT 200 at all
  102,602). Read as row `a`, column `b`, the spots lie on background: the most frequent GT values under them are
  53, 56 and 55, and GT differs from the raw at 2,052 of them.
- **Every plane was read** from the downloaded zip, served by a local range server to the harness's `IO`: each
  of the 1,999 planes equals the plane painted from its table by hand (`plane[b, a] = line number`), whole and
  on a region; no two spots of a file share a pixel, so every spot is in the label with the ids 1..N of its
  file.
- **Harness, on the real host.** `smoke` ok, raw and label `(1999, 256, 256)`, 47,633 bytes (the zip's
  directory was already cached; `original/1.png` and `csv/1.csv`), one warning: `label 0: dtype uint16 is not
  the record's ['unknown']` (the record gives the tables no dtype; a label is of an integer type). `crop --n 8`
  made 8 crops of planes 53, 90, 406, 785, 908, 1013, 1037 and 1774 (images 1046, 108, 1364, 1705, 1816, 1910,
  1932 and 797), 381,768 bytes: each crop's `labels/unknown-mrna_spot-points.png` equals its image's table
  placed by hand, its `raw.png` is that image, and GT is 255 under 516 of its 519 spots. `verify` on the
  issue's record block reports only `crop.json has no licence` for each crop: that block has no `license`.
  `preview` drew them, the spots on the bright dots.
- Zenodo answers this job slowly (its rate limit, which `io` waits for): `smoke` took 2 minutes and the crop
  run 7, nearly all of it waiting. An image is about 45 kB and a table under 1 kB.
- The synthetic runs (see *Known limits*) covered the variants listed there, regions by slice, step and single
  index against a brute-force plane, stored and deflated members, urls in another order than the images, and
  each error.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
