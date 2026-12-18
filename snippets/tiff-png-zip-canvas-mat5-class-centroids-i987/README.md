# tiff-png-zip-canvas-mat5-class-centroids-i987

Reads RGB histology tiles and the classified nucleus centroids that belong to them, all members of one zip:

- **`array: tiles`** (raw): the tiles chosen by pattern, one per z plane, R, G, B as the c axis (`zcyx`, `uint8`).
  A tile is a single-page 8-bit RGB TIFF or an 8-bit RGB or RGBA PNG, told apart by its first bytes.
- **`array: points`** (label): the centroids of each of those tiles, from one MATLAB v5 MAT-file per tile, marked
  on the tile's grid (`zyx`, `uint8`, semantic): 0 where there is no point and the point's class id at its pixel.

A table is the HoVer-Net style `.mat`: `inst_centroid`, N rows of (x, y) in pixels, and `inst_type`, N class
numbers (here `double [N, 2]` and `int64 [1, N]`, written by scipy). The two names are fixed; a file without
them raises with the variables it holds. No other snippet paints such a table: the MAT readers return a variable
as an image, and `png-bmp-zip-mat5-control-points-krokicki-245` reads no TIFF and paints row numbers.

Written for the GrEp dataset (Zenodo 16411413), three zips of `<set>/images/<stem>.tif|png` and
`<set>/centroids/<stem>.mat`: 141 + 19 tiles exported from QuPath as ImageJ TIFFs (pancreas, endometrium, TCGA
colorectal) and 165 PNG tiles taken from Lizard (colorectal).

## Params

Everything but `array`, `classes`, `coordinates` and `outside` is the same on a raw and its label, so plane k of
each is the same tile. No param needs `harness describe`: each error below names the choices.

- **URL.** One url: the zip, and nothing inside it. It is read by range (staged whole if the server refuses).
- **`array`**: `tiles` or `points`.
- **`images`**: `fnmatch` pattern over the member names (`*` also crosses `/`) that chooses the tiles, e.g.
  `Pancreas/Val/images/*.tif`. Planes are in the order of the member names sorted as strings. Without it, or
  when nothing matches, the error lists the zip's folders with file counts by extension and one file name each.
- **`tables`**: the member name of a tile's table from the tile's folder: `..` is one folder up and `{stem}` the
  tile's file name without extension, so `../centroids/{stem}.mat`. Needed by the label and by a raw that has
  one; without it a raw holds every tile of `images`.
- **`tables_of`**, **`unpaired_images`**, **`unpaired_tables`**: see *Pairing*.
- **`classes`** (label): the `inst_type` values in the order of their ids; see *Classes*.
- **`coordinates`** (label): `corner` or `centre`; see *Coordinates*.
- **`outside`** (label): `error` (default) or `drop`, for points whose pixel is outside their tile.
- **`canvas`**: `[height, width]` of every plane. Leave it out once: open reads the header of every tile of the
  array and raises with the sizes found, the canvas that holds them all and, for a label, how many points lie
  outside their tiles, in which tables and how far. A tile of the canvas's size fills its plane; a smaller one
  sits unchanged at row `(height - h) // 2`, column `(width - w) // 2`, its points with it, 0 around. A tile
  larger than the canvas raises at read. Tiles whose sizes differ much are better bound as several arrays by
  pattern (the Lizard tiles here by name prefix), since one canvas would be mostly fill.

## Pairing

A tile without a table is not a plane (never a plane of zeros, which would say "no nuclei"), and a table without
a tile is not read. Neither is passed over silently: open raises with the names of the tiles that have no table
and of the files in the tables' folders that are the table of no file of the zip, until the binding either pairs
them (`tables_of: {tile member: table member}`) or states their numbers (`unpaired_images`, `unpaired_tables`).

GrEp has one such case. `Pancreas/Train/images/grep_pdac_image50.tif` has no `.mat` of its name, and
`Pancreas/Train/centroids/B2016.15511_G_HE.mrxs_r1_x_46514_y_41347.mat` has no tile. They are a pair: the tile's
ImageJ `Info` names the slide `B2016.15511_G_HE.mrxs`, and the 1,297 points of that `.mat` are the points of the
tile's own ImageJ overlay to within 0.0014 pixels. The example binding pairs them with `tables_of`.

