# tiff-stack-glob-montage-i908

Reads a set of **small grey TIFF stacks, one independent patch per file**, that lie side by side in a folder
served as an HTTP directory index, and presents the set as one array: the patches tiled into a montage, z kept
as each file's own pages. Written for S-BIAD3820 (DM4ISL): 6 folders of 128 files `NNN_BF.tiff`, each a 16 x 64 x
64 `uint8` patch written by tifffile (a "shaped" TIFF, description `{"shape": [16, 64, 64]}`, series axes `QYX`,
16 uncompressed pages, 68,282 bytes).

The other readers of a glob of TIFFs give the files an axis: `tiff-series-glob` takes one single-page file per z
plane, and `tiff-pages-partner-glob-i507` stacks the files along z and makes each file's pages channels. Here the
files share no axis: each is a volume of its own, and its pages are z. `tiff-zip-glob-montage-i339` builds the
same montage from the members of a zip; this one takes `<dir url>/::<glob>`.

**This snippet arranges pixels.** A patch of 16 x 64 x 64 is smaller than a crop, and one array per patch would
be one binding entry per file (768 here). So the patches of an array share one grid. See *What the montage means*.

- **URLs.** One or several, each either a glob over an HTTP directory index, `<dir url>/::<glob>` (`fnmatch`
  syntax, expanded with `io.expand`, matches sorted by name), or one file. A zip member glob
  (`<zip url>::<glob>`) is taken the same way. Several URLs are concatenated in binding order; a file named twice
  raises. A URL that is a folder (ends in `/`, no glob) raises with what the folder holds.
- **Files.** Each TIFF is a grey stack as `tifffile` reads it: one series, one sample per pixel, one page per z
  plane, with series axes `QYX` or `IYX` (tifffile's letters for the pages of a shaped or plain multi-page TIFF,
  whose metadata names no axis), `ZYX` (ImageJ, OME), or `YX` for a one-page file; size-1 axes are ignored. Any
  compression tifffile decodes, strips or tiles, either byte order, classic or BigTIFF. All files of one array
  have the first file's page count, height, width and dtype; one that differs raises when `read` reaches it,
  naming the file and both layouts. A TIFF with channels, time, colour samples or a 4D shape, several series, or
  a stack stored behind a single page, raises with its axes; a file that is no TIFF raises with its first bytes.
- **Layout.** With N files of P pages of h x w and `columns` tiles a row, file k (URL order, then name order) is
  the tile at row `k // columns`, column `k % columns`: its page z is the array's
  `[z, row * h : (row + 1) * h, column * w : (column + 1) * w]`. There are `ceil(N / columns)` rows; tiles of the
  last row after file N - 1 are 0 on every plane.
- **Axes.** `zyx` `(P, rows * h, columns * w)`; `yx` when the files have one page. One file gives the file
  itself, `(P, h, w)`.
- **`columns`** (optional). Tiles per row. The default avoids fill where a nearly square grid can: the smallest
  number from `ceil(sqrt(N))` to `2 * ceil(sqrt(N))` that divides N (16 for 128 files: 8 rows of 16; 32 for 768:
  24 rows), and `ceil(sqrt(N))`, the smallest square that holds the files, when none divides N (3 for 7 files: 3
  rows, 2 tiles of fill). `columns` of N or more gives one row of N tiles.
- **Access.** `chunk`: a region costs the files whose tiles its bounding box touches, each read once per `read`,
  four at a time. A file of at most 1 MiB (one block of `io`'s range cache, so one request however it is read) is
  taken whole and parsed from memory; a longer one is read by range, its IFDs and the pages asked for. Only the
  pages asked for are decoded; a tile's page is decoded whole. Where ranges won't do (a deflated zip member, a
  server that ignores Range) the file is staged with `io.fetch`. `open_array` reads the listing of each glob
  and the first file.
- **dtype.** The files', in native byte order (`uint8` here; the `float32` files of `DDPMstd/` read as
  `float32`). **Voxel size:** `None`, always: the files this was written for carry no calibration (resolution 1,
  unit NONE, no ImageJ or OME metadata), and the snippet does not look for one.

## What the montage means

- z is real: plane z of the array is page z of every file, so a z plane or a z run of a tile is the patch's
  own. y and x are real inside a tile only. Which tile a patch got is the order of the file names; patches that
  are neighbours in the montage are not neighbours in the specimen, and there is a seam at every multiple of h
  and w. In S-BIAD3820 the seams show: neighbouring patches differ in brightness and contrast.
