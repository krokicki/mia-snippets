# png-zip-baby-tiled-frames-i1271

Reads **BABY tiled PNGs** of one trap as a time series: one grey PNG per time point, members of a zip (or plain
URLs), whose tiles are unpacked with the JSON each file carries in its `Description` text chunk. Images become
`t z y x` stacks of their Z-sections; outline files become `t z y x` instance ids on the same grid.

Written for `edinburgh-datashare-4386-baby-yeast-segmentation-tracking` (issue #1271): `cnn_training_data.zip`,
the training data of the BABY yeast segmentation software, with
`cnn_training_data/{training,validation,testing}/{images,labels}/<exp>_posNNN_trapNNN_tpNNNN.png`.
`png-zip-canvas-glob-krokicki-73` opens these files as planes with the tiles left side by side and the time
points on z; it is not superseded, because it reads other datasets correctly. Bind these files with this snippet.

## The format

A BABY tiled PNG holds several images of one size in one grey PNG and describes itself in a `tEXt` chunk with the
keyword `Description`:

```json
{"experimentID": "...", "position": 16, "trap": 23, "tp": 111, "channel": "Brightfield",
 "tilesize": [81, 81], "ntiles": 5, "layout": [1, 5], "pixel_size": 0.263}
```

- `layout` is `[rows, columns]` of the tile grid; tile k lies in row `k // columns`, column `k % columns`; only
  the last row may be partly filled (`ntiles`).
- A tile's height and width are the file's height over the rows and its width over the columns, and must be the
  two numbers of `tilesize` (in either order: every file seen has square tiles, so the files do not say which
  comes first).
- `pixel_size` is in micrometres and becomes the voxel size along y and x. The files state no spacing between
  Z-sections, so there is no entry for z.

**Tile size and tile count are read from each file, never from params.** In this zip the tiles are 81x81
(`Julian_evolve_*`, 0.263 um) or 117x117 (`Alan_prime`, `Ivan_prime`, `Julian_prime_*`, 0.182 um), every image
has 5 tiles and a label has 1 to 10.

What the tiles are, the file says too:

| Description | folder here | tiles | array |
|---|---|---|---|
| no `cellLabels` key | `images/` (channel `Brightfield`) | the Z-sections of one stack | `tzyx`, the stored values, uint16 (uint8 for an 8-bit file), z counts tiles |
| a `cellLabels` key | `labels/` (channel `segoutlines`) | one binary outline per cell | `tzyx` uint16 instance ids, see below |
| channel `cnnpred` | `cnn_outputs/` | a network's output maps | refused: neither sections nor cells |

Pixels are presented in the orientation the PNG stores them (y = PNG row, x = PNG column); an image and its
outline file are stored alike, and the outlines lie on the cells that way.

## URLs and the order of frames

Each URL is `<zip url>::<member or glob>` (`fnmatch` syntax; the snippet takes globs, `io.expand` resolves them)
or a plain file URL. The files the URLs stand for are the frames of **one trap**:

- a file's base name must be `<trap>_tp<number>.png`; everything before `_tp` (with its folder) must be the same
  for all files. A glob that matches several traps raises and lists them with their frame counts:

  ```
  ValueError: urls: the urls stand for the frames of 31 traps, and one array is one trap's series. Choose one with
  a glob such as '<zip url>::<folder>/<trap>_tp*.png'. The traps:
  cnn_training_data/testing/images/Alan_prime_pos001_trap050 (3 frames, tp 80..82), ...
  ```

  Up to 200 traps are listed; `harness list '<zip url>'` prints every member name, which is all that is needed
  to write the glob.
- **t is the position of a file in the order of its `_tp` number**, compared as a number, not the order of the
  names. The number is the acquisition time point; each file's Description repeats it as `tp` (equal to the name
  in all 4,112 files of this zip), and a file whose Description states another time point than its name is
  refused when it is read.
- The time points of a trap need not be consecutive (`training/…/Julian_evolve_low_quality_pos007_trap006` has
  tp 11..15, 43, 44 and 146..150): t counts the files that exist, so neighbouring frames can be far apart in
  time. The bound trap has tp 107..111.
- One file alone is a series of one frame; the axes are always `tzyx`.

## Images: `t z y x`

