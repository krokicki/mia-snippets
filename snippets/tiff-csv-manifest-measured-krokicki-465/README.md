# tiff-csv-manifest-measured-krokicki-465

Reads a set of single-page grey TIFF files whose names are rows of a **CSV manifest**, one file per z plane
(`zyx`), and divides them into arrays by the **height and width their own headers give**. It is for a dataset
whose folders cannot be listed (a Hugging Face repo: `resolve/main/images/` answers 404) but which ships a table
of its files, where the files differ in size and no column says so.

It does what `tiff-csv-manifest-pattern-krokicki-21` does (`column`, `files`, `pattern` / `exclude`, `canvas`,
`count`) and adds three things:

1. **Names are percent-encoded** into the file urls, so a name may hold `+`, spaces or any other character.
2. **Sizes are measured**, by range, and an array can be the files of exactly one `size` (no fill at all), or a
   size class between two boxes (`canvas`, `larger_than`, `oversize: skip`).
3. **`dtype`** reads files of one array that store different integer dtypes as one, values unchanged.

**With `canvas` this snippet adds pixels the files do not hold**: a file smaller than the canvas has 0 beyond its
height and width. With `size` it adds nothing. See *What the fill means*.

- **URL.** One plain url: the manifest, a CSV with a header line (UTF-8, comma separated, quoted cells allowed).
  No glob, no zip member.
- **`column`** (needed). The header of the column that holds each file's name. Left out or not a column, the
  error lists the manifest's columns.
- **`files`**. The path of a row's file relative to the manifest's folder, with `{name}` once where the name
  goes: `images/{name}.tif` for the raw, `masks/{name}.tif` for its label. The default `{name}` is a file beside
  the manifest named by the cell. Write it as the path is spelled, not percent-encoded.
- **File urls.** The path (template with the name in it) is split at `/` and every part is percent-encoded as
  UTF-8, all bytes but letters, digits and `-._~`: `SAG1_MAX_DCS1+IAA__p0` becomes `SAG1_MAX_DCS1%2BIAA__p0`. A
  name may hold `/` between folders. A path with an empty, `.` or `..` part, a backslash or a control character
  raises, so every file is below the manifest's folder on its host; a `?`, `#` or `%` in a name is encoded and
  cannot start a query or stand for another character.
- **`pattern`**, **`exclude`**. fnmatch patterns (`*`, `?`, `[seq]`; case-sensitive; the whole name must match),
  one or a list. `pattern` keeps the rows whose name matches one (left out: every row), `exclude` then leaves
  matching rows out. A `pattern` that matches nothing raises with the number of rows and six names spread through
  their order.
- **Sizes.** At open the snippet reads the header of every row that `pattern` and `exclude` select, by range
  (`io.open`): height, width, dtype, and that the file is one grey page. Then one of:
  - **`size: [h, w]`**: the array holds the files of exactly that size. A plane is its file. One array per size.
  - **`canvas: [H, W]`**: every plane is H x W; a file of `h x w` occupies rows `0..h-1` and columns `0..w-1`,
    pixel (y, x) of a plane being pixel (y, x) of its file, and every other pixel is 0. Nothing is cropped: a
    file taller or wider than the canvas raises, naming the sizes that do not fit and the canvas that holds all;
    **`oversize: skip`** leaves those files out instead. **`larger_than: [h, w]`** keeps only the files that do
    not fit in that box (taller than `h` or wider than `w`). `canvas` + `larger_than` + `oversize: skip` is a
    size class, and nested boxes (`[350, 350]`; `[512, 512]` larger than `[350, 350]`; ...) give every file to
    exactly one array.
  - **neither**: the files must have one size, which is then the array's. If they differ the error lists every
    size with its number of files (the 60 most frequent, and the range of the rest), the canvas that would hold
    them all and the share of it that would be fill. `size` and the boxes are chosen from that list.
  - **`canvas` alone** (no `larger_than`, `oversize` or `measure`) measures nothing: open reads the manifest
    and, without `dtype`, the first file's header. A file that does not fit raises when it is read, with its size
    and the canvas it needs. This is for a manifest of more files than open should touch (see *Known limits*).
- **`measure`**. A path like `files`: the file of each row whose header is read for the row's size, in place of
  the array's own file. A header costs the first block of a range read, up to 1 MiB, and a file shorter than that
  whole; so where the images are large and their masks small and of the same size, the raw gives
  `measure: masks/{name}.tif` and measures through them. The raw and its label then select by the very same
  measurements. The array's own file is checked when it is read: another height or width than was measured for
  its row raises with both.
- **`dtype`**. One of `int8`, `uint8`, `int16`, `uint16`, `int32`, `uint32`, `int64`, `uint64`: the dtype of the
  array when its files do not all store the same integer dtype. Each file is converted to it with every value
  unchanged; a file holding a value that dtype cannot hold raises when it is read, with the file's value range,
  and a float file raises. Without `dtype` every file must store one dtype: when the array's own files are
  measured, open raises with the dtypes found, how many files store each, and one file of the rarest; otherwise
  the first file's dtype is the array's and a file of another raises when it is read. Either error names `dtype`
  as the way out. Choose the dtype the record gives, or the widest the error lists.
- **`count`**. The number of planes after `pattern`, `exclude` and the selection by size. Open fails on another
  number, so a manifest or a file that changed is noticed instead of shifting z.
