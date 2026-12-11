# tiff-targz-page-glob-krokicki-128

Reads one page of each TIFF member of a gzip-compressed tar archive (`.tar.gz`) as one array: the members a glob
over their names matches, one per z plane, in the order of their names.

It is for an archive of multi-page TIFFs whose pages are different things on one grid, such as one OME-TIFF per
field that holds the image as channel 0 and its mask as channel 1. `page` picks which of them an array is, so a
binding reads the raw and the label as two arrays of the same members and the same shape. `tiff-targz-members`
returns such a member with both pages as `c` of one array, and has no param to take one.

- **URL.** Exactly one per array: the archive's plain URL. The members are named by a param, not by
  `<url>::<glob>`, because `io` reads `::` as a zip member.
- **`members`** (optional): a glob over the full member names in the tar (`fnmatch` syntax, case-sensitive: `*`,
  `?`, `[...]`; `*` also crosses `/`), e.g. `PHDFM_dataset/image_*.ome.tif`. A name without glob characters is
  one member, and the scan stops at it. Only regular files match. Default: every member whose name ends in
  `.tif` or `.tiff`.
- **`page`** (optional for members of one page, needed otherwise): which page of each member the array is,
  counted from 0 in the file's page order. The same page is read of every member.
- **`count`** (optional): how many members the glob is to match. The scan stops at the `count`-th match in
  archive order; fewer matches raise. A match further into the archive is not seen, so `count` reads a part of
  a folder (the first `count` members the archive stores, then ordered by name), the same part for every array
  that names the same `members` and `count`. Without it the archive is inflated to its end. Give the reason in
  the binding.
- **`dtype`** (optional): `uint8`, `uint16` or `uint32`, for pages that hold whole, non-negative numbers in
  another dtype: class ids or a 0/255 mask saved as float64. The array then has this dtype. Every value a read
  returns is compared with its conversion, and one that is not whole, is negative, NaN or infinite, or does not
  fit raises, naming the member and the value: no value is changed. It is for labels, which a stage takes only
  as integers; it never rounds an intensity image. Without it the array has the file's own dtype, in native
  byte order.

## Choosing the params

The snippet says what the archive and its members offer; no other tool has to know the format.

- A binding with no params reads every TIFF member. When the members have several pages it raises at the first
  one (after 8 MiB of the archive), listing that member's pages with the shape, dtype and meaning of each:

  `params.page is missing: one page of each member is read, and member 'PHDFM_dataset/image_582.ome.tif' has 2
  pages, counted from 0: page 0: yx (512, 512) float64, OME channel 0 'image'; page 1: yx (512, 512) float64,
  OME channel 1 'mask'. Its OME-XML says SizeC='2' SizeZ='1' SizeT='1', DimensionOrder 'XYCZT', channel names
  ['image', 'mask']`

  A `page` the member does not have raises with the same list.
- A glob that matches nothing raises with the archive's files by folder, each folder with its first and last
  name and its number of files: `the archive holds 601 files, 601 of them named .tif or .tiff:
  PHDFM_dataset/{image_1.ome.tif ... image_601.ome.tif} (601)`. This reads the archive to its end.
- A glob that matches a member that is not a TIFF raises naming it. Members whose page differs in shape, dtype
  or meaning raise with each kind and its members by folder, so the glob can be narrowed to one of them.

**What a page is called.** A page is named `OME channel k 'name'` only where the member's OME-XML leaves no
doubt which plane the page is: one image whose planes differ in the channel alone (`SizeZ` = `SizeT` = 1,
`SizeC` = the number of pages), stored in channel order (no `TiffData`, or `TiffData` that say so, without a
`UUID` that could name another file). Otherwise the pages are listed without a name, and the note behind the
list gives what the OME-XML or the ImageJ metadata says about the file as a whole (the sizes, the dimension
order and the channel names; `channels`, `slices`, `frames`). The name is part of what the members must agree
in: a member whose page 1 is `'image'` where the others' is `'mask'` is refused, so a file with its channels
the other way round does not put an image among the masks.

## What is returned

- **Axes and shape.** `z` + the page's axes; with one member the z axis is dropped. A grey page is `yx`, so the
  array is `zyx`; a page with samples per pixel is `yxc` (or `cyx` when the samples are stored as planes), so
  the array is `zyxc`. Size-1 page axes other than y and x are dropped. y is the row and x the column as
  stored: the Orientation tag is not applied. Every matched member's page must have the first's axes, shape,
  dtype and name; the directories of all of them are read at open, so one that differs raises there.
- **Order along z.** The members' full names in natural order: runs of digits compare as numbers, so
  `image_9` lies before `image_10`, whatever order the archive stores them in. Plane `z` of the example is
  `image_<z+1>.ome.tif`. The members are separate images; z only counts them, and no z spacing is reported.
- **Voxel size.** y and x of the first member in name order: OME `PhysicalSizeX/Y` with their units, else
  `XResolution`/`YResolution` in ImageJ's `unit` or in centimetres (ResolutionUnit 3; inches are a print
  resolution and are not used). `None` when the file states none, as in the example.
- **Access** is `plane`: one member is one z plane.

## How the bytes are read

