# tiff-stem-paired-folders-canvas-i1031

Single-page grey TIFF images of differing height and width in one HTTP folder and their label TIFFs in another,
paired by file stem where the two names differ at the end and where pairing is partial: some images have no label
and some labels no image. One pair per z plane.

Written for BioImage Archive S-BIAD3411 (TEM of nerve fibre bundles in skin, with myelin and axon labels):

```
Files/Images/Case<donor>-<n>.tif           1,123 images, uncompressed ImageJ TIFF, uint16 (two uint8)
Files/Labels/Case<donor>-<n>_labeled.tif   1,108 labels, uint8, packbits, values 0 / 128 / 255
```

1,087 stems are in both folders, 36 images have no label and 21 labels no image. Nearly every pair has its own
size: 1,079 different ones, 412 to 11712 pixels high and 372 to 16980 wide (the largest are 7056x16980 and
11712x7808, height x width), with a median height of 1452 and a median width of 1440.

The other snippets could not bind it: `tiff-tiles-canvas-glob` pairs files of the same name in two folders,
`tiff-single-plane-glob-i540` pairs by suffix within one folder and takes one size per array, and the deposit's
file lists do not pair images with labels.

## What it returns

Both arrays are `zyx` with the shape `(planes, canvas height, canvas width)`, the image array in the images'
dtype and the label array in the labels', values as stored (nothing is renumbered or scaled). `access` is `plane`.

**Planes are the stems both folders hold, ordered by stem.** A stem is a file name without its `suffix`:
`Case1-10` for `Images/Case1-10.tif` and for `Labels/Case1-10_labeled.tif`. The two listings sort differently
(`Case1-1.tif` before `Case1-10.tif`, but `Case1-10_labeled.tif` before `Case1-1_labeled.tif`), so neither
listing's order is used: both arrays order their planes by stem as strings (`Case1-0, Case1-1, Case1-10,
Case1-11, ..., Case1-19, Case1-2, ...`). Plane k of the label array is therefore the label of plane k of the image
array, whatever either listing holds. z is this order, not depth: the planes are independent images.

**A file without a partner is no plane**, in either array: an image without a label is never given a plane of
zeros, which would label what it shows as background, and a label without an image is not read. None is left out
silently: without `count` open raises with the number of planes found and the names of the files that have no
partner on either side, and with a `count` that differs from the number found it raises the same way.

**Every plane is a canvas.** The files differ in size and an array has one shape, so a file of `h x w` sits
unchanged in the centre of its plane, at rows `(height - h) // 2` to `+ h` and columns `(width - w) // 2` to
`+ w`, and the rest of the plane is 0, in the image array and in the label array alike. An image and its label
have one size and so lie at the same place. Nothing is cropped or resampled; a file larger than the canvas raises
at read, naming the file.

**A label must have its image's height and width.** Reading a label plane reads the header of that plane's image
too and raises when the two differ, naming both files and the stem to give in `skip`. Read through one job the
image's header costs nothing more when the image plane is read as well (it is in the job's block cache).

**Files.** One page of one sample per pixel, `YX`, photometric MINISBLACK; an image of whole or real numbers, a
label of whole numbers. A stack, a colour or palette image, or a file that is not a TIFF raises at read with what
tifffile finds in it. All files of one array have the first file's dtype; another raises at read.

**Voxel size: `None`.** The images of this deposit are ImageJ TIFFs that state a pixel size each (`unit=inch` with
XResolution in pixels per inch, or `unit=µm`), and not the same one: 3.050, 3.136, 3.165 and 3.229 nm in 17
headers looked at, and none in one. An array has one voxel size, so the snippet gives none; the label files state
72 dpi, a print size.

## What the fill means

- The 0 around a file is not data. In the image array it is black that the image does not contain; in the label
  array it reads as background, although nothing is known there. Where a file ends on its plane follows from its
  height and width only.
- The harness draws crops anywhere on the canvas. A crop may show a part of an image with black beside it, and a
  crop that holds no file pixel is constant, which the harness's content filter drops.
- One large file makes the planes of small files mostly fill: the canvas that holds all pairs here is
  11712x16980, of which a file fills 2% on average. The canvas error therefore offers smaller canvases with the
  stems each leaves out, and `only` binds those as an array of their own. `canvas` is measured over the planes,
  not over every file of the folders.

## Params

The image array and the label array each take their own folder as `urls` and name the other's in `partner`.

- `array`: `images` on the array whose urls are the images (the raw), `labels` on the array whose urls are their
  labels. Without it the error names the two. It decides which side's headers measure the canvas (always the
  labels': small compressed files, where an image costs a 1 MiB block) and that a label read checks its image's
  size.
- `urls`: the array's own files, as `<dir url>/::<glob>` over the folder's HTTP index (`fnmatch` syntax, expanded
  with `io.expand`) or as plain file urls; several are joined.
- `suffix`: the end of this array's file names after the stem, `.tif` for `Case1-0.tif`, `_labeled.tif` for
  `Case1-0_labeled.tif`. Every file of the urls must end with it; the error lists those that do not, which is
  where it is read from.
- `partner`: the other array's urls, as a list. A glob that matches nothing raises as `params.partner: ...`.
- `partner_suffix`: the `suffix` of the partner's files. When no stem is on both sides the error shows a file name
  of each side.
