# mat5-xy-points-tiff-grid-i1217

A label only. It marks the rows of one point table of a MATLAB v5 MAT-file on the pixel grid of the one-plane TIFF
the points were placed on, as `uint32` instance ids: 0 background and each row's number in the table (from 1, as
MATLAB numbers rows) at its pixel. `zyx` with one z plane by default, as the readers of one-plane TIFFs present
such a file; `yx` with `axes`.

Written for `github.com/soltanianzadeh/AOOCT-RPE-cell-detection` (Soltanian-Zadeh et al., Biomed. Opt. Express
15(12), 2024): `dataset/<set>/<subject>/<stem>.tif`, an en face AO-OCT image of the retinal pigment epithelium,
and `<stem>_cellCenter.mat`, the cell centres an expert marked on it.

## What the files hold

`<stem>_cellCenter.mat` is a MATLAB v5 MAT-file (not HDF5), 2 to 5 kB: a 128-byte header and one zlib-compressed
element, the variable `cellXY`, a double array of N rows and 2 columns (151 x 2 for `FDA_ROI_Healthy/0201/00`,
375 x 2 for `IU/S1/rpe_crop`, 477 x 2 for `IU/S3/rpe_crop`). The repository's README: "the variable cellXY ...
denotes the x and y coordinates of the cells in the first and second columns, respectively". The values are
fractions of a pixel (105.347, 37.627).

The snippet parses the MAT-file itself, with numpy and zlib. It reads every variable's name, class and dimensions
from the first 4096 bytes of its element and the whole element only of an N x 2 real numeric one, so a file that
holds more than points costs little. A table of any numeric class is taken (MATLAB stores a double array in a
narrower type when its values fit); a logical, complex, sparse, cell or struct variable is not a point table.

`<stem>.tif` holds one plane: one page, grey, of any type and compression (float32 uncompressed for the FDA
images, uint8 PackBits or uncompressed for the Indiana ones). Only its header is read, for the height and width;
the paired raw reads the pixels. A TIFF of several pages is refused: the points have no plane.

## urls

Two, in any order, told apart by their first bytes: the MAT-file and the TIFF. One pair is one array, so images of
different sizes (ROIs of about 134 x 138, full fields of 500 x 490, 510 x 502, 320 x 320) are a raw and a label
each. Nothing pairs by name: where one table belongs to several registered images (the full-field healthy set
has one `*N90*_cellCenter.mat` per subject for its 8 averaging levels), bind the table once with each TIFF. Plain
URLs and zip members both work; a deflated member is staged whole.

## Params

- `key`: the variable's name, `cellXY`. Leave it out and the error lists what the file holds, for example
  `'cellXY' (double [151, 2]: column 1 (x) 3.2821 to 134.936, column 2 (y) 2.19455 to 131.241)`, beside the
  TIFF's height and width.
- `origin`: 1, 0 or 0.5, the coordinate the table gives the centre of the image's first (upper left) pixel. A row
  lies at column `floor(x - origin + 0.5)`, row `floor(y - origin + 0.5)`, counted from 0.
  - 1: MATLAB pixel coordinates, counted from 1, whole numbers at pixel centres; the image spans 0.5 to width + 0.5.
  - 0: counted from 0, whole numbers at pixel centres (array indices); the image spans -0.5 to width - 0.5.
  - 0.5: counted from 0, whole numbers at pixel corners; the image spans 0 to width (ImageJ's point coordinates).

  The file cannot say which, the three differ by a pixel at most and each gives a label of the right shape, so
  there is no default. Left out, the error gives the ranges of x and y, the span of the image under each origin
  and how many rows each leaves outside. Choose it from what wrote the table or from the code that reads it (see
  below), not from which one happens to fit.
- `outside`: what becomes of a row outside the image. `refuse` (default) raises with the first such row, the
  ranges and the count per origin. `edge` marks a row less than one pixel beyond the image's edge on the nearest
  edge pixel and still refuses one farther out. `drop` leaves every row outside unmarked; the others keep their
  numbers.
- `radius`: 0 to 16 pixels, default 0 (one pixel per row). With `radius` every pixel within that distance of a
  row's pixel is marked, a pixel in reach of several rows taking the nearest (the lower row number of two equally
  near). A mark for the eye: the table holds no cell outline.
- `axes`: `zyx` (default, `(1, height, width)`) or `yx`, to follow the raw; the harness compares axis by axis.

## The origin of this dataset

Origin 1, from the code that reads the table. The authors' loader (`utils/dataset.py` of the same repository):

    loc = points['cellXY'] - 1 #matlab to python coordinates

and `utils/utils_cell.py` looks cell centres up in a mask as `invalidMask[int(c[i,1]), int(c[i,0])]`: column 1
counts along the image's columns.

What the pixels say, measured on the three pairs named above:

- **x and y are as the README says.** RPE cells show a dark centre in these images, and the raw's mean at the
  marked pixels is 0.72, 0.77 and 0.75 of the image's mean (00, S1, S3). With the columns exchanged it is 1.02,
  0.99 and 0.98, and a row leaves the grid of 00.
- **The pixels do not settle the origin, and lean half a pixel away from 1.** The three origins give 0.72 to 0.73
  on 00: the centres are 11 to 17 pixels apart and a mark moves by one pixel at most. The nearest minimum of the
  smoothed image lies, on average over a table, to the right of and below a mark placed with origin 1 (Gaussian
  sigma 1.5 and 2.5, search windows of 3 and 5 pixels: x +0.73 to +0.95 and y -0.08 to +0.26 on 00, x +0.38 to
  +0.91 and y +0.20 to +0.53 on S1 and S3; standard errors 0.1 to 0.2). Origin 0.5 would give +0.5 on both axes
  and origin 0 would give +1; the two axes of 00 disagree with each other by more than the difference between
  the choices. The ranges say the same weakly: with origin 0.5 no row of
  the three tables is outside, with origin 1 one is (S1, row 279, x = 0.1075: 0.39 of a pixel left of the image),
  with origin 0 two of S1 and one of S3.

So the binding follows the authors' code, and a half pixel is left open: a human who knows how the centres were
marked (ImageJ's multi-point tool would give origin 0.5) can change `origin`. With origin 1, `IU/S1` needs
`outside: edge` for its one row on the border.

## Limits

- One table, one image: no canvas, no stacking. A dataset of many pairs is as many raws and labels.
- Label ids are row numbers, 1 to N, per table: the same id in two labels is not the same cell.
- Of several rows in one pixel only the lowest row number is painted (none in the three tables read: 151, 375
  and 477 rows mark as many pixels).
- A row that is not a finite number is refused under every `outside`.
- `voxel_size_nm` is None: neither file states a pixel size (the paper gives 1.17, 0.88 and 1 µm per pixel for
  the three imagers).
- `open_array` reads the table (the label's whole content, a few kB) and the TIFF's header; `read` paints the
  region it is asked for and fetches nothing.
- A big-endian MAT-file and a v7.3 (HDF5) file are refused by name.
- The record names one pair by URL. `raw.githubusercontent.com` lists no folders and the other names are not
  regular (`IU/S2/rpe_crop.tif` and `FDA_ROI_Healthy/0201/01.tif` answer 404), so the other pairs can be bound
  once the record lists their URLs.