## Classes

A point's pixel holds the 1-based position of its `inst_type` in `classes`, so `[0, 1, 2]` paints `inst_type + 1`
(0 is "no point here" and cannot be a class). Without `classes`, or when a table holds a value the list lacks,
open raises with every value the array's tables hold and its number of points; nothing is dropped or merged.

The GrEp description gives 0 normal epithelium, 1 malignant epithelium, 2 other. The files add two facts:

- `Pancreas/Test/0_pancreatitis` holds `inst_type` 2 and 3 only. 3 is not in the description; the tiles' ImageJ
  overlays name those points "healthy ep cell", the name that `inst_type` 0 has in the other pancreas folders.
- The Lizard training tiles (`CRC/Lizard_subset_train`) hold 0 and 1 only: nuclei of other cells are not marked.

## Coordinates

Column 1 is x and column 2 is y, counted from 0. Whether a whole number is a pixel's corner or its centre the
tables do not say, and it differs between the two kinds of GrEp tile, so the binding states it:

- **`corner`**: the point lies in the pixel of column `floor(x)`, row `floor(y)`. Right for the QuPath tiles
  (`grep_*`: pancreas, endometrium, `CRC/TCGA_test`). Each TIFF carries its annotation as an ImageJ overlay, and
  over the 160 tiles 256,240 of the 258,586 `.mat` rows are a point of their tile's overlay (equal as float32,
  the class following the ROI's name), so the rows are ImageJ positions. They reach x = 999.66 on a 1000 wide tile.
- **`centre`**: the pixel is `floor(x + 0.5)`, `floor(y + 0.5)`. Right for the Lizard tiles (`*.png`): over the
  162,488 points of the 148 training tables x spans exactly 0 to `width - 1` and y exactly 0 to `height - 1`,
  with fractions like 24/55, which are means of the pixel indices of a mask.

MATLAB's count from 1 is not offered: the tables are written by scipy (header `Platform: posix`), and both
findings above fix the origin at 0. Two points in one pixel leave the earlier row's class there (2 pixels in the
91,692 points of the CRAG tiles; none elsewhere in the example's arrays).

**Outside.** With the default, a table with a point outside its tile raises when its plane is read (the first
plane's at open), with the count and the farthest point; `outside: drop` leaves such points out. The run without
`canvas` counts them for the whole array. In GrEp 15 of the 431,443 points the example binds are outside (QuPath tiles
only): overlay points beyond the exported tile, most within 57 pixels of its edge, those of two tables thousands
of pixels away.

## What is read

- **Open**: the zip's directory, the first tile's header (64 KiB of the member, more only for a TIFF whose tags
  lie further in) and, for a label, every table of the array. The tables are 2 to 128 KB each and lie side by
  side in the zip, a folder's within one or two of `io`'s 1 MiB blocks. Every table is checked at open:
  variables, shapes, whole-number classes within `classes`, finite positions.
- **Read**: a tile is a zip member (deflated or stored) holding a TIFF or PNG, so any region costs the whole
  member (`access: plane`); the last plane built is kept. TIFFs are decoded by `tifffile`, PNGs by
  `imagecodecs`; a PNG's alpha sample is dropped. A label plane reads its tile's header for the size.
- **Voxel size**: what the first tile's header states when it is an ImageJ TIFF with a `unit` and equal x and y
  resolution (`{y, x}` in nm; 486.19 nm for the pancreas tiles), else None. Only the first tile is asked: the
  endometrium tiles state 485.07 to 486.19 nm and the TCGA tiles 465.0 to 505.4 nm from tile to tile.
- MAT-files: level 5, little-endian, compressed or plain variables, values stored in a narrower type than their
  class. v7.3 (HDF5) and big-endian files raise. An empty table (no nuclei) gives an empty plane.

## Limits

- One zip per array; classic TIFF (no BigTIFF), one page, 8-bit RGB; 8-bit RGB(A) PNG.
- A point is one pixel: the label says where a nucleus centre was marked and which class it has, never that
  there is no nucleus elsewhere. `segmentation_type: semantic`.
- The fill around a tile smaller than the canvas is 0 in both arrays and cannot be told from data by its value.
- Sizes are learnt per tile at read; only the run without `canvas` reads every header.
