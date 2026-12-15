# tiff-csv-manifest-sizes-i515

Reads a set of single-page grey TIFF files whose names are the rows of a **CSV manifest**, one file per z plane
(`zyx`), where the files **differ in height and width and the manifest does not say how**. It is for a dataset
whose folders cannot be listed (a HuggingFace dataset repo: `resolve/main/images/` answers 404 and its `tree/`
page is not a directory index) but which ships a table of its files.

`tiff-csv-manifest-canvas-i291` reads such a manifest too, but takes every size from a shape column and refuses
a name with a `+` in it. This snippet **measures**: when an array is opened it reads the TIFF header of one file
per selected row, so it knows every row's height and width, and the binding chooses between **one array per
size** (nothing added) and **a canvas** (files of several sizes on planes of the largest, 0 beyond each file).
It percent-encodes names into urls.

- **URL.** One plain url: the manifest, a CSV with a header line (UTF-8, comma separated, quoted cells allowed).
  No glob, no zip member.
- **`column`** (required). The header of the column that holds each file's name. A name becomes one segment of
  the file's url, **percent-encoded**: every character but letters, digits and `._~-` is written `%XX`, so
  `SAG1_MAX_DCS1+IAA__p0` is asked for as `SAG1_MAX_DCS1%2BIAA__p0`, and a name cannot point the reader at
  another folder or host. A name that is empty, `.` or `..`, or holds a slash or a control character raises; so
  does a name that occurs twice among the selected rows.
- **`files`** (required). The path of a row's file relative to the manifest's folder, with `{name}` once where
  the row's name goes: `images/{name}.tif` for the raw, `masks/{name}.tif` for its labels. No `..`, no leading
  `/`, no scheme: the files are below the folder the manifest is in, on its host.
- **`where`**. `{column: value}` or `{column: [values]}`. A row is read only when its cell in every named column
  is the value, or one of the values, compared as text (`{domain: literature}`). A value the column does not
  hold raises and lists the column's values with their row counts.
- **`sizes`**. The path, written as `files` is, of the files that are measured: at open the snippet reads the
  TIFF header of `sizes` for every row that `where` keeps (four at once) and takes its height and width as the
  row's. By default it is `files`. Give a raw and its labels **the same `sizes`**: both then divide the rows by
  the same measurements, so plane k of the label is the mask of plane k of the raw whatever the files say, and a
  file whose own height or width is not the measured one raises when it is read. Name the smaller files: a
  header costs the file's first megabyte or the whole file, whichever is less (the example's 556 masks cost
  25 MB to measure, staged whole; its images' headers would cost 531 MB).
- **`size`** says which of the selected rows the array holds.
  - `size: [height, width]`: the files that measure exactly that. **Each plane is its file**; nothing is added.
    One array per size reads a set whose files have a few sizes.
  - `size: canvas`: all of them. Every plane is the largest measured height and the largest measured width
    among the array's files; a file sits unchanged at the **top left** of its plane (file pixel (y, x) is plane
    pixel (y, x)) and the rest of the plane is 0. **This adds pixels the files do not hold**; see *What the fill
    means*. The canvas is measured, not given, so it is never larger than its files need.
  - Left out: all rows where they measure one size, and an error where they differ. That error, like the one
    for a size no file has, lists every measured size with its file count, and the largest height and width.
  - Nothing is cropped or resampled either way.
- **`within: [height, width]`** and **`larger_than: [height, width]`** select rows by measured size before
  `size` is applied. `within` keeps the files that fit in the box (height <= its height and width <= its
  width), `larger_than` those that do not fit in it. A chain of arrays, each `larger_than` the previous one's
  `within`, holds every row once, each with a canvas close to its files. The boxes are the binding's; the
  canvas of each array is what its files measure.
- **`count`**. The number of planes after `where`, `within`, `larger_than` and `size`. Open fails on another
  number, so a manifest that changed, or a file that changed its size, is noticed instead of shifting z.