- `count`: the number of planes. Leave it out once: open raises with the number found and the names of the files
  without a partner on each side (40 names of each at most, and the counts). Read the lists first: if those files
  do pair under another name, a suffix is wrong. Open raises again whenever the number found is not `count`, so a
  listing that changed or came back incomplete is noticed instead of shifting z.
- `canvas`: `[height, width]`, the same on both arrays. Leave it out once (with `count` given): open reads the
  header of the label file of every plane, four at a time, and raises with the range of sizes, the most frequent
  ones, the tallest and the widest file, and the canvases to choose from: the one that holds every file, and
  the smaller ones at the 90th, 95th, 98th and 99th percentile of the heights and of the widths. Each is given
  with the number of planes it holds (the `count` to give with it), the share of a plane that its files fill on
  average, and the stems that do not fit it, to add to `skip`. This is the slow step: two requests per label
  file, about 20 minutes for the 1,085 here; it is done once, and an open with `canvas` reads one header.
- `skip`: stems of pairs left out of both arrays, the same list on both, e.g. `['Case36-6']`. For a pair that is
  no plane: a label whose image has another size (the read error names the stem), a file that is not one grey
  page, a label in another coding, the files larger than the canvas chosen, and a file that the server lists at
  one time and not at another, so that `count` holds either way. A stem that is on neither side raises.
- `only`: stems that alone are the planes, the same list on both arrays: a further array for the files another
  array's `skip` leaves out, e.g. the large ones with a canvas of their own (leave `canvas` out once more to
  measure it over them). Each must be a stem both sides hold; `skip` and `count` apply to them.

No param needs `harness describe`: each is chosen from the listing (`harness list <dir url>/`) or from the errors
above.

## Reading and cost

- `open_array` lists both folders (one request each) and reads the header of the array's first file.
- `read` opens the file of each plane it is asked for. Of an image stored uncompressed in one run of rows it
  takes the rows of the region by range (the transport reads in 1 MiB blocks); of a compressed file it reads and
  decodes the strips that the region meets. A read of a whole plane takes the file in one request. A region that
  lies in the fill still costs the file's header, since the file's size says where the fill ends.
- A label read adds its image's header (one block of at most 1 MiB) the first time a plane is read.
- The last file read stays open, so several regions of one plane cost its header once.

## Known limits

- The fill, above. A set whose files share one size belongs to `tiff-single-plane-glob-i540`, which adds nothing.
- Pairing compares names: it cannot tell whether two files of one stem show the same thing, beyond their having
  one height and width. The binding's `reasons` say why the stems pair.
- The canvas is measured from the labels' headers; that each image has its label's size is checked when a label
  plane is read, and an image larger than the canvas raises when it is read, not at open.
- A listing is trusted as the server gives it, and `ftp.ebi.ac.uk` does not always give the same one:
  its
  index of `Images/` listed `Case36-6.tif` as a file in one request and as an empty folder `Case36-6.tif/` in
  those of the following hour (the file's url then redirects to the folder), so one glob stood for 1,123 files
  and then for 1,122. `count` then fails the open, which is the wanted outcome, and `skip` takes such a stem out for good.
- The measuring open (no `canvas`) is some 2,000 requests, and one request that the transport gives up on ends
  it: on this deposit it was run three times and ended each time on a `502 Bad Gateway` of the job's proxy after
  some hundreds of files. The snippet retries nothing (retries are the transport's); run again, the blocks
  already read are in the job's cache. The rule itself was tested on synthetic files.
- Stems are ordered as strings, so `Case1-10` comes before `Case1-2`, and the files of `Case1` before those of
  `Case10`.
- Grey single-page TIFF only, no `c` axis, no pyramid levels. Two folders (or two sets of urls) with distinct
  files; where images and labels lie in one folder and one suffix ends with the other, the urls of each side must
  match its own files only (the open raises on a file that both sides name).
- Only HTTP directory globs and plain urls were tested; zip member globs go through `io.expand` the same way but
  were not exercised.

## Example

`examples/s-biad3411-skin-myelin-tem-masks.yaml`. One raw and one label array of 917 planes on a canvas of
3276x3056, the 90th percentile of the heights and widths, which the files fill 22% of on average. `skip` names 170
stems: `Case36-6` (listed as a file at one time and as a folder at another), `Case10-7` (its label holds 0, 85,
170, 255 where the other 1,107 hold 0, 128, 255), `Case42-1` and `Case42-2` (uint8 images among uint16 ones) and
the 166 pairs larger than the canvas, by the snippet's canvas rule applied to the sizes in all label headers,
which were read apart (see *Known limits* for why not by the measuring open itself).

Checked on the data: the snippet's count error names the record's 36 images without a label and 21 labels without
an image; `Case1-0` (2232x1524), `Case1-1` (1338x1038) and `Case1-10` (1668x1944) are planes 0, 1 and 2 of both
arrays, and read through the snippet, as 256x256 regions and as whole planes, they equal the files fetched whole
and read with tifffile, with 0 around them. All 1,108 label headers were read (uint8, one page, 1,103 packbits
and 5 uncompressed), and each paired image's byte size in `Images.json` is its label's height x width x 2 plus a
header (x 1 for the two uint8 images). The example binding's `snippets_commit` is the commit before this
snippet's own (a binding can't name the commit that adds it); a binding written by the worker names a commit that
contains the snippet.