Tile k of frame t is plane z = k, with the stored values. All frames must hold the first file's number of tiles,
tile size and bit depth; a file that differs raises when it is read, naming both files.

## Outlines: instance ids on the image grid

A label file holds one tile per cell, 0 outside the cell's outline and not 0 on it (0/255 in 8-bit files, 0/1 in
the 80 one-bit files of this zip, both read as outline = not 0). `cellLabels` gives the cells' ids in tile order:
a list, a bare number where there is one cell (`"cellLabels": 3`), or `null` with one blank tile for a frame
without cells. The snippet merges a frame's tiles into one plane of ids:

- **id** = the tile's `cellLabels` entry. Ids are distinct whole numbers from 1 to 65535, else the file is
  refused. A frame without cells is all 0. In the bound trap cells 1 and 12 keep their ids over the five frames.
- **Outlines are filled.** A cell is its outline and every pixel the outline encloses: what the background cannot
  reach from the tile's border moving along rows and columns (the rule of `scipy.ndimage.binary_fill_holes`). An
  outline that is not closed encloses nothing and stays the line it is: 9 of the 3,233 outlines in this zip.
- **A pixel under several cells gets the smallest cell** (`overlap`, default `smallest`): cells here touch along
  their outlines and buds lie over, or wholly inside, their mothers (29 cells in this zip), so the smallest on top
  keeps every cell. Measured on all 1,028 label files: 51,470 of 844,214 cell pixels (6.1 %) lie under more than
  one cell, in 1,004 frames; with the default every one of the 3,233 cells keeps pixels, and one keeps less than
  half of its own.
- **The plane is the same at every z.** The outlines are drawn once per frame, not per Z-section, and a label
  must have its raw's extent along z, so the array is `tzyx` with the Z count of the image series (`images`) and
  the frame's plane at each section. It says nothing about where along z a cell is in focus.
- The array is uint16 whatever the files' bit depth: it holds ids, not the stored 0/255 (smoke warns that the
  record says uint8).

`buds` (each cell's bud, by id), `focusStack` and `weight` are in the Description and are not presented: the
array holds the cells, not the lineage.

## Params

Neither needs anything about a file to be known beforehand, and a wrong or missing one raises with what the
files are.

- **`images`** (outline files only, needed there): the URLs of the image series the outlines were drawn on, as
  the raw's binding lists them. In this layout they are the label's own URLs with `/labels/` replaced by
  `/images/`. Open checks from the names that both series are the same trap and the same time points, lists the
  frames only one side has, and takes the Z count from the first image file. It costs the zip's directory and one
  header that the raw reads anyway. Left out, the error says the files are outlines and how many frames they are.
  Given for image files, it is refused.
- **`overlap`** (outline files only): `smallest` (default), `largest` or `background` (0 for every pixel under
  several cells). Of two cells of one size the earlier tile wins. Any other value raises with these three.

## Bytes and access

Open reads the zip's directory and the first file's header (its first 64 KiB by range from a stored member; a
deflated member is staged whole with `io.fetch`), for an outline series also the first image file's. Nothing is
decoded until `read`. A file is one deflate stream holding every tile of its time point, so a read costs its
frame: `access` is `frame`. The frame decoded last is kept, since a crop is several reads of it. The files are
small: at most 119 kB an image and 1.6 kB a label here.

## Tested on

`harness smoke` on the example binding (trap `Julian_evolve_high_quality_pos016_trap023`, 5 frames): raw and
label `[5, 5, 81, 81]`. Beyond the binding, every trap of the zip (145 traps, 1,028 frames, served from a local
copy) was opened as raw and label and every frame compared with an independent decode: the sections with the
tiles cut from the decoded PNG, the ids with a separate flood fill and merge.

## Limits

- One array is one trap. The other traps of the dataset are further arrays of a binding, each with its own glob;
  their tile sizes differ (81 or 117), which separate arrays allow.
- `seg_outputs/` files have a `cellLabels` key and read as outlines, but they are BABY's predictions, not
  annotation; `cnn_outputs/` files are refused.
- Only `tEXt` Descriptions are read (as BABY writes them); a file without one raises and names the text chunks it
  has.
- Grey PNGs only; an image series of bit depth below 8 is refused, since a decoder rescales it.
- The other archives of the record (`tracker_training_data.zip`, `Fig1_*`, `Fig3_*`) were not looked at.