- **`dtype`**. A whole-number dtype (`uint16`) for an array whose files do not share one: a file of another
  whole-number dtype is read as it when every value read fits and raises otherwise, so nothing is changed
  silently. Left out, the array has its first file's dtype, and a file of another dtype raises: at open, with
  the dtypes and their file counts, when the files themselves were measured (`sizes` left out or equal to
  `files`), else when the file is read.
- **Order.** The selected rows are sorted by name as strings, whatever the manifest's row order. z index k is
  the k-th name. A raw and its labels take the same `column`, `where`, `sizes`, `size`, `within`, `larger_than`
  and `count` and differ in `files` (and `dtype`) only.
- **Files.** One series, one page, axes `YX`, stored in strips: any dtype tifffile reads, any compression
  imagecodecs decodes. A colour, multi-page or tiled file raises and says what it is (the measured files and
  each array's first file at open, the others when they are read).
- **Axes.** `zyx`, always with a z axis, also for one file. **Voxel size:** `None` (the manifest has none, and
  the resolution tags of the example's files are the writer's default 1).
- **Reads.** `read` decodes the rows it is asked for and no more: of an uncompressed file those rows, of a
  compressed file the strips that hold them (the strips of the last file read are kept decoded, so neighbouring
  regions of one plane cost one decode). A file of at most 8 MiB is staged whole with `io.fetch` when it is first
  read: that is one request, where its 1 MiB blocks by range would be one each (and two each on a host that
  redirects every request, as HuggingFace does, which limits requests, not bytes), and the file stays in the
  dataset cache for the next job. A longer file is read by range, only the blocks that hold the rows asked
  for; a file whose host serves no ranges is staged whole. Nothing but the manifest and headers is read at open.
- **Access.** `plane` when the first file is staged whole (at most 8 MiB) or is one compressed strip: any
  region of it costs the file. `chunk` when it is longer and its rows can be taken apart (several strips, or
  uncompressed). It is the first file's; another file of the array may be stored the other way and is still
  read correctly, only at another cost.

## What the fill means

- With `size: [height, width]` there is no fill: every plane is one file.
- With `size: canvas` the 0 beyond a file's height and width is not data. In a raw array it is black that the
  image does not hold; in a label array it reads as background, although nothing is known there. A raw file may
  hold real 0 pixels too, so fill cannot be told from data by its value.
- The harness draws crops anywhere on the canvas, so a crop near the bottom or right edge of a plane can show a
  file's edge with black beside it, and its intensity stretch then includes the fill. A crop that holds fill
  only is constant, and the harness's content filter drops it.
- Keep canvases close to their files with `within` and `larger_than`, and use `size: [height, width]` wherever
  many files share a size.
- The planes are independent images. z is the order of the names, not depth.

## Choosing params

Nothing has to be known about the files beforehand; the snippet's errors say what they offer.

- `column`, `files`: from the manifest's header line and the dataset's layout (`harness describe <manifest url>
  --text FILE` writes the manifest's text). A `column` the manifest does not have raises with its columns.
- `where`: a column that groups the files. A value it does not hold raises with the column's values and counts.
- `sizes`: the labels' path, on the raw and on the labels, when masks lie beside images of the same size;
  otherwise leave it out.
- `size`, `within`, `larger_than`: bind with `column`, `files` (and `where`) alone and run `harness smoke`. If
  the files differ in size, the error lists every size with its file count: take `size: [h, w]` for each size
  that many files share and `size: canvas` with `within` / `larger_than` boxes for the rest.
- `count`: the z length that `harness smoke` reports for the array in `shapes`.
- `dtype`: when open, or a read, says the files differ in dtype.

## Known limits

- The fill of `size: canvas`, above.
- Open measures every row that `where` keeps, also for an array that holds a few of them: one HEAD and one
  GET per file, four files at once. Within a job each file is asked once, whatever the number of arrays; the
  next job asks again, except for measured files of at most 1 MiB, which were staged whole, stay in the dataset
  cache and cost it a HEAD only.
- HuggingFace answers every request with a redirect first and limits the requests of an address (a 429 that
  names a wait, which the harness waits): measuring the example's 556 rows is about 2,200 requests to
  `huggingface.co`, and each file read is four more (two where it is in the dataset cache). A job that opens
  the example and reads a few planes stays below the limit; one that reads every file waits a few times.
- The file urls are not binding urls: they are made from the manifest. `crop.json` and the stage's provenance
  name the manifest (with its validators), the binding's params and the plane index, not the file; the file of
  plane k is the k-th selected name in string order. `harness fetch` and the prefetch of `harness stage` stage
  the manifest alone. An offline job (a re-stage from the dataset cache) finds the manifest and the files of at
  most 8 MiB that an earlier job with that cache read (of the measured files those of at most 1 MiB), and raises
  `HostNotAllowed` at the first file it has not.
- A url that names a branch (`resolve/main/`) follows the branch. `count` notices a manifest whose rows changed
  and files that moved between sizes; a file replaced by another of the same size is noticed only by its
  validators. A HuggingFace url can name a commit instead (`resolve/<sha>/split.csv`), which pins the manifest
  and the files.
- Grey single-page striped TIFF only: no colour (`tiff-csv-manifest-canvas-i291` reads colour as c), no
  multi-page files, tiles, pyramid levels, PNG or JPEG. A palette TIFF is read as its indices.
- `where` compares text exactly and cannot exclude a value; list the ones to keep.
- With `dtype`, a value that does not fit raises only when a region holding it is read.
- A file's own header is checked when it is read, so with `sizes` naming other files an image of another size,
  dtype or layout than expected is found at its first read, not at open.

## Example

`examples/hf-einarolafsson-toxoplasma-pv-segmentation.yaml`: the HuggingFace dataset
`einarolafsson/toxoplasma-pv-segmentation-dataset`, 556 fluorescence fields of Toxoplasma-infected cells with one
instance mask each (`images/<stem>.tif`, `masks/<stem>.tif`), named by `split.csv` (columns `stem`, `set`,
`domain`).
Neither `split.csv` nor `fields.csv` has a shape column, and six stems hold a `+`.

The binding reads all 556 pairs as 12 raw and 12 label arrays, measured through the masks (`sizes:
masks/{name}.tif`, 24 MB). The 449 lab fields of four screens measure four sizes and are one array per size
without fill: 1998x1998 (77), 1994x1994 (136), 1996x1996 (76), 2000x2000 (160). The 107 published-figure crops
measure 50 sizes from 205x220 to 1771x1771: the 14 of 1200x1200 and the one of 1771x1771 are arrays of their
size, the others lie on six canvases chosen with `within` / `larger_than` (350x350, 450x450, 600x600, 758x758,
1024x1024, 1118x1489), which their files cover to 70%, 77%, 89%, 74%, 93% and 89%. One mask of 556 is int32
(`plate2_G24_16`), so its label array has `dtype: uint16`.

All 1,112 files were read through the snippet (1.93 GB, 106 s), each as a 256x256 region and as a whole plane:
every region and plane equals tifffile's own decode of the file, with nothing but 0 beyond a file's extent;
every image has its mask's height and width and is uint16; the number of distinct ids of every mask equals
`fields.csv`'s `n_objects` (84 masks are empty; in 164 the ids are not consecutive). That includes the six `+`
files (`...SAG1_MAX_DCS1+IAA__p0`, 1024x1024, is a plane of raw 8, read after the planes before it), the
smallest crop (`lit__PMC12674569__tmpimvapk8__p-000__p22`, 207x208, on the 350x350 canvas of raw 4) and the
record's sampled lab field (`4hMEFRNF213_20250117_122515__plate1_A03_6_1`, plane 0 of raw 0, 11 ids). `harness
crop` made 8 crops whose label outlines lie on the vacuoles. The reads by range (files over 8 MiB, which this
dataset does not have), big-endian files, the size and dtype errors, names with spaces, the offline read and a
host without ranges were exercised on synthetic files over a local server. The example binding's
`snippets_commit` is the commit before this snippet's own (a binding can't name the commit that adds it); a
binding written by the worker names a commit that contains the snippet.