- The harness draws crops anywhere on a plane, not on the tile grid. A 256 x 256 crop of 64 x 64 tiles shows
  4 x 4 patches of one z plane when it falls on the grid, and up to 5 x 5 with the ones at its edges cut
  otherwise.
- Fill is not data. The default grid has none whenever a number of columns from `ceil(sqrt(N))` to twice that
  divides N. Otherwise, and with a `columns` that does not divide N, it is at most `columns - 1` tiles at the
  end of the last row, 0 on every plane, which cannot be told from a real 0 by value; its place follows from N
  and `columns`.
- One array is one set of patches: a folder, a condition, a cell line. Tiles are not labelled, so what
  distinguishes two sets has to be two arrays (two globs).
- Two arrays over folders whose files pair by name (`BF/NNN_BF.tiff` and `GT/NNN_GT.tiff`) have their patches
  in the same tiles when both folders hold the same numbers and the grids have the same `columns`. Nothing in
  the snippet checks that the names correspond: it compares shapes only.

## Choosing params

No tool but this snippet is needed.

- **The urls.** Bind the folder itself (`.../DM4ISL_BIA_submission/DNA/`), or a glob that matches nothing: the
  error from `harness smoke` says what the folder holds, its subfolders and its files counted by suffix with the
  first and last name of each kind, e.g.

  ```
  .../DNA/ is a folder: name its files with a glob over their names, '.../DNA/::<glob>' (e.g. '.../DNA/::*_BF.tiff').
  It holds: folders BF/, DDPM/, DDPMavg/, DDPMstd/, GAN/, GT/, UncertaintyMaps/, Unet/; 1 .csv (DNA_metadata.csv)

  no member of .../DNA/BF/ matches '*.tif'. .../DNA/BF/ holds: 128 .tiff (000_BF.tiff ... 127_BF.tiff)
  ```

  One glob per array, in the folder that holds one kind of file, ending in the files' suffix
  (`.../DNA/BF/::*_BF.tiff`). A glob does not cross folders of a directory index: one URL per folder, in one
  array (several URLs) or one array each.
- **`columns`**: leave it out unless the crops' user wants a fixed width. Smoke's `shapes` shows the result,
  `rows * h` by `columns * w`.
- Whether the files are what the snippet assumes (grey z stacks of one shape) is checked by the snippet: the
  first file at open, the others at `read`, with an error that names the file and its axes.

## Known limits

- The montage, above: positions across tiles mean nothing, crops cut patches at their edges, and a grid that N
  does not fill has up to `columns - 1` tiles of 0.
- Files are checked against the first when they are read, not at open, so a set that mixes shapes fails at the
  first crop that touches the odd file.
- Every file is a HEAD and a GET of its own: a plane of 128 tiles is 256 requests (23 to 43 s from
  ftp.ebi.ac.uk as measured, four files at a time), and a 256 x 256 crop is 16 to 25 files.
- Voxel size is never reported, also for files that do carry a calibration.
- No channels, no time, no colour, no 4D stacks: `UncertaintyMaps/NNN_UncertaintyMaps.tiff` of S-BIAD3820
  (shape `[128, 16, 64, 64]`, axes `QQYX`) raises with its axes.
- No labels of its own: a folder of integer masks of the same shape reads as an array, and pairs with a raw
  array of the same grid only by the order of the names.
- File names are not exposed; tile k is the k-th URL after glob expansion.
- Zip member globs and files longer than 1 MiB were tested on synthetic files only (stored and deflated
  members; 3 MiB stacks read by range).

## Example

`examples/s-biad3820-dm4isl-insilico-labeling-benchmark.yaml`: S-BIAD3820 (DM4ISL), brightfield patches of
live hiPSC lines with their fluorescence targets and model predictions, at ftp.ebi.ac.uk. Bound: the brightfield
patches of all six organelle folders, one array per folder (`<organelle>/BF/::*_BF.tiff`, 128 files each, 768
in all), each `zyx` `(16, 512, 1024)` `uint8`: 8 rows of 16 tiles of 64 x 64, no fill. For every folder each of
the 128 tiles was compared with its file read directly by tifffile, and 200 random regions (ints, steps,
reversed slices) with the same region of the whole array. `GT/::*_GT.tiff` (DNA, Mitochondria) and the `float32`
`DDPMstd/::*_DDPMstd.tiff` (DNA) were read and compared the same way; they are not bound. The example binding's
`snippets_commit` is the commit before this snippet's own (a binding can't name the commit that adds it); a
binding written by the worker names a commit that contains the snippet.
