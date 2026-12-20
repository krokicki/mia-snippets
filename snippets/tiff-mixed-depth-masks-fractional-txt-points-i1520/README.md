# tiff-mixed-depth-masks-fractional-txt-points-i1520

Reads the two kinds of annotation that a deposit keeps beside its images, **one file per image**, each as one
label over the images (`zyx`, one file per z plane; `yx` for one file). z is the image: a stack of independent
images, not depth.

1. **Binary masks as single-page grey TIFFs that are not of one sample type.** One file is a 1-bit (bilevel)
   page with the samples 0/1, the next an 8-bit page with 0/255, because two programs wrote them. The readers
   of a TIFF series refuse the second kind of file after the first (`DS01_08_gt.tif: uint8 (1024, 1024) differs
   from the first file's bool (1024, 1024); all files of one series must agree`: `tiff-series-http`,
   `tiff-series-glob`, `tiff-series-glob-checked-i584`, `tiff-http-numbered`, `tiff-pages-glob-txt-points`), and
   only when that plane is read, which a smoke of the first file does not reach.
2. **Headerless point tables in text files whose numbers have a fraction** (`44.728 58.222`).
   `txt-points-planes-i398` reads the same layout with whole numbers only, because a fraction needs one more
   thing said: where the centre of a pixel is.

Which of the two an array's urls are is **read from the first file's first bytes**: a TIFF signature
(`II*\0`, `MM\0*`, or BigTIFF's) means masks, anything else is read as text. No param chooses it and no file
name is looked at. A binding has one array for the masks and another for the tables.

## URLs (both kinds)

- **A list**: one url per image, plain or a zip member `<zip url>::<member>`; a glob (`<zip url>::<glob>`,
  `<dir url>/::<glob>`) stands for its matches in name order. The planes are the urls in the binding's order
  (globs expanded in place), so list them in the order of the raw's images.
- **`last`**: exactly one url, the first file, and the number in the last file's name. The counter is the last
  run of digits in the url's file name, counted up by 1 with the same zero padding (`DS01_01_gt.tif`, `last: 15`
  → `DS01_01_gt.tif` … `DS01_15_gt.tif`; z = number − first number). Every number in between must exist: take
  `last` from a complete file listing. A zip member is refused. The harness knows only the files in `urls`
  (validators of a crop, `derived_from` of a stage), so prefer the list where the files are few.
- A file named twice raises. Label plane i belongs to raw plane i only because both arrays list their files in
  the same order; the snippet cannot check that across arrays, so the binding's `reasons` say why they pair.

## Masks

- **Files.** Each a single-page grey TIFF (one series, tifffile axes `YX`), photometric MINISBLACK, of 1-bit
  samples or unsigned whole numbers (uint8, uint16), stored in any way tifffile and imagecodecs decode
  (uncompressed, LZW, deflate). The sample type and the compression are each file's own. Every file must have
  the first file's height and width.
- **Values, checked on every file.** A file is decoded whole and its distinct values are counted. It may hold
  0 and **one** other value: 0/1 in a 1-bit file, 0/255 or 0/1 in an 8-bit one (a file of 0 only is an empty
  mask, a file of one other value only a full one). The label is `uint8`: **1 where the stored sample is not
  0**, else 0, so the planes mean the same whatever each file's foreground value is.
  - More than two values raises: `DS01_08_gt.tif: uint8 (1024, 1024) holds 4 values (0, 1, 2, 3); a binary mask
    holds 0 and one other value … More than two values are ids or greys: read them with a reader that returns
    stored values`. Such a file is not thresholded here.
  - Two values without a 0 raises: the file does not say which is the mask.
- **Anything else raises and says what the file is**: several pages, colour, signed or real samples,
  MINISWHITE (0 is white there) or PALETTE (a sample is an index into colours), another size than the first
  file's, or a text file among TIFFs. The first file's header is checked at `open_array`, every file when it is
  read.
- **Array.** `zyx` (`yx` for one file) `uint8`, `access` `plane`: a page is decoded whole because every sample
  of it is checked, and the last plane decoded is kept. `open_array` reads the first file's header only.
- **Voxel size** is `None`: a plain TIFF's resolution tags are a print size (the 1-bit files here say 72 dpi),
  and ImageJ wrote none into the others.
- The masks take **no params** but `last`; `shape`, `columns` or `origin` on TIFFs raises.

## Point tables