A tar.gz has no index and cannot be read by range. The archive is opened with `io.open` and its gzip stream is
inflated from the first byte, 8 MiB of compressed bytes at a time, up to the last member wanted (`count`) or
the archive's end, and nothing behind it. The archive is never fetched whole, unless the server answers no
range requests (`NeedsFetch`, at `io.open` or at the first read), where `io.fetch` stages it.

The inflated stream is not kept. The scan reads the TIFF directories of each matched member (no pixels) and
saves the inflate state at the members' starts, where the last saved state is 2 MiB or more behind, and every
32 MiB inside a long member (a state is a few tens of kB). A `read` re-enters the stream at the state before its
member:

- a page stored uncompressed in one run (as tifffile and ImageJ write it) is read by its rows: the region's
  rows are inflated and nothing is decoded, in the file's byte order;
- any other page (compressed, tiled, with a predictor) is decoded whole by tifffile and imagecodecs, and the
  last one decoded is kept, so the regions of one plane decode it once.

The arrays of one job share the archive: the first `open_array` inflates it and reads the directories of every
page, the next ones (the label after the raw) inflate nothing again. On the example the scan of all 601
members takes about 4 s after the download, the process holds about 130 MB, and a plane is read in about 6 ms.

## Known limits

- Bytes and time: an array costs the archive's compressed bytes up to its last member, on every job. Members
  deep in a multi-GB archive can pass the job's byte cap (`BudgetExceeded`); a glob that matches nothing, and
  any array without `count`, inflates the whole archive.
- One page per member. A member's other pages are not stacked: a z stack or a time series per member is read
  by `tiff-targz-members`, and several channels as `c` by that snippet too.
- The page is chosen by its number, the same in every member. The OME channel names are shown and compared,
  not selected by; a file without OME-XML, or with OME-XML outside the simple case above, gives no names and
  the members are then compared by shape and dtype alone.
- A multi-file OME-TIFF is not followed: a member is read from its own pages. Pyramid levels stored as
  SubIFDs are not pages and cannot be chosen.
- The members of one array must have one shape and dtype for the page; there is no canvas or padding.
- Pages that are not read, named as such in the list: axes other than y, x and samples (a TIFF with
  ImageDepth), complex or other dtypes that are not integers or floats.
- `dtype` checks the values a read returns, not the whole array at open: a value that does not convert raises
  at the read that meets it.
- `count` takes the first matches in archive order, which need not be the first in name order.
- A name stored twice in the archive raises; which of the two is the plane is not said.
- Only `.tar.gz`; a plain `.tar`, `.tar.bz2` or `.tar.xz` is not read. One archive per array. Zero bytes behind
  a gzip stream are skipped, as `gzip` does; other trailing bytes that are not another gzip stream are ignored.
- The voxel size is the first member's; the others are not compared.

## Example

`examples/zenodo-5841376-phdfm-root-tissue.yaml`: the PHDFM root tissue segmentation dataset (Zenodo 5841376),
confocal images of *Arabidopsis* roots with manual masks of the tissue zones. One archive,
`root-seg-dataset.tar.gz` (94,418,906 bytes), holds 601 members `PHDFM_dataset/image_1.ome.tif` ..
`image_601.ome.tif` and nothing else, in no order (`image_582` is first). Every member is 4,195,442 bytes: an
OME-TIFF written by tifffile 2021.11.2 with two uncompressed 512x512 float64 pages, OME channels `image` and
`mask`; the OME-XML of all 601 is the same apart from its UUID.

- raw: `page: 0`, `zyx` (601, 512, 512) float64, whole numbers 0..255.
- label: `page: 1` with `dtype: uint8`, `zyx` (601, 512, 512) uint8, the class ids 0..4 (0 and 1 in every
  member, 2 in 215, 3 in 233, 4 in 212).

Tested on the real archive:

- `harness smoke`: `ok`, raw and labels `[601, 512, 512]`, 94,418,906 bytes fetched (the whole archive, once
  for both arrays), one warning: `label 0: dtype uint8 is not the record's ['float64']`, which is the `dtype`
  param doing what the binding's reasons say.
- All 1202 planes read through the snippet equal, value for value, the same pages read with Python's `tarfile`
  and `tifffile.imread` from the archive fetched whole; so do 200 random regions of both arrays, regions with
  steps and negative indices, and the single members `image_582` (mask values {0, 1, 3}) and `image_592`
  ({0, 1, 2}), the two the record's sampler read.
- `harness describe --binding --planes 5`: the raw's middle plane spans 0..255; the label planes hold 2 or 3
  ids from 1..4, one connected component per id, 23% to 44% nonzero, which is what a tissue-zone mask looks
  like (the draft's label was 99.9% nonzero with 255 ids: the image).
- `harness crop --n 4`: 4 crops, no errors; in the overlays the mask outlines follow the root's edge and its
  inner zone. `harness verify` passes all 4 when the record given to `crop` names a licence; the issue's Record
  block carries none, and with it as it is `verify` reports `crop.json has no licence` for each crop and
  nothing else.

The images have a saturated background: more than half of the pixels of a field are 255, so the raw's median
is 255 on most planes. That is the data, not a mask read as the image.

The files state no pixel size (`XResolution` and `YResolution` are 1/1 with ResolutionUnit none, and the
OME-XML has no `PhysicalSize`), so `voxel_size_nm` is `None`; the record's 415.133 nm comes from the paper.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
