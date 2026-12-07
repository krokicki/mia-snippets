# tiff-csv-manifest-pattern-krokicki-21

Reads a set of single-page grey TIFF files whose names are rows of a **CSV manifest**, chosen by a **pattern on
the name**, one file per z plane (`zyx`). It is for a dataset whose folders cannot be listed (an S3 bucket: its
folder url is no directory index and answers 404) but which ships a table of its files, where one table lists
images and masks together, and where the files differ in height and width without a column that says so.

**This snippet adds pixels the files do not hold** when the files of an array differ in size: an array has one
shape, so every plane is a canvas, with the file's pixels unchanged at its top left and 0 beyond them. See *What
the fill means*.

- **URL.** One plain url: the manifest, a CSV with a header line (UTF-8, comma separated, quoted cells allowed).
  No glob, no zip member.
- **`column`** (needed). The header of the column that holds each file's name. Left out or not a column, the
  error lists the manifest's columns. A selected name may hold letters, digits and `._~-` only; any other
  character raises (nothing is percent-encoded, so a manifest cannot point the reader at another url).
- **`pattern`** (needed). An fnmatch pattern (`*`, `?`, `[seq]`; case-sensitive; the whole name must match), or
  a list of them: the rows whose name matches one are the array's planes. `*_DAPI.tif` takes the images of a
  manifest that lists `..._DAPI.tif` and `..._MASK.tif` rows in any order. Left out, or matching no row, the
  error says how many rows the manifest has, shows three names and counts what the names end in
  (`'_DAPI.tif' (85752 rows), '_MASK.tif' (85752 rows)`): the pattern is chosen from that.
- **`exclude`**. A pattern or a list of them (a whole name is a pattern too): matching rows are left out. Its
  use is to keep a few large files out of an array, so that its canvas stays small; another array takes exactly
  those names as its `pattern`.
- **`partner: [old, new]`**. Every selected row has a partner: the row whose name is the selected name with
  `old` replaced by `new` (`['_DAPI.tif', '_MASK.tif']`). `old` must occur exactly once in every selected name.
  A selected row whose partner is not a row of the manifest raises, with the number of such rows and three of
  them; **`unpaired: skip`** leaves those rows out instead.
- **`read: partner`**. The array reads the partner files in place of the selected rows' own.
- **Order and pairing.** The selected rows are sorted by their name as strings, whatever the manifest's row
  order; z index k is the k-th name. A raw and its label take the same `column`, `pattern`, `exclude`,
  `partner`, `unpaired`, `canvas` and `count`, and the label adds `read: partner`. Both then hold the same rows in
  the same order, the label through the partners' names: plane k of the label is the mask of plane k of the raw.
  A name that occurs twice among the selected rows raises.
- **`files`**. The path of a row's file relative to the manifest's folder, with `{name}` once where the name
  goes. The default `{name}` is a file beside the manifest named by the cell. `images/{name}.tif` reads a
  subfolder and adds an extension. No `..`, no leading `/`, no scheme: the files are below the manifest's folder,
  on its host.
- **`canvas: [height, width]`**. The shape of every plane. A file of `h x w` occupies rows `0..h-1` and columns
  `0..w-1`, so pixel (y, x) of a plane is pixel (y, x) of its file, and every other pixel is 0. Nothing is
  cropped.
  - **Left out, the snippet finds it.** At open it reads the header of every selected file and takes the largest
    height and the largest width; each file's dtype and layout are checked then too, and a file whose size has
    changed when it is read raises. A header costs the whole file (see *Access*), so this is done for at most
    500 files; more raise and ask for `canvas`. A raw and its label measure their own files, and smoke reports a
    label whose canvas differs from its raw's.
  - **Given**, only the first file is touched at open. It must hold the largest file: a file taller or wider
    raises when it is read, and the error gives the file's size and the canvas that would hold it. A canvas may be
    larger than the largest file (a square `[256, 256]` makes every 256 crop the whole plane).
- **`count`**. The number of planes after `pattern`, `exclude` and `unpaired`. Open fails on another number, so
  a manifest that changed is noticed instead of shifting z.