- **Files.** UTF-8 text (a byte order mark is skipped), LF or CRLF lines. Every line that is not blank is one
  point: two numbers separated by spaces or tabs, whole or with a fraction or an exponent (`44.728 58.222`,
  `7 1e2`), nothing else on the line. A header line, a comma, a third column or `nan` raises with the line and
  its number. A file without points is an image without points. At most 4 MiB and 65,535 points per file.
- **Placement: the pixel whose centre is nearest.** With `columns: xy` a line `a b` is x = a (column), y = b
  (row); with `yx` the other way round. `origin` is the coordinate of the centre of the top-left pixel, so the
  point is in row `floor(y − origin + 0.5)` and column `floor(x − origin + 0.5)`, counted from 0. A point
  halfway between two centres goes to the higher pixel. Rows count down from the top row, columns right from
  the left one, as the images are stored.

  | `origin` | pixel `i` (from 0) spans | who counts so | `44.728` is in |
  | --- | --- | --- | --- |
  | `0` | `i − 0.5` … `i + 0.5` | numpy indices, scikit-image centroids | 45 |
  | `1` | `i + 0.5` … `i + 1.5` | MATLAB subscripts, `regionprops` centroids, clicks on a MATLAB image | 44 |
  | `0.5` | `i` … `i + 1` | ImageJ's measured centroids | 44 |

- **Values.** `uint16`: the pixel of a point holds the point's 1-based number among its file's points (its
  line number when the file has no blank lines), every other pixel 0. Numbers start again in every plane. 0 is
  "no point here". Of several points in one pixel the first is kept. A points table, not masks.
- **Array.** `zyx` of `params.shape`, or `yx` with `shape: [height, width]` and one file; `access` `plane`. A
  table is read whole, once, when a region of its plane is first asked for; `read` then places only the points
  inside the region. `open_array` reads the first bytes of the first file. **Voxel size** is `None`.

### Choosing `shape`, `columns` and `origin`

The files hold two numbers per point and nothing about them, so all three are required for tables and each
needs a reason in the binding. They are declared optional in `snippet.yaml` so that the snippet's own error can
answer: with one missing or wrong, `open_array` raises naming each and says what the first file holds, e.g.
`The first of the 15 files, lmk_centers_01.txt, has 72 points and starts with the lines '44.728 58.222',
'34.234 119.69', '11.745 247.13'. The file's first numbers run from 11.745 to 992.27 and its second numbers from
58.222 to 963.78; they have fractions`. No other tool is needed.

- **`shape`**: the raw's shape without its channels, `[images, height, width]` (or `[height, width]`). Take it
  from the record or from what `harness smoke` reports for the raw. The number of images must be the number of
  files. A point off the grid raises when its plane is read, with the file's ranges and which of the six
  choices of `columns` and `origin` put every point of the file on the grid.
- **`columns`**: from the documentation of the program that wrote the files; without one, lay the points over
  the masks both ways and count the points that are on an object.
- **`origin`**: from the program that wrote the files. Where that is unknown the numbers themselves can say:
  - points measured from masks are the centroids of the objects; compare them with the centroids computed from
    the mask in pixel indices: the difference is the origin;
  - points clicked on a screen lie on a lattice, the centres of the screen pixels the image was drawn across;
    the lattice's offset is the edge of the image in the writer's coordinates (see *Tested on*).
  A wrong origin moves every point by half a pixel or one, which objects tens of pixels across do not show.

## Known limits

- **A wrong `columns` or `origin` is silent where the points still fit the grid.** The binding's reasons carry
  the evidence.
- **Files are checked when their plane is read, not at open.** `harness smoke` reads plane 0 only, so a mask
  with ids, a malformed line or a point off the grid in a later file is met by `crop`, `stage` or `harness
  describe --binding --planes N`. Reading every file at open would be one request per file before anything is
  known to be needed.
- A mask page is decoded whole (`access: plane`), also where its pixels are stored uncompressed: the check of
  its values needs all of them. Meant for images of a few megapixels.
- The masks say nothing of which cell a pixel belongs to: touching cells are one region.
- uint16 masks, 0/1 in an 8-bit file, deflate, zip members, globs, `yx` columns, origins 0 and 0.5, the
  `[height, width]` form and the errors were run on synthetic files only (through the harness's `IO` over a
  local range server); the example uses plain URLs, `xy` and origin 1.

## Tested on

`zenodo-344879-yeast-bright-field` (examples/): 15 bright-field images of yeast, `DS01_NN.tif` (raw, read by
`tiff-series-http`), with the masks `DS01_NN_gt.tif` and the centre tables `lmk_centers_NN.txt`, as two labels
of `(15, 1024, 1024)`.

