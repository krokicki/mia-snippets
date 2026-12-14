# tiff-volume-csv-manifest-canvas-i321

Reads a set of 3D grey TIFF volumes (multi-page, one page per z plane) whose names are the rows of a **CSV
manifest**, one file per row, as one `zyx` array. It is for a dataset whose folders cannot be listed (an S3 prefix
without a directory index answers 404) but which ships a table of its files, and whose volumes differ in depth,
height and width: here 1,025 single-cell crops, 1,016 different shapes among them.

**This snippet adds voxels the files do not hold** when the files of an array differ in size: an array has one
shape, so every file gets a slot of `params.canvas` (depth, height, width) with the file's voxels unchanged at
its origin and 0 beyond them, and the slots follow each other along z. With `depths` a slot is as deep as its
file, which leaves the fill beside the planes only. See *What the layout means*.

- **URL.** One plain url: the manifest, a CSV with a header line (UTF-8, comma separated, quoted cells allowed; a
  column without a name, as pandas writes its index, is allowed once). No glob, no zip member.
- **`column`** (required). The header of the column that holds each file's name (`CellId`). A name may hold
  letters, digits and `._~-` only; any other character raises (nothing is percent-encoded, so a manifest cannot
  point the reader at another url). A name that occurs twice among the selected rows raises.
- **`files`** (required). The path of a row's file relative to the manifest's folder, with `{name}` once where
  the row's name goes: `single_cell/struc_raw/{name}.tiff` for the raw, `single_cell/nucleus/{name}.tiff` for its
  labels. No `..`, no leading `/`, no scheme: the files are below the folder the manifest is in, on its host.
- **`where`**. `{column: value}` or `{column: [values]}`. A row is read only when its cell in every named column
  is the value, or one of the values, compared as text (`{condition: DMSO}`). A value that no row has raises an
  error that lists the column's values.
- **Order.** The selected rows are sorted by name as strings, whatever the manifest's row order; file k is the
  k-th name. A raw and its labels take the same `column`, `where`, `canvas`, `depths` and `count` and differ in
  `files` only, so they hold the same rows in the same order.
- **`canvas: [depth, height, width]`**. The slot of every file. File k is the z planes `k*depth` to
  `k*depth + depth - 1`: its voxel (p, y, x) is array voxel (`k*depth + p`, y, x), and the rest of the slot (the
  planes past the file's depth, the rows and columns past its height and width) is 0. The array is
  `(files * depth, height, width)`. A file deeper, taller or wider than the canvas raises when it is read (the
  first file at open); nothing is cropped.
  - **One selected row needs no canvas**: `where: {CellId: <name>}` without `canvas` is that file at its own
    shape, without any fill. This is how one volume per array is bound.
  - **Several rows without a canvas raise** an error that names the canvas, measured from the files: `1025 rows
    are selected ([...]) and params.canvas is missing. Their files, by their headers, are [12, 50, 55] to [43,
    198, 201] (depth, height, width, ...): give canvas: [43, 198, 201] ... With the canvas, depths: [27, 27, 26,
    ...] ...`. That reads the first 1 MiB block of every selected file, so the canvas and the depths are chosen
    by running smoke once without them and copying them from the error.
- **`depths: [d0, d1, ...]`** (with `canvas`). The depth of every selected file, in the order of the names. File
  k then takes `depths[k]` planes instead of the canvas depth: it starts at z = `depths[0] + ... + depths[k-1]`,
  the array is `(sum(depths), height, width)`, and no plane is fill only. A file whose depth is not its entry
  raises when it is read (the first file at open), so a list that is wrong or in another order cannot shift the
  planes unnoticed. The list must have one entry per selected row, none above the canvas depth.
- **`count`**. The number of files after `where`. Open fails on another number, so a manifest that changed is
  noticed instead of shifting z.
- **Files.** One grey volume per file: pages of (height, width) with one sample, along one axis that is z or has
  no name. That is a tifffile "shaped" file (`{"shape": [27, 120, 108]}` in the first page's description, axes
  `QYX`), an ImageJ `ZYX` stack, same-shaped pages without metadata (`IYX`), or a single page (depth 1). Any
  compression tifffile decodes. A file with samples (RGB), with a `T` or `C` axis, with more than three
  dimensions or with several series raises an error that states its shape and axes. The first file (by name)
  decides the dtype; a file of another dtype raises when it is read.
- **Axes.** `zyx`, always. **Voxel size:** `None`: the manifest gives none and these files' resolution tags are
  1 with no unit.
- **Access.** `plane`. Files are read by range (`io.open`), in the harness's 1 MiB blocks, and never staged whole
  unless the host cannot serve ranges (`NeedsFetch`, then `io.fetch`). `open_array` stages the manifest and reads
  the first block of the first file (the first IFD of a shaped file states the whole shape). A plane costs the
  file's first block, the blocks its other IFDs lie in (tifffile writes them at the end of the file) and the
  block of its page; a fill plane costs the file's first block only. Before the first voxel of a file is
  returned, the shape its header stated is checked against tifffile's own series (one series, as many pages as
  the depth). The file last read stays open and the last plane built is kept.

