# tiff-single-plane-glob-i540

Reads a set of grey TIFF files that hold **one plane each**, all of one height and width, as one array: one file
per z plane, `zyx`. It was written for a folder of 233 widefield images and 234 Cellpose masks that
`tifffile` wrote from arrays of shape `(1, 2044, 2048)`: each file has one page, but describes itself as
`{"shape": [1, 2044, 2048], "axes": "ZYX"}`, so tifffile reports the series as `ZYX (1, 2044, 2048)`. The glob
snippets for single-page tiles (`tiff-tiles-canvas-glob`, `image-tiles-glob-krokicki-344`, `tiff-zip-glob-rgb`,
`tiff-series-glob`) take the series axes at their word and refuse such a file as a stack. This snippet counts
what the file holds: one page of one sample per pixel is one plane, and axes of length 1 before `YX` are dropped.

It also pairs a raw and its labels **by name within one folder** (`<stem>.tif` with `<stem>_mask.tif`), which
`tiff-tiles-canvas-glob`'s `pair` (same name in a partner folder) cannot do. It adds no pixels: there is no
canvas, and files of another size raise.

## What it reads

- **URLs.** Each url is a glob over an HTTP directory index `<dir url>/::<pattern>`, a zip member glob
  `<zip url>::<pattern>`, a plain file or a zip member (`fnmatch` syntax). This snippet takes globs: each is
  expanded with `io.expand`, its files sorted by name, and the urls are concatenated in binding order. A glob
  that matches nothing and a file named twice raise.
- **Files.** A TIFF with one page of one sample per pixel, `MINISBLACK`, of unsigned, signed or float samples,
  either byte order, strips or tiles, compressed or not. Its series is `YX`, or has only axes of length 1 before
  `YX` (`ZYX (1, Y, X)`, `TZYX (1, 1, Y, X)`). Refused, with what tifffile reads in the file: a file of several
  pages, a single page whose description states several planes (any series that is not `(1, ..., 1, Y, X)`), a
  file of several series, RGB and other multi-sample pages, a palette and an inverted grey scale
  (`MINISWHITE`). A file that is not a TIFF raises and says so.
- **One shape and dtype.** The array's `y`, `x` and dtype are the first file's. A file of another height, width
  or dtype raises when it is read, naming both files; nothing is padded, cropped or converted.
- **Array.** Always `zyx`, also for one file; values as stored, in native byte order. z is the order of the
  files, a stack of independent images, not depth. `voxel_size_nm` is `None`: no pixel size is read (tifffile
  writes such files with a resolution of 1/1 and no unit), so it comes from the record.
- **Access** is `plane`: one file is one z plane. The harness reads a plane of that access whole when it is
  small enough to hold, and searches a whole label plane for an annotation to place a crop on; a larger plane
  it reads by region.

## Pairing a raw and its labels

Two arrays pair by position: plane k of the label must be the mask of plane k of the raw. Where the images and
masks lie in one folder and differ in the end of their names, give both arrays `suffix` and `pairs_suffix`:

```yaml
raw:    urls: ["<dir url>/::HEK293_*[0-9].tif"],  params: {suffix: ".tif", pairs_suffix: "_mask.tif"}
labels: urls: ["<dir url>/::HEK293_*_mask.tif"],  params: {suffix: "_mask.tif", pairs_suffix: ".tif"}
```

- **`suffix`** is what follows an image's name in every url and file of the array. The planes are ordered by
  the name without it (the stem), over all urls. That is one order for both arrays whatever the suffixes are;
  the two sorted listings need not agree (`x1.tif` sorts before `x10.tif`, but `x10_mask.tif` before
  `x1_mask.tif`).
- **`pairs_suffix`** is the other array's suffix. Open expands the array's urls with `pairs_suffix` in place of
  `suffix`, takes the stems of both sets, and raises unless they are the same set. The error names the files
  without a partner on either side, e.g.

  ```
  the 234 files of this array do not pair by name with the 233 files of the other kind (<name>_mask.tif with
  <name>.tif, after params.skip); 1 here have no partner: HEK293_Rep4_WT_Lo_UT13_mask.tif. ...
  ```

  Where one suffix ends with the other (`_mask.tif` and `.tif`), a glob of the shorter one can match the
  longer one's files. On the array of the longer suffix the snippet leaves such matches out of the partner set
  (`HEK293_*.tif` stands for the images there). On the array of the shorter suffix the urls must not match them:
  `HEK293_*.tif` raises and says so; `HEK293_*[0-9].tif` matches the images only.
- **`skip`** names files (the part after the last `/`) that are left out: here the one mask without an image.
  Give both arrays the same list. Each name must be a file of the array or of the files it pairs with; a name
  that is neither raises with the files the urls stand for.
- **`count`** is the number of planes after `skip`. Open fails on another number and states the number found.

