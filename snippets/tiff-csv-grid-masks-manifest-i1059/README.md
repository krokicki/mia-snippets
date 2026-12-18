# tiff-csv-grid-masks-manifest-i1059

Reads **single-page grey TIFF images and their masks stored as CSV pixel grids**, named by the rows of a **CSV
manifest**, one file per z plane (`zyx`), where the files **differ in height and width**. It is for a dataset
whose folders cannot be listed (a HuggingFace dataset repo: `resolve/main/test/Mask/` answers 404 and its `tree/`
page is not a directory index) but which ships a table that names its files.

A **CSV pixel grid** is a text file with no header line: one line per image row, one whole number per pixel,
separated by commas, lines ending in LF or CRLF.

```
0,0,0,1,1,1
0,0,1,1,1,1
```

Its height is its number of lines and its width the number of values in a line. It is read as an integer array
with the values as stored (0/1 stays 0/1). No other snippet reads one: the CSV snippets of this repository read
tables of points, boxes, outlines or file names.

`tiff-csv-manifest-sizes-i515` reads TIFF files of differing size from such a manifest and is where the way of
measuring and dividing by size comes from; it reads no grid and takes the manifest's cell as the file name of
both raw and label, where here the label's name differs from the name the manifest holds (`test_image_147.tiff`
names `Mask/test_mask_147.csv`).

- **URL.** One plain url: the manifest, a CSV table with a header line (comma separated, quoted cells allowed;
  UTF-8, or a one-byte encoding where it is not valid UTF-8). No glob, no zip member.
- **`column`** (needed). The header of the column that holds a file name per row. Left out or not a column of
  the manifest, the error lists the manifest's columns.
- **`pattern`** (needed). What a name in that column looks like, with `{id}` once where the names differ:
  `test_image_{id}.tiff` takes `147` from `test_image_147.tiff`. The rest is literal text, and every row's name
  must have that form; a name that has not raises, as does a name that occurs twice. Left out or not fitting,
  the error shows the first names of the column. The id becomes part of one segment of a file's url,
  percent-encoded (every character but letters, digits and `._~-`), so it cannot point the reader at another
  folder or host.
- **`files`** (required). The path, relative to the manifest's folder, of the file the array reads for a row,
  with `{id}` once: `Image/test_image_{id}.tiff` for the raw, `Mask/test_mask_{id}.csv` for its label. No `..`,
  no leading `/`, no scheme. Whether a file is a TIFF or a grid is told by its first bytes, not its name; all
  files of one array are of the kind its first file is, and another kind raises when it is read.
- **`sizes`**. The path, written as `files` is, of the files that are measured: at open the snippet takes the
  height and width of `sizes` for every row of the manifest (four at once). By default it is `files`. Give a raw
  and its label **the same `sizes`, the grids**: both then divide the rows by the same measurements, so plane k
  of the label is the mask of plane k of the raw, and a file whose own height or width is not the measured one
  raises when it is read. A grid is half the bytes of its float32 image, and once measured it is in the dataset
  cache for the label's reads.
- **`size: [height, width]`**. The array holds the rows whose measured file is exactly that size. **Each plane
  is its file**; nothing is added, cropped or resampled. Left out, the array holds all rows where they measure
  one size and raises where they differ. That error, like the one for a size no file has, lists every measured
  size with its file count. One array per size.
- **`exclude`**. A list of ids, as text (`['0248', '0797']`): rows that are left out before anything is
  measured. It is for rows whose image and grid do not have one size, so that the grid is not a mask of that
  image: a read of such an image raises, names the two sizes and the id to exclude. An id the manifest does not
  have raises. A raw and its label take the same list.
- **`count`**. The number of planes. Open fails on another number, so a manifest that changed, or a file that
  changed its size, is noticed instead of shifting z.
- **`dtype`**. For an array of grids, its whole-number dtype (`uint16`, `int32`); by default `uint8`. A value
  that does not fit raises when it is read and says what the line holds. An array of TIFFs has its first file's
  dtype, and `dtype` on it raises.
- **Order.** The rows are sorted by name as strings, whatever the manifest's row order. z index k is the k-th
  name among the rows of the array's size. A raw and its label take the same `column`, `pattern`, `sizes`,
  `size`, `exclude` and `count` and differ in `files` only.
- **TIFF files.** One series, one page, axes `YX`, stored in strips: any dtype tifffile reads, any compression
  imagecodecs decodes. A colour, multi-page or tiled file raises and says what it is.
- **Grid files.** Whole numbers (digits, an optional sign, spaces or tabs around them) separated by commas. A
  UTF-8 byte order mark and empty lines after the last row are skipped. A line with another number of values
  than the first, an empty line between rows, or a value that is not a whole number (`0.5`) raises with the
  line's number when that line is read.
- **Axes.** `zyx`, always with a z axis, also for one file. The planes are independent images: z is the order
  of the names, not depth. **Voxel size:** `None` (neither a manifest nor a grid has one, and the example's
  TIFFs carry no resolution tags).
- **Reads.** `read` decodes the rows it is asked for and no more: of a grid the text of those lines, of an
  uncompressed TIFF those rows, of a compressed one the strips that hold them. A file of at most 8 MiB is staged
  whole with `io.fetch` (one request, and it stays in the dataset cache); a longer TIFF is read by range, only
  the blocks that hold the rows asked for; a grid is always taken whole.