- **Order and pairing.** The selected rows are sorted by their name as strings, whatever the manifest's row
  order; z index k is the k-th name that passed the selection. A raw and its label take the same `column`,
  `pattern`, `exclude`, `size` or `canvas`, `larger_than`, `oversize` and `count`, and differ in `files` (and
  the raw may give `measure`, the label `dtype`). Both then hold the same rows in the same order: plane k of the
  label is the mask of plane k of the raw. A name that occurs twice among the selected rows raises.
- **Files.** Single-series, single-page TIFF with axes `YX`, any integer or float dtype and any compression
  tifffile decodes, stripped or tiled. A colour or multi-page file raises. A palette file is read as its indices.
- **Axes.** `zyx`, always with a z axis, also for one file. The planes are independent images; z is the order of
  the names, not depth. **Voxel size:** `None`: the manifest has none, and the resolution tags of such files (1,
  no unit, here) are not a calibration.
- **Access.** `plane`: one file is one z plane. `open_array` stages the manifest and reads headers by range
  (`io.open`), decoding no pixel. `read` stages the file of each plane it is asked for whole (`io.fetch`, into the
  dataset cache, so a later job finds it) and decodes only the strips or tiles that hold the rows asked for; it
  returns the region, on a canvas with 0 where the region lies beyond the file.

## What the fill means

- The 0 beyond a file's height and width on a `canvas` is not data. In a raw array it is black that the image
  does not hold; in a label array it reads as background, although nothing is known there. A raw file may hold
  real 0 pixels too, so fill cannot be told from data by its value; a plane's file extent is its file's size.
- The harness draws crops anywhere on the canvas. On a canvas of at most the crop size a crop is the whole plane:
  the file at the top left and fill beside it. On a larger canvas a crop can cut a file and can hold fill only;
  the harness's content filter drops a constant crop.
- Prefer `size` wherever a size has enough files to be an array of its own, and keep each canvas tight: bounds
  at the gaps of the size list keep the fill low.

## Choosing params

No param needs a look into a TIFF header or `harness describe`:

- `column`: from the manifest's header line; a wrong one raises with the columns.
- `files`: from the layout of the deposit (the record's file tree and sample urls).
- `size`, `canvas`, `larger_than`: open the array with `column` and `files` alone (and `dtype`, when the files
  mix dtypes). If the files have one size it opens; otherwise the error is the list of sizes with their counts.
  Sizes with many files become `size` arrays; the rest are divided by nested canvases.
- `measure`: when the array's own files are large (above 1 MiB each) and the paired label files are small and
  on the same grid, the label's `files`.
- `dtype`: named by the error that lists the dtypes.
- `count`: the number of planes open reports in the array's shape.

## Known limits

- The fill, above.
- Open reads one header per selected row: a HEAD and a range request each, one after the other (636 small masks
  on Hugging Face took about a minute; the headers are then held in the job's staging, and each further array of
  the binding reads them again from there in under a second). It is done for at most 5000 rows; more raise, and
  `canvas` alone, which measures nothing, is the way to read such a manifest.
- With `measure`, a row whose two files differ in size is found only when the array's own file is read.
- Without `dtype`, an array that does not measure its own files (`measure`, or `canvas` alone) finds a file of
  another dtype only when it is read.
- The file urls are not binding urls: they are made from the manifest. `crop.json` and the stage's provenance
  name the manifest (with its validators), the binding's params and the plane index, not the file; the file of
  plane k is the k-th selected name in string order. `harness fetch` and the prefetch of `harness stage` stage
  the manifest alone; the files are staged when they are read. An offline job finds the manifest and every file
  an earlier job with that cache read whole, but not the headers: an array that measures raises `HostNotAllowed`
  at open there, unless the measured files were read before.
- One manifest per array, one file per row, grey single-page TIFF only: no colour, no multi-page files, no
  pyramid levels, no PNG or JPEG.
- A plane's file is fetched whole, whatever the region: the planes of such a deposit are a few MB, and the
  harness reads a `plane` array by whole planes.
- Patterns are fnmatch, not regular expressions; `*` also matches `_` and `.`.

## Example

`examples/hf-einarolafsson-toxoplasma-pv-segmentation-r7.yaml`: 636 single-channel uint16 fields of *Toxoplasma
gondii* vacuoles and their instance masks on Hugging Face, `images/<stem>.tif` and `masks/<stem>.tif`, named by
the `stem` column of `fields.csv`. The files have 54 sizes: 2000x2000 (240), 1994x1994 (136), 1998x1998 (77),
1996x1996 (76) and 107 figure panels from 205x220 to 1771x1771. Six stems hold a `+`. One mask of 636
(`masks/plate2_G24_16.tif`) is int32, the others uint16. The binding has five `size` arrays (530 pairs, no
fill) and five nested canvases for the other 106, every raw measuring through its masks (25.6 MB in place of
615 MB of image headers); its `reasons` give the counts and the fill of each.

Tested on the real files: `harness smoke` (10 raw and 10 label arrays, 636 planes, 26 MB fetched), `harness
crop` and `harness verify`; and plane by plane against tifffile's own decode of the staged file:
`masks/plate2_A04_12.tif` (uint16) and then `masks/plate2_G24_16.tif` (int32, read as uint16),
`images/4hMEFRNF213_20250117_122515__plate1_A03_6_1.tif` and then
`images/lit__PMC11377541__44318_2024_171_MOESM11_ESM__SAG1_MAX_DCS1+IAA__p0.tif`, a 2000x2000 field, and a
205x220 panel on its 350x350 canvas. The headers of all 636 images were read once and agree with their masks in
height and width.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