With all four on both arrays, both open only when they hold the same stems in the same order and the stated
number of files. Without `suffix` the planes are in url order and nothing is checked between arrays; `skip` and
`count` still work, and pairing then rests on the two listings sorting alike.

## Choosing params

Every choice is made from the listing (`harness list <dir url>/`) and this snippet's own errors, which
`harness smoke` shows; no header has to be read beforehand.

- **urls:** one glob per array that matches the files of one kind and nothing else (not the file lists or
  sidecars in the folder).
- **`suffix`, `pairs_suffix`:** the ends of the two kinds of names in the listing.
- **`skip`:** open once without it: the pairing error names every unpaired file. Whether such a file is to be
  left out is the binding's decision and gets a reason.
- **`count`:** the number of files of the array in the listing minus the skipped ones; the error on a wrong
  number states the number the urls stand for.
- A file that is not one grey plane, or differs from the first file, cannot be chosen around by a param: the
  error says what the file is, and the binding needs other urls or another snippet.

## What open and read cost

- **Open:** the directory index or zip directory (once per job, kept by the harness) and the first file's
  header, one 1 MiB block. No other file is opened, so a file that differs is found when it is read.
- **Read of a region:** the file's header block and the rows of the region. Where the pixels are stored raw in
  one run (uncompressed strips, as tifffile writes them) the rows are read by range, whole rows: the transport
  reads in 1 MiB blocks, so leaving columns out saves nothing. Otherwise only the strips or tiles that the
  region meets are read and decoded; a page that is one compressed strip is decoded whole.
- **Read of a whole plane** (what the harness asks of a `plane` array of this size): the file, read through in
  one request where it is up to 8 MiB, header and pixels together, when the file was not open yet.
- The last file read stays open, so a raw patch and further patches of the same plane cost no new header.
- A deflated zip member or a server without Range is staged whole with `io.fetch`.

## Known limits

- One shape per array: files of differing height and width belong to a canvas snippet
  (`tiff-tiles-canvas-glob`), or to one array per size here.
- No `c` axis: RGB and multi-channel files raise. No stacks: a file of several planes raises.
- `suffix`/`pairs_suffix` pair files of one folder (or of one zip folder) whose names differ at the end. Files
  that pair across two folders under the same name are `tiff-tiles-canvas-glob`'s `pair`.
- Pairing compares names. It does not tell whether a mask shows its image; the binding's `reasons` say why the
  names pair, and the example states what was compared.
- A listing is trusted as the server gives it; `count` is what notices a short or changed one.
- No pixel size is read from the TIFF, also where a file states one.
- Transport failures are the harness's to retry. While this snippet was tested, `ftp.ebi.ac.uk` (through the
  job's proxy) dropped about one request in four, and a request that failed four times running ended a
  `harness smoke` once with `ProxyError: 502 Bad Gateway`; the same command passed when run again. A whole plane
  costs a HEAD and one GET per file.
- Zip members go through the same code as directory files, but were exercised on synthetic data only, as were
  compressed, tiled, big-endian, signed and float files.

## Example

`examples/s-biad4044-pyrin-puncta-hek293-widefield.yaml`: BioImage Archive S-BIAD4044, live HEK293 cells
expressing Pyrin-mStayGold on a widefield microscope, 233 images `HEK293_Rep<r>_<WT|S3A>_<Hi|Lo>_<UT|stauro><nn>.tif`
and 234 Cellpose instance masks `<image>_mask.tif` in one folder, each `uint16`, 2044x2048, one uncompressed
strip, 8,372,496 bytes. One raw and one label array of 233 planes; `HEK293_Rep4_WT_Lo_UT13_mask.tif`, which has
no image, is skipped.

What was checked on the data:

- `harness smoke`: ok, raw and label `[233, 2044, 2048]`, no warnings, 4,309,061 bytes fetched.
- Every one of the 233 planes has `<stem>.tif` in the raw and `<stem>_mask.tif` in the label at the same z.
- Four pairs were read through the snippet, as a 256x256 region and as a whole plane, and compared with the
  same files fetched whole and read with `tifffile.imread`: `HEK293_Rep1_S3A_Hi_UT01` (z 0), the planes around
  the gap `HEK293_Rep4_WT_Lo_UT12` (z 219) and `HEK293_Rep4_WT_Lo_UT14` (z 220), and the last,
  `HEK293_Rep4_WT_Lo_stauro12` (z 232). All equal.
- The unpaired mask shifts nothing: z 220 of the label is the `UT14` mask, not the `UT13` one. The `UT14` image
  has a mean of 5498 inside its own mask and 209 outside it, but 177 inside the `UT13` mask, which is what a
  label one plane off would have given.
- `harness crop --n 4`, `verify` and `preview`: 4 crops from planes 141 and 187, two placed on an annotation;
  in the overlays the mask outlines follow the cells.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