- **Files.** Single-series, single-page TIFF with axes `YX`, any dtype and any compression tifffile decodes. The
  first file (by name) decides the dtype; another dtype raises (at open when the canvas is measured, else at
  read). A colour or multi-page file raises.
- **Axes.** `zyx`, always with a z axis, also for one file. **Voxel size:** `None`: the manifest has none, and
  the resolution tags of such crops (1 per inch here) are not a calibration.
- **Access.** `plane`: one file is one z plane. Every file is staged whole with `io.fetch`, into the dataset
  cache, because these crops are small files (tens of KB, below one block of a range read) whose header is at
  their end. `open_array` stages the manifest and the first file (or every file, when it measures the canvas) and
  reads headers only; `read` stages the file of each plane it is asked for, decodes it, and returns the region.

## What the fill means

- The 0 beyond a file's height and width is not data. In a raw array it is black that the image does not hold;
  in a label array it reads as background, although nothing is known there. A raw file may hold real 0 pixels
  too, so fill cannot be told from data by its value; a plane's file extent is its file's height and width.
- The harness draws crops anywhere on the canvas. On a canvas of at most the crop size in y and x a crop is the
  whole plane: the file at the top left and fill beside it, included in the intensity stretch. On a larger canvas
  a crop can cut a file and can hold fill only; the harness's content filter drops a constant crop.
- Keep each canvas tight. When a few files are much larger than the rest, `exclude` them and bind them as a
  second array.
- The planes are independent images. z is the order of the names, not depth.

## Choosing params

No param needs a look into a TIFF header or `harness describe`:

- `column`: from the manifest's header line; a wrong one raises with the columns.
- `pattern`, `partner`: from the names; a `pattern` that matches nothing raises with the names' endings and
  their counts. Whether the partner of every row exists is checked at open.
- `canvas`: leave it out for up to 500 files. For more, it has to come from a measurement of the files (their
  TIFF headers), made once outside the snippet; a canvas that is too small is found only when a file that does
  not fit is read, and the error then names the canvas that file needs.
- `count`: the number of rows open reports in the array's shape.

## Known limits

- The fill, above.
- A canvas for more than 500 files is the binding's to give. The manifest of this kind of dataset has no shape
  column, a TIFF's size is in its header, and the header of these files is at their end, so finding the largest
  of N files costs N whole files; the snippet does not do that at every open for a large N.
- The file urls are not binding urls: they are made from the manifest. `crop.json` and the stage's provenance
  name the manifest (with its validators), the binding's params and the plane index, not the file; the file of
  plane k is the k-th selected name in string order (its partner, for `read: partner`). `harness fetch` and the
  prefetch of `harness stage` stage the manifest alone; the files are staged when they are read. An offline job
  finds the manifest, the files opened at open and every file an earlier job with that cache read, and raises
  `HostNotAllowed` at the first plane it has not.
- Names are not percent-encoded: a manifest whose selected names hold spaces or other characters cannot be read.
- One manifest per array, one file per row, grey single-page TIFF only: no colour, no multi-page files, no
  pyramid levels, no PNG or JPEG. A palette TIFF is read as its indices.
- Each file is read whole into memory and costs a HEAD and a GET. The manifest is parsed at every open.
- Patterns are fnmatch, not regular expressions; `*` also matches `_` and `.`.

## Example

`examples/aws-nasa-bps-microscopy-53bp1-nuclei-dapi-masks.yaml`: the NASA BPS microscopy benchmark on S3
(`s3://nasa-bps-training-data/Microscopy/`), single-nucleus crops of irradiated mouse fibroblasts written by
DIPlib as little-endian uint16 strips with the IFD at the end of the file. `DAPI_MASK_images/meta_DAPI_MASK.csv`
(columns `filename`, `dose_Gy`, `particle_type`, `hr_post_exposure`) lists 85,752 `*_DAPI.tif` crops and their
85,752 `*_MASK.tif` nucleus masks, interleaved in no order; `train/meta.csv` lists 77,177 `*_proj.tif` 53BP1
projections (deflate). How the binding divides them, and what was measured and read, is in the binding's
`reasons`. The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name
the commit that adds it); a binding written by the worker names a commit that contains the snippet.