- **The masks are of three kinds** (all 15 fetched and read):

  | files | page | stored values |
  | --- | --- | --- |
  | `DS01_01`, `02`, `13`, `14`, `15` | 1-bit, LZW, 64-row strips | 0, 1 |
  | `DS01_03` … `DS01_11` | uint8, uncompressed, written by ImageJ 1.50i | 0, 255 |
  | `DS01_12` | uint8, LZW | 0, 255 |

  No file holds a third value, so none carries ids. Through the snippet every plane equals `file != 0` read
  with tifffile directly, whole and on regions; 14 to 26 % of each plane is foreground, in 72 to 146
  4-connected regions. The issue's cases: `DS01_01_gt.tif`, `DS01_08_gt.tif` as two urls in that order read as
  `(2, 1024, 1024)` with 152,960 and 239,637 foreground pixels, and `DS01_11_gt.tif` alone as `yx` with 210,876.
- **The tables**: 1,062 to 2,331 bytes, CRLF lines, 72 to 158 points, 1,768 in all. Every plane equals the
  table painted by hand (`plane[floor(y − 0.5), floor(x − 0.5)] = line number`); no two points share a pixel,
  so all 1,768 are in the label with the ids 1..N of their file.
- **Pairing.** Each table lies best on the mask of its own number: 89 to 99 % of its points are on a cell of
  that mask, at most 38 % on any other (15 × 15 compared).
- **`columns: xy`.** As (x, y) 1,692 of the 1,768 points are on a cell of their mask, as (y, x) 403.
- **`origin: 1`.** The numbers run from 5.7474 to 1022.3 and fit all three origins, and the masks cannot tell
  (1,692 points on a cell with each). But 3,520 of the 3,536 numbers are `0.5 + (k − 0.5) · 1024/683` for a
  whole `k`, to the 5 digits the files print (7.2467, 8.746, 11.745, …): the centres of the 683 screen pixels
  across which an image whose axis runs from 0.5 to 1024.5 was drawn. That is how MATLAB shows an image, with
  pixel centres at 1..1024, and what a click on it returns. With an axis from −0.5 (origin 0) or from 0 (origin
  0.5) none of the numbers is on the lattice. The other 16 numbers are 8 points given in whole numbers (tables
  10, 11 and 15). The sibling deposit Zenodo 344888 keeps MATLAB dot annotations under the same file names
  (`txt-points-planes-i398`).
- **Harness, on the real host.** `smoke`: ok, shapes `[15, 1024, 1024]` for the raw and both labels, 1,062,200
  bytes, in 41 seconds to 3 minutes by how long Zenodo's rate limit, which `io` waits for, held the job. Its
  two warnings, `label 0: dtype uint8 is not the record's ['bool', 'unknown']` and the same for `label 1:
  uint16`, are the presentation: the record gives
  the type of the first mask file (1-bit) and none for the tables. `describe --binding --planes 15`, which
  failed on planes 7 and 10 with the series readers: ok, the mask label one id per plane with 72 to 146
  components, the points label 72 to 158 ids of one pixel each. `crop --n 4` made 4 crops, of planes 2 and 5
  (uint8 files) and 13 and 14 (1-bit files): each crop's `labels/unknown-cell-semantic.png` equals its mask
  file `!= 0` on the crop's box and its `labels/unknown-cell-points.png` its table placed by hand (4 to 12
  points in a crop, 26 of the 27 on a cell). `verify` on the issue's record block reports only `crop.json has no
  licence` for each crop: that block has no `license`. `preview` drew them. Drawn over `DS01_01.tif`, each
  point is in the middle of a cell and the mask's outlines follow the cells. `describe` and `crop` were run
  with the files already in the job's cache, since Zenodo answered most requests of this job with 429.
- `last: 15` from the first file gives the same arrays as the 15 urls (both labels, every plane compared).
- The synthetic runs (see *Known limits*) covered: mixed 1-bit, uint8 0/255, uint8 0/1 and uint16 files in one
  series in several read orders; regions by slice, step, reversed step and single index; empty and full
  masks; each refused kind of file; stored and deflated zip members and a glob; tabs and spaces, LF and CRLF, a
  byte order mark, blank lines, two points in one pixel, an empty table; every `columns` × `origin` against a
  brute-force plane; the rounding at half pixels; and each error.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