- **Access.** `plane`: any region of a grid, or of a TIFF staged whole or stored as one compressed strip, costs
  its file. `chunk` for TIFFs longer than 8 MiB whose rows can be taken apart (it is the first file's).

## What is read at open

A grid has no header: its size is its lines. To measure it the snippet stages the file whole and counts its
line ends and the commas of its first line. No value is parsed at open, and the first read of each file checks
what was counted. A TIFF is measured by its header (the whole file where it is at most 8 MiB). Of an array's own
files, the first is opened for its kind and dtype.

Every row of the manifest is measured, also for an array that holds a few of them. Within a process a file is
measured once, whatever the number of arrays.

## Choosing params

Nothing has to be known about the files beforehand; the snippet's errors say what they offer.

- `column`, `pattern`, `files`: from the manifest's header line and first rows and the dataset's layout
  (`harness describe <manifest url> --text FILE` writes the manifest's text). A binding with `files` alone
  raises with the manifest's columns; with `column` too, with the column's first names.
- `sizes`: the grids' path, on the raw and on the label.
- `size`: bind with `column`, `pattern`, `files` and `sizes` and run `harness smoke`. If the files differ in
  size, the error lists every size with its file count: one raw and one label for each.
- `count`: the file count the same error gives for the size.
- `exclude`: when a read says an image is not the size of the file measured for its row. Only a read finds such
  a row (the images are not measured at open), so read every plane of a new binding once before trusting it;
  then lower `count` by the rows excluded.
- `dtype`: when a read says a grid's values do not fit uint8.

## Known limits

- Open costs the grids: one HEAD and one GET per row of the manifest, and the grids' bytes the first time (the
  example: 164 grids, 59 MB, for the test manifest and 2,001 grids, 764 MB, for the train manifest). The grids
  then stay in the dataset cache, where a later job finds them for a HEAD each.
- HuggingFace answers every request with a redirect first and limits the requests of an address (3,000 file
  requests in five minutes; a 429 that names a wait, which the harness waits). A job that opens the example
  comes close to that limit or passes it and then waits for the next window: with the grids already in the
  cache, `harness smoke` of the example took half a minute in a fresh window and 4.5 minutes in a used one, and
  reading every image and mask 10 to 13 minutes.
- An image that is not the size of its grid is found when it is read, not at open: the images are not measured.
  `exclude` leaves such rows out once they are known.
- One array per size, no canvas: a manifest whose files have many sizes needs as many raw and label arrays (the
  example has 36 of each), and a size that one file has is an array of one plane.
- The file urls are not binding urls: they are made from the manifest. `crop.json` and the stage's provenance
  name the manifest (with its validators), the binding's params and the plane index, not the file; the file of
  plane k is the k-th name, in string order, among the rows of the array's size. `harness fetch` and the
  prefetch of `harness stage` stage the manifest alone. An offline job finds the manifest and the files that an
  earlier job with that cache read, and raises `HostNotAllowed` at the first file it has not.
- A url that names a branch (`resolve/main/`) follows the branch. `count` notices a manifest whose rows changed
  and files that moved between sizes; a file replaced by another of the same size is noticed only by its
  validators. A HuggingFace url can name a commit instead (`resolve/<sha>/...`), which pins the manifest and
  the files.
- Grey single-page striped TIFF and comma-separated grids of whole numbers only: no colour, multi-page or tiled
  TIFF, no grid with another separator, with a header line or with fractions (a mask stored as floats).
- A grid's lines are checked when they are read: a line of another length than the first, or a value that does
  not fit the dtype, is found at the first read that holds it, not at open.
- A mask is a label only where it means one. The snippet reads the numbers; the binding says what they are.

## Example

`examples/hf-heath-afm-lab-afmlevel-afm-levelling-masks.yaml`: the HuggingFace dataset
`Heath-AFM-Lab/afMLevel-data`, 2,165 atomic force microscopy height images (float32 TIFF, written by MATLAB,
uncompressed, one strip) with a manually levelled copy and a binary foreground mask each, in two folders:

```
test/test_data_sources.csv         164 rows, column new_name: test_image_000.tiff ...
test/Image/test_image_NNN.tiff     test/Levelled/test_levelled_NNN.tiff    test/Mask/test_mask_NNN.csv
train/training_data_sources.csv    2,001 rows, column new_name: train_image_0000.tiff ...
train/Image/train_image_NNNN.tiff  train/Levelled/train_levelled_NNNN.tiff train/Mask/train_mask_NNNN.csv
```

The two tables name the source of each image and so serve as manifests. The images measure 128x128 to
1024x1024, 15 mask sizes in the test folder and 21 in the train folder, some one pixel narrower than a power of two
(512x511, 1024x1023). The masks are grids of `0` and `1`, 1,088 of them with LF and 1,077 with CRLF line ends.

The binding reads 2,149 image and mask pairs as 36 raw arrays (the images) with one label each (the masks),
one pair of arrays per manifest and size. 16 rows of the train table are excluded: their mask is not the size of
their image (`train_image_0248.tiff` is 512x512 and its mask 256x256; `train_image_0797` to `0811` are 400x400
and their masks 250x250 or 512x1024), so those images have no mask in this dataset. Every bound image and mask
was read whole once: each image has its mask's size, and the masks hold 0 and 1 only. The levelled images are not bound; `files:
'Levelled/test_levelled_{id}.tiff'` reads them the same way.
