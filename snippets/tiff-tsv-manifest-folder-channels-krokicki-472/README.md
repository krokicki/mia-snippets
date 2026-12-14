# tiff-tsv-manifest-folder-channels-krokicki-472

Reads a deposit of single-page TIFF files that are named by the rows of a **TSV (or CSV) manifest**, laid out as
one folder per specimen with one file per channel in it, as one `czyx` array: **the folders are the z planes and a
folder's files are the channels**. It is for a deposit with too many folders to list (572 here: a directory
listing per folder failed twice on a transient 502 and an empty listing) that ships a table of its files.

- **URL.** One plain url: the manifest, a text file with a header line (UTF-8). No glob, no zip member. No
  directory is listed; the files' urls are the manifest's folder plus each row's path.
- **`delimiter`**. `tab` (the default: cells are what stands between tabs, no quoting) or `comma` (a CSV, quoted
  cells allowed). Every row must have the header's number of cells; empty lines are skipped.
- **`column`** (needed). The header of the column that holds each file's path relative to the manifest's folder,
  e.g. `Files` for rows like `normal/NCL0101/HH.tif`. A path may hold letters, digits, `._~-` and `/` between its
  folders, and nothing else: no `..`, no leading `/`, no scheme, no percent-encoding, so a manifest cannot point
  the reader anywhere but below its own folder. It must end in `.tif` or `.tiff`. Left out or wrong, the error
  lists the manifest's columns and its first row.
- **Rows.** `where` (`{column: value}` or `{column: [values]}`) keeps the rows whose cell in every named column is
  the value, or one of the values, compared as text (`{Label: "0"}`; quote numbers). `pattern` keeps the rows whose
  path matches an `fnmatch` pattern, or one of a list of them; `exclude` leaves out the rows whose path matches
  one. `*` also matches `/`, and case matters. A `where` that selects nothing raises with the values its column
  holds.
- **Planes and channels.** Of a selected path, everything before the last `/` is its **folder** and the file's
  name without the extension its **channel**: `normal/NCL0101/HH.tif` is channel `HH` of folder `normal/NCL0101`.
  The folders, sorted as strings, are z (`normal/NCL0101`, `normal/NCL0102`, `normal/NCL0103`, `normal/NCL0103.2`,
  ...), whatever the manifest's row order. The channel names, sorted as strings, are c; `channels` gives them
  instead, in the order they take on c, and pins them: open fails when the folders hold other names.
- **Every folder holds the same channels.** A folder that lacks a name, or has one besides, raises at open; the
  error names each such folder (the first 5) with what it lacks, and the manifest lines that name a file twice.
  The remedy is in the binding: leave the folder out with `exclude: "<folder>/*"` and bind it as an array of its
  own with `pattern: "<folder>/*"`, which then has its own, shorter c axis.
- **A path that several rows name is one file.** A (folder, channel) cell of the array is one file however often
  the manifest lists it, so a repeated row adds nothing and is not an error by itself. (Here it is how a missing
  file shows: the manifest names `cancer/CLC12007/MH.tif` twice and `HM.tif` not at all.) Two different paths
  that would be one cell (`a/HH.tif` and `a/HH.tiff`) raise.
- **`sample`** (needed when the files hold several samples per pixel, and only then). Files are single-page
  `YX`, or `YXS` with the samples stored together (RGB, RGBA). c is the files, so of a `YXS` file one stored
  sample is read, the 0-based `sample`, and the others are not read: with RGBA files, `sample: 0` is the red
  sample. Left out or out of range, the error says how many samples the files hold and what they are
  (photometric, extra samples). Given for grey files, it raises.
- **`count`**. The number of folders (z planes) after `where`, `pattern` and `exclude`. Open fails on another
  number, so a manifest that changed is noticed instead of shifting z. With `channels`, the array's files are
  pinned: `count` x `len(channels)`.
- **One shape.** The first file (plane 0, channel 0) decides the array: height, width, dtype, and the samples a
  file must have. Every other file must be the same in all of these (and in photometric and extra samples, which
  say what `sample` means), or the read of that file raises, naming it and both layouts. Nothing is padded,
  cropped or converted.
- **Axes.** Always `czyx`, also for one folder or one channel. **Voxel size:** `None`: a manifest has none, and
  the resolution tags of such files are print sizes (96 dpi here), not calibrations.
- **Access.** `plane`: one (c, z) plane is one file and a region of it costs the whole file, staged with
  `io.fetch` into the dataset cache. `open_array` stages the manifest and the first file and reads that file's
  header only. `read` stages the files of the planes it is asked for, one after the other, and of a file in
  several strips decodes only the strips that hold the rows asked for (a tiled file is decoded whole; these
  files are one LZW strip each, so a read decodes its file). The rows last decoded are kept, so the same plane
  read again costs nothing.

