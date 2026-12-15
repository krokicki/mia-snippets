# csv-image-id-points-tiff-glob-krokicki-389

Reads a set of **single-page TIFF images**, one file per z plane, and, as its label form, the **point marks that
one CSV table gives for all of them by image id**, with a second CSV table that says which file an id is. Written
for the NIH3T3 hemocytometer deposit (Zenodo 24809804), whose annotation zip holds

```
marks_A1.csv       image_id,x,y,label        S01,179,481,dead
marks_O1-O4.csv    observer,image_id,x,y     O1,S01,293,656
images.csv         image_id,file,crop_x0,crop_y0,square1_x0,...,note
                   S01,live dead_90 3_ch00_SV.tif,108,174,168,...
```

and whose 53 images are spread over four other zips.

The label is a points table, not a mask: it says where a cell was marked and, with `label`, what class it has,
not which pixels the cell covers.

Urls are zip members (`<zip url>::<member>`), plain URLs, or globs (`<zip url>::<glob>` over a zip's members,
`<dir url>/::<glob>` over an HTTP directory index; `fnmatch` syntax, `*` also crosses `/`). Each glob stands for
its matches sorted by name; the urls are kept in binding order.

## Image form: `urls: [<TIFFs or globs>]`, no params

- **Array.** `zcyx` for colour files (the samples of an RGB TIFF are `c` 0..2 = R, G, B), `zyx` for grey ones;
  z is the file, also when there is only one. Values and dtype are the file's own, nothing is rescaled.
- **One shape and dtype per array.** `open_array` reads the first file's header only. A file whose shape or
  dtype differs from the first raises when it is read, naming the file.
- **What is refused.** A TIFF with more than one page or series, or whose axes are not `YX`, `YXS` or `SYX`.
- **Access** is `plane`: a region costs its whole file. A stored member or a plain file is read by range; a
  deflated member is staged whole with `io.fetch`, once per dataset cache.
- **Voxel size** is `None`: a plain TIFF's resolution tags are a print size.

## Label form: `urls: [<marks table>, <image table>]`, `params.images`

The two urls are told apart by their headers, in either order:

- the **marks table** has the columns `image_id`, `x`, `y`, one row per point, and optionally `label` and
  `observer`. Other columns are ignored;
- the **image table** has the columns `image_id` and `file`, one row per image, and no `x` and `y`. Its other
  columns can be named in `origin`.

What the label holds:

- **Planes.** The images `params.images` names, in that order. Give `images` the urls of the image array
  exactly as its binding lists them, and plane k of the label is the annotation of plane k of that array. An
  image's id is the one whose `file` in the image table is its file name without folders (a zip member's name
  as the zip spells it, a plain url's percent-decoded; names with spaces are fine). Position plays no part: the
  table's ids need not be in the order of the files.
- **Images and marked ids pair one to one.** These raise at open: an image whose file name the image table does
  not have; an id of the marks that the image table does not have; marks of an image that is not among
  `images` (they would be dropped unseen); an image without a mark (its plane would say that nothing was found
  where nobody may have looked). The last two errors list the files that are marked, which is what `images`
  and the raw must then be.
- **Grid.** `zyx`, every plane on the grid of the first image, whose height and width are read from its TIFF
  header (no pixel is decoded). The other images are not opened: the image form refuses a file of another shape
  when it reads it.
- **Placement.** A point `(x, y)` marks pixel `(row, column) = (y, x)`: x runs right and y down, and `(0, 0)` is
  the top-left pixel. Coordinates must be whole numbers (a fraction raises: it would need a rule this table
  does not state). A point outside the image raises, naming the image, the row and the image table's columns,
  so a table in another frame does not open unnoticed.
- **Values.** With a `label` column: the point's class id, the 1-based position of its `label` in
  `params.classes` (`uint8`, `uint16` from 256 classes; bind as `semantic`). Without one: the number of the
  point in its image, 1, 2, ... in row order (`uint16`, `uint32` past 65,535 points in an image; bind as
  `instance`). 0 is "no mark here", not "background". Two points in one pixel: the later row is kept, so in the
  numbered form the earlier number does not appear.
- **Access** is `plane`; a read costs no bytes beyond the two tables and the first image's header, all read at
  open, and paints only the region asked for.
- **Voxel size** is `None`: the tables state none.

## Params (label form only)

| param | how it is chosen |
|---|---|
| `images` | The urls of the raw this label pairs with, copied from its binding. It is what makes the array a label. |
| `classes` | Required when the marks table has a `label` column, refused when it has none. Open without it and the error lists the table's label values with their row counts (`'dead' (672 rows), 'live' (2047 rows)`); put them in the order the record's classes have. A label of the table that is not listed raises the same list. |
| `observer` | Required when the marks table has an `observer` column, refused when it has none. Open without it and the error lists the observers with their rows and images (`'O1' (1183 rows on 27 images), ...`). The label then holds that observer's rows only, and `images` must be the images that observer marked: the pairing error lists their files. |
| `origin` | Two columns of the image table, e.g. `[crop_x0, crop_y0]`, subtracted per image from every x and y. Needed when the marks are written on a frame that is offset from the image's pixels. An unknown column raises with the image table's columns. Which frame a table uses cannot be read from the table: the out-of-image error is a hint when it fires, but a small offset keeps every point inside the image, so look at the pixels (below: how it was found for this deposit). |
| `radius` | Default 0, one pixel per point. With radius r every pixel whose centre is within r pixels of a point's pixel is marked too, a pixel in reach of several points taking the nearest. The tables state no size, so a disc is a drawing aid, not the cell's extent. |