## What the layout means

- **z is not depth across files.** Within a slot, consecutive planes of one file are neighbours in z; the last
  plane of a slot and the first of the next belong to different volumes. The harness draws a crop on one plane,
  so a crop never mixes files, but a reader of the array as a 3D volume must cut it at the slots: multiples of
  the canvas depth, or the running sums of `depths`.
- **The fill is not data.** The 0 beyond a file's extent is black the image does not hold, and in a label array
  it reads as background although nothing is known there. In the dataset this was written for the raw crops are
  themselves 0 outside the nucleus mask, so the fill continues the files' own background; elsewhere it may not.
  A plane's file extent is not in the array: it is the shape of file k.
- Without `depths`, a plane past a file's depth is constant 0 and the harness's content filter drops a crop
  drawn there. With the canvas depth the largest among many files, a large share of the planes are such planes
  (43% for the example's files: of twelve `harness crop --n 4` runs, two then made 3 crops only, and `harness
  describe --binding` met a fill plane in the middle of the raw). Give `depths` whenever the depths differ.
- Height and width under the crop size make every crop the whole plane (cut to a square): the file at the top
  left, fill to the right and below.
- To have no fill at all, bind one row per array (no `canvas`); that costs one binding entry and, at every open,
  one 1 MiB block per file.

## Choosing params

- `column`, `files`: from the manifest's header and the dataset's layout (`harness describe <manifest url> --text
  FILE` writes the manifest's text; the record's sample urls show the path). A wrong column raises an error that
  lists the manifest's columns.
- `where`: one array per group of files that share a dtype; a value no row has lists the column's values.
- `canvas`, `depths`: from the error raised without `canvas` (above); `count`: the number of rows that error
  states, or the manifest's row count.

## Known limits

- The fill and the stacking along z, above.
- The file urls are not binding urls: they are made from the manifest. `crop.json` and the stage's provenance name
  the manifest (with its validators), the binding's params and the plane index, not the file; the file of plane z
  is the selected name, in string order, whose slot holds z. `harness fetch` and the prefetch of `harness stage`
  stage the manifest alone; the files' blocks are fetched when they are read. An offline job finds the manifest and
  the blocks an earlier job with that cache read, and raises `HostNotAllowed` at the first it has not.
- A canvas that is too small is noticed only when a file that does not fit is read, unless that is the first file.
- The manifest is trusted for which files exist. `count` notices rows added or removed; a file replaced by
  another is noticed by its shape, its dtype or its validators only.
- Names are not percent-encoded: a manifest whose names hold spaces or other characters cannot be read.
- Grey volumes only, one per file; no channels, time points, pyramid levels or OME multi-file sets.
- Measuring a canvas costs 1 MiB and two requests per selected file, one after the other (1.07 GB and two and a
  half minutes for 1,025 files), and the error that carries 1,025 depths is 5 kB long.

## Example

`examples/allen-npm1-nucleoli-drug-perturbation-single-cell-3d.yaml`: the Allen Cell NPM1 single-cell drug
perturbation set on `allencell.s3.amazonaws.com`, 1,025 cells named by `manifest.csv` (column `CellId`), each
with a raw crop `single_cell/struc_raw/<CellId>.tiff` (float64, rescaled to [0, 1]) and a binary nucleus mask
`single_cell/nucleus/<CellId>.tiff` (int64) of the same shape; shaped TIFFs, uncompressed, `QYX`. The binding
reads all 1,025 pairs as one raw and one label array of 25,003 x 198 x 201: each cell's own planes (12 to 43 of
them, `depths`), on a 198 x 201 canvas of which a cell covers 35% on average.

Tested on the data: the canvas `[43, 198, 201]` and the depths are those the snippet's error gives after reading
all 1,025 raw headers, and equal the shapes found by reading the first bytes of all 2,050 files apart from the
harness (every mask has its raw's shape; depths 12 to 43, heights 50 to 198, widths 55 to 201). 45 cells
(the first two by name, which are the record's two samples of 27x120x108 and 27x126x78, the last, the largest and
smallest in each dimension, and 37 drawn at random) were downloaded apart and decoded with tifffile: raw and
mask slots hold exactly those voxels at their origin and only 0 beyond (with `depths`; 8 of them without, too),
and the same cells bound one per array (no canvas) have the files' own shapes and voxels. In all 45 the masks
hold 0 and 1 only and the raw is 0 wherever the mask is 0. `harness crop` drew crops whose mask outlines lie on
the nuclei, and twelve runs of `--n 4` with different seeds made 4 crops each. The other layouts, the errors,
the region reads and the fallback for a host without ranges were exercised on synthetic files over
the harness's range server. The example binding's `snippets_commit` is the commit before this snippet's own (a
binding can't name the commit that adds it); a binding written by the worker names a commit that contains the
snippet.