## What the layout means

- z is not depth: the planes are separate specimens (here tissue sections) in the order of their folder names,
  and neighbours along z have nothing to do with each other. c is the set of images taken of one specimen (here
  36 polarization-state pairs), so the planes of one z are registered images of the same field.
- The harness draws a crop on one (c, z) plane, i.e. from one file.
- `sample` drops the file's other samples. That is right when one sample holds the signal and the others do not
  (below); for files whose samples are separate measurements, bind one array per sample, or use a snippet that
  reads samples as c.

## Choosing params

No param needs `harness describe`: each is chosen from the manifest and from this snippet's errors.

- `column`, `delimiter`, `where`: open the manifest (it is text), or bind without `column`: the error lists the
  columns and the first row. One array per group of files that belongs together (here per class, the manifest's
  `Label`).
- `sample`: bind without it: the error says how many samples the files hold and what they are. To see which one
  holds the signal, bind one raw per sample for a moment and run `harness describe --binding`, which measures
  each array's channels (min, p1, p50, p99, max) on its middle plane: a constant sample is alpha, a sample that
  stays near 0 is empty.
- `exclude`, `pattern`: from the open error that names the folders which do not hold every channel.
- `channels`, `count`: from the manifest (count the folders and the names), or from the error that a wrong
  `count` or `channels` gives: it states the number of folders and of files per folder, and the names.

## Known limits

- The file urls are not binding urls: they are made from the manifest. `crop.json` and the stage's provenance name
  the manifest (with its validators), the binding's params and the (c, z) index, not the file; the file of plane
  (c, z) is `<z-th selected folder, sorted>/<c-th channel>.tif`. `harness fetch` and the prefetch of
  `harness stage` stage the manifest alone; the files are staged when they are read. An offline job (a re-stage
  from the dataset cache) finds the manifest, each array's first file and every file an earlier job with that
  cache read, and raises `HostNotAllowed` at the first plane it has not.
- A file the manifest names and the server does not have (or one whose layout differs) is found when it is read,
  not at open: open reads one file.
- The manifest is trusted for what exists: a file that is in a folder and not in the manifest is not read, and
  nothing is listed to find it. `count` and `channels` notice a manifest whose rows changed; a file replaced by
  another of the same layout is noticed only by its validators.
- Paths are not percent-encoded: a manifest whose paths hold spaces or other characters cannot be read.
- One manifest per array; single-page TIFF only: no multi-page files, pyramid levels, samples stored in separate
  planes, PNG or JPEG. A palette TIFF is read as its indices.
- Each file costs a HEAD and a GET and is fetched whole (35 KB to 2.5 MB here), also for a small region.
- `where` compares text exactly (`"0"` is not `"0.0"`), and a tab-separated manifest is read without quoting.
- A region across many planes is read one file after the other into memory; the whole array (13.6 GB for the
  normal class here) is a `MemoryError`, as it should be.

## Example

`examples/s-biad1989-colopola-colorectal-polarimetry.yaml`: ColoPola (BioImage Archive S-BIAD1989), Mueller
polarimetry of unstained colorectal tissue sections: 572 slice folders `normal/NCL<id>/` and `cancer/CLC<id>/`,
each with one 1024x1280 RGBA uint8 LZW TIFF per polarization-state pair (`HH.tif` ... `VV.tif`, input and output
state each of H, V, P, M, L, R), named by `full_list2.tsv` (columns `Files`, `Label`; 20,592 rows). The binding
reads the deposit as three raws from that one url: the 288 normal folders (`Label` 0) as czyx
(36, 288, 1024, 1280), the 283 cancer folders (`Label` 1) that hold all 36 files as (36, 283, 1024, 1280), and
`cancer/CLC12007`, which has no `HM.tif` (the manifest names its `MH.tif` twice, the folder's listing has 35
files and `HM.tif` answers 404), as (35, 1, 1024, 1280): 10,368 + 10,188 + 35 = 20,591 files, every TIFF the
manifest names. Each channel is the file's first sample (red), which holds the signal; in bright files it is
clipped, and the second sample rises only there (the binding's reasons give the measurement on 215 files).

Tested on the deposit: `harness smoke`, `harness crop --n 4` and `harness describe --binding` on the example
binding; eight planes of the three arrays (among them `normal/NCL0101/HH`, then `normal/NCL1103/HH` and `VV`, the
folder whose directory listing once came back empty, and two files of `cancer/CLC12007`) are equal in every pixel
to the first sample of the same files downloaded apart and decoded with tifffile; all four samples of the 215
files of six folders were read through the snippet. The selection params, the errors, files in several strips,
tiled and grey files and a comma-separated manifest were exercised on synthetic files over a local server.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