No param needs `harness describe`: every choice above is listed by the snippet's own errors or is a url of the
binding.

## Known limits

- One marks table per label, and one observer per label. An observer's label needs a raw of exactly the images
  that observer marked.
- An image with no row in the marks table cannot be bound as "annotated, nothing found": the table cannot tell
  that from "not annotated", so it raises.
- The grid is the first image's. A set whose images differ in size is refused by the image form at read, not
  by the label at open.
- The label's first image header is read at open; for a deflated zip member that stages the member whole (in a
  binding that also binds the images as raw it is a cache hit).
- Fractional coordinates, polygons, boxes and tables without an `image_id` column are not read. `origin` is a
  shift only: no scale, flip or rotation.
- The tables are parsed whole in memory (comma-separated, UTF-8 with or without a byte order mark).
- Only run on synthetic files over a local range server, not on real data: grey TIFFs, stored zip members,
  plain URLs with percent-encoded names, `radius`, the images in another order than the zips'.

## Tested on

`zenodo-24809804-nih3t3-hemocytometer-trypan-blue` (examples/). The TIFF members are deflated, so each is
staged whole. Every number below is from all 53 images and all rows of both marks tables.

- **Images.** All 53 TIFFs (14 + 13 + 13 + 13 at the roots of the four raw zips) were read: each is one
  uncompressed RGB page, 2048x3072, uint8; `zcyx` [53, 3, 2048, 3072]. `images.csv` has 53 ids S01..S53 and 53
  file names, the same names as the members. Plane order is not id order: plane 0 is `h2 2_Image001_ch00_SV.tif`
  = S23, and S01 is plane 28.
- **`marks_A1.csv`** (the example binding's label; `classes: [live, dead]`). 2719 rows, 2047 live and 672 dead,
  on all 53 ids (7 to 164 per image), all whole numbers. Read back through the snippet, every plane holds
  exactly its id's rows: 2712 marked pixels, 2042 live and 670 dead, because 7 rows repeat the pixel of an
  earlier row of their image (three of them with the other class) and the later row is kept.
- **A1's frame.** The marks are in pixels of the image as written. All 2719 are inside the image and inside the
  two counted squares `images.csv` gives for their image. Local contrast (std of the mean of R, G, B in a 15x15
  window; a cell is a spot of contrast on a smooth field) is 19.8 at the marks, against 4.3 to 5.7 with the marks
  moved 30 px in x or y, 5.4 and 5.9 with `crop_x0, crop_y0` subtracted or added, 3.9 and 6.9 mirrored in x or
  y, 7.0 with x and y exchanged, and 4.2 at random places in the squares. Over moves of -40..40 px in steps of
  4 it peaks at no move. Blue minus red is 104.7 at the dead marks, 35.3 at the live ones and 70.9 at random
  places in the squares, as Trypan blue has it. The marks are hand clicks near a cell, not centroids: the nearest
  observer mark (shifted, see below) is a median 9.5 px away, in no common direction (mean offset 1.2 px in x
  and in y), and drawn on S13 several rings sit beside the cell they mean.
- **`marks_O1-O4.csv`** (`observer`, `origin: [crop_x0, crop_y0]`; not in the example binding). 5829 rows:
  O1 1183 on 27 images, O2 1652 on 26, O3 1447 on 26, O4 1547 on 27. Each image was marked by two observers,
  so no observer has all 53: with the four raw globs as `images` the snippet raises and lists the observer's
  files. Bound to the images each observer marked, all four open (`zyx` [27 or 26, 2048, 3072] uint16) and every
  plane holds exactly its rows: 1183, 1633, 1443 and 1547 marked pixels (19 rows of O2 and 4 of O3 share a pixel
  with a later row), numbers up to 180. `harness smoke` passes for O1 on a raw of its 27 images.
- **The observers' frame: the issue's open question.** These marks are **not** in pixels of the image as
  written, although the deposit's README says all coordinates are: each is written with its image's
  `crop_x0, crop_y0` added. As written, x reaches 3184 and y 3016 on 3072x2048 images, 2580 of the 5829 marks
  are outside their image (the snippet refuses to open them), and of the 3249 inside, the local contrast is 5.5,
  that of an empty place. With `origin: [crop_x0, crop_y0]` all 5829 are inside the image and inside the
  counted squares (the issue's example, O1's S01 mark at y 1315 beyond the square's y 234..1152, is y 1141 once
  S01's crop_y0 174 is subtracted), the contrast is 29.1 against 4.2 to 4.4 with the marks moved 30 px, it peaks at no further move, and the nearest
  A1 mark is a median 12 to 15.5 px away per observer (201 to 286 px as written; 203 to 295 px with the origin
  subtracted twice). Drawn on S13, the shifted marks of O1 and O2 sit on the cells.
- **Harness.** `smoke` on the example binding: ok, raw [53, 3, 2048, 3072] and label [53, 2048, 3072],
  15,085,487 bytes from an empty cache (the tables and the first image), one warning (the record gives the
  label no dtype). Reading all 53 images cost 656,327,033 bytes. `crop --n 4` made 4 crops with
  `labels/manual_gt-cell-points.png` (8 and 3 marked pixels on the two crops placed on annotations) and
  `preview` drew them; `verify` passed everything but `crop.json has no licence`, which is the issue's record
  block having no licence field, not the crops.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
