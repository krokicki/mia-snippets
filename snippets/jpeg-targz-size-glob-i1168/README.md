# jpeg-targz-size-glob-i1168

Reads colour JPEG images, members of a gzip-compressed tar archive, as one array per image size: the members a
glob over their names matches **that have one height and width** (`size`), one image per z plane with red, green
and blue as the c axis (`zcyx`, uint8), or those of the three that `channels` names. It was written for an
archive whose folders hold crops of two sizes side by side (224x224 and 299x299 in the example), which
`image-targz-glob` cannot stack: that reader takes the first member's shape for all, opens, and fails when a
plane of the other size is read.

**Nothing is padded, cropped or resampled.** A glob whose images have several sizes is bound as several arrays,
one per size, all with the same url, `members` and `count`; each plane is one file's pixels as decoded.
`jpeg-targz-colour-canvas-glob-i1077`, which this snippet follows, reads such a set as one array instead, each
image in the centre of a canvas of fill: that is for images cut to the size of each object, where nearly every
image has a size of its own. Where the images have a few sizes, as here, one array per size adds no pixel the
files do not hold.

A tar.gz has no index, so the archive is inflated once at open, and that one pass also reads the JPEG frame header
of every image the glob matches. The sizes are therefore known before any pixel is decoded: an array holds the
images of its size and no others, and the errors state the images' sizes and the archive's folders, so no other
tool is needed to choose the params.

## What it reads

- **URL.** Exactly one per array: the archive's plain URL, a gzip stream (`.tar.gz`, `.tgz`). A plain tar, a zip
  or another compression raises and says what the file starts with. The members are named by a param, not by
  `<url>::<glob>`, because `io` reads `::` as a zip member.
- **Images** (`members`). 8 bit JPEGs with three components (colour), the regular members whose full names the
  glob matches. A JPEG with one component (grey) among them is given with the same value in R, G and B, and the
  statement of sizes says how many there are. A match that is not a JPEG, or has another bit depth or number of
  components (CMYK), raises at open and says what the file is.
- **AppleDouble sidecars are never images.** macOS tar writes beside every file `x.jpg` a member `._x.jpg` that
  holds its extended attributes; any glob over `*.jpg` matches it. A matched member whose file name starts with
  `._` and whose data starts with the AppleDouble magic number (`00 05 16 07`) is left out, whatever the glob.
- **Planes.** Plane k is the k-th image of `size`, sorted by full member name as strings, whatever order the
  archive stores them in (`..._t100_...` before `..._t52_...`). `z` is there for one image too; it is a stack of
  independent images, not depth. Axes `zcyx` (c is there for one channel too), dtype `uint8`, `access` `plane`.
  Voxel size `None`: a JPEG's JFIF density is a print size and is not read as a pixel size.
- **Values** are the decoder's (`imagecodecs.jpeg_decode`, libjpeg-turbo: YCbCr to RGB), unchanged. c is the
  file's R, G, B, or the samples `channels` names in the order it names them: `channels: [0, 1]` gives R as c 0
  and G as c 1 and leaves B out. No sample is combined, scaled or converted.

## Reaching the members

A tar.gz cannot be read by range. `open_array` opens the archive with `io.open` and inflates the gzip stream from
its first byte, once, reading each member's tar header and the first 2 kB of each matched member (the whole
member where the frame header lies later, behind an EXIF block): that costs every compressed byte up to the last
member wanted, and nothing behind it. The scan asks `io` for 1 MiB, then 2, 4, ... up to 32 MiB at a time. The
archive is never fetched whole, unless the server has no Range or Content-Length (`NeedsFetch`), where `io.fetch`
stages it. An archive that is in the raw cache is read in place, with no network.

The scan keeps no pixels. For each image it keeps the height and width its frame header states and a copy of the
inflater's state at the 1 MiB step of the archive the member starts in (about 40 kB per step, shared by the
members of one step). `read` re-enters the gzip stream there, so a plane costs its own member and at most 1 MiB
of compressed bytes before it, served from `io`'s block cache: no network after the scan. The last decoded member
is kept, so the channels and the patches of one image cost one decoding.

Arrays of one job that name the same url, `members` and `count` (the sizes of one glob) share one scan.

## Choosing params

Every choice can be made from this snippet's own errors (`harness smoke` shows them).

- `members`: a glob over the full member names (`fnmatch` syntax, case-sensitive: `*`, `?`, `[...]`; `*` also
  crosses `/`), e.g. `set/val/images/*.jpg` for one folder or `set/*/images/*.jpg` for the same folder of every
  split. A name without glob characters is one member, and the scan stops at it. Bind without it, or with a glob
  that matches no image, and the error lists the archive's folders in archive order with the files of each
  extension in each, e.g. `set/val/images/ (1109/1109 .jpg); set/val/labels/ (1109/1109 .tif);
  set/train/images/ (8850/9959 .jpg); ...`: the first number is the folder's files, the second the files of that
  extension in the archive up to the folder's end. Files whose names start with `.` (`._*`, `.DS_Store`) are not
  in these numbers; the error ends with how many there are. That error reads the archive to its end.
- `count`: how many images the glob is to match. The scan stops at the `count`-th match in archive order; fewer
  matches raise, with the folder list. Without it the archive is inflated to its end, which is all of its bytes.
  A match further into the archive than the `count`-th is not seen, so `count` is for the start of an archive:
  - the folders up to one's end: the second number of that folder's entry in the list, where the glob matches
    every file of the extension up to there and the archive stores a folder's files together (tar does, when it
    packs a directory tree);
  - or a part of the archive to try the params on (the errors then say that they describe the first `count`
    matches and the folders of the archive's start only).

  It counts images of every size, before `size` leaves any out, so the arrays of one glob all take the same
  `count`. Give it and the reason in the binding.
- `size`: `[height, width]`. Bind without it. Where all the matched images have one size the array opens, and
  `size` need not be given. Where they differ, the error states each size with the number of images that have it
  and the first of them by name, the most frequent first, e.g. `the 1109 images have 2 sizes as [height, width]:
  782 are [224, 224] (the first by name: .../p1_wA1_t100_m12_..._objID23.jpg); 327 are [299, 299] (the first by
  name: ...)`, and then the folders the scan saw, as for `members`. Bind one array per size that is wanted, each
  with its `size` and all with the same url, `members` and `count`; say in the binding which sizes no array
  holds. A `size` that no image has raises with the same statement.
- `channels`: which of the three samples the array holds, `0` R, `1` G, `2` B; without it all three. It is for
  files that carry fewer than three channels of data, e.g. two fluorescence channels written as an RGB composite
  whose B is empty: the harness draws crops from every channel alike, so an empty one gives crops of JPEG noise
  stretched to full range. A JPEG does not say that a sample is empty; it is seen in the values. Bind without
  `channels` and run `harness describe --binding`: it gives each channel's `min`, `p1`, `p50`, `p99` and `max` on
  the middle plane of each array (in the example B has `p99` 5 and `max` 19 beside 184 and 255 for R). One plane
  is a hint: before leaving a sample out, look at more images than one, and give the numbers in the binding. A
  value that is no list of different numbers from 0 to 2 raises and names the three samples.
- `planes`: the number of planes of the array: the number the statement of sizes gives for its `size` (smoke's
  `shapes` gives it too), so a changed archive fails at open instead of shifting z.

An array whose planes are no larger than the crop size (256) is cropped whole, one image per crop; on larger
planes a crop is a window at a random place of the plane. The sampler draws an array in proportion to its crop
positions, and a plane that is cropped whole has one where a larger plane has one per window offset (44 x 44 on
a 299x299 plane), so of two arrays of one glob the one with the larger planes gets nearly every crop. The snippet
cannot change that (it neither pads nor crops); say it in the binding.

## Known limits

- **Bytes and time.** The scan costs the archive's compressed bytes up to the last member wanted, on every job
  that reads it from the network (the block cache is per job), and the time to inflate them and to read a tar
  header per member. Members deep in a multi-GB archive can pass the job's byte cap (`BudgetExceeded`); `count`
  bounds the scan to the start of the archive, and nothing bounds it to a folder that lies late in it.
- **Memory.** The scan keeps a record per image and the inflater's state per MiB of archive that holds one; what
  is kept is held once for the arrays that share the scan.
- One step of 1 MiB of compressed bytes is inflated at once, whatever it inflates to: fine for JPEGs, which do
  not compress, large for an archive that also holds highly compressible members of many GB.
- A plane costs inflating up to 1 MiB of the archive (some milliseconds) besides decoding its image.
- Each member is read whole into memory and decoded whole, so this is for small images, not for whole slides.
- Only gzip-compressed tar; a plain `.tar`, `.tar.bz2` or `.tar.xz` is not read. One archive per array; a
  member name that occurs twice in the matched set raises.
- 8 bit JPEGs with three components or one; 12 bit, CMYK and a height given after the scan (DNL) raise at open.
- An archive whose images nearly all differ in size gives nearly as many arrays as images: that is
  `jpeg-targz-colour-canvas-glob-i1077`'s case, not this snippet's. The error lists the 40 most frequent sizes
  and says how many more there are.
- There is no label form: the snippet reads images, and paints nothing from a folder name, a table or a file of
  coordinates.
- Grey JPEGs, AppleDouble sidecars, pax headers (long names), a server without Range, a plain tar, a match that
  is not a JPEG and the other error paths were exercised on synthetic archives only; the example is baseline
  three-component JPEGs.

## Example

`examples/zenodo-14945967-hela-mitosis-regression-plane.yaml`: Zenodo 14945967, `RP-splitteddata.tar.gz`
(3,514,422,664 bytes, md5 as Zenodo states it): crops of HeLa cells in mitosis (H2B-mCherry in R, EGFP-alpha-tubulin
in G) from the training set of a regression-plane model, as
`RP-splitteddata/2022_v1_zeroPadded_split_with_test/<split>/images/<crop>.jpg`.

Measured on the whole archive, scanned once through the snippet's own pass (37 minutes: zenodo.org answers most
range requests with 429, and `io` waits) and, for the folders below marked *, extracted with system tar from the
same bytes:

| folder (in archive order) | files | 224x224 | 299x299 |
| --- | --- | --- | --- |
| `val/images/` * | 1,109 .jpg | 782 | 327 |
| `val/classification/<class>/` (41 folders) | 1,109 .jpg, the files of `val/images` again | 782 | 327 |
| `val/labels/`, `val/labels2/` | 1,109 .tif, 1,109 .json | | |
| `trainBalAug_v2_2/images/` | 197,320 .jpg: train's 10,007 and 187,313 named after them with a suffix | 102,980 | 94,340 |
| `trainBalAug_v2_2/classification/<class>/`, `labels/`, `labels2/` | 197,320 each | 102,980 | 94,340 |
| `test/images/` * | 681 .jpg | 394 | 287 |
| `test/classification/<class>/`, `labels/`, `labels2/` | 681 each | 394 | 287 |
| `train/images/` * | 10,007 .jpg | 5,692 | 4,315 |
| `train/labels/`, `train/labels2/` | 10,007 each | | |

- All 408,227 JPEGs are 8 bit with three components and one of the two sizes; no `._*` members. The record
  states 224x224 for all, from six sampled members.
- `val/images/` is the archive's first folder and ends 7 MiB into the gzip stream; `test/images/` starts
  3,433 MB into it and `train/images/` ends 2 MB before its end.
- B holds no data: over the 1,109 val images its 99th percentile is at most 13 in every image, while R and G
  reach 131 to 255 in every image; 0.0035% of the pixels have B above 30 (in the image with the most of them,
  153, R and G show cells and B is black but for a line along the black zero-padded band the crop has). Of 2,950
  images sampled across val, test and train, B's 99th percentile is at most 14 in every image.
- The labels are not on the image grid: `labels/<stem>.tif` is a 1x2 uint16 position on the regression plane
  (`[[7768, 1573]]` for the member named below), `labels2/<stem>.json` the same position as JSON
  (`{"x": 7768, "y": 1573}`), and `classification/` sorts the crops into 41 folders (`1` ... `40`,
  `interphase`).

Bound as two raws with `members: .../val/images/*.jpg`, `count: 1109` and `channels: [0, 1]`: `size: [224, 224]`
(782 planes) and `size: [299, 299]` (327 planes). A job reads 7,340,032 bytes. The binding's reasons say how
test and train are bound (one glob, no count, the whole archive per job) and why the augmented folder and the
classification copies are not; a human should decide. Nearly every crop comes from the 299x299 array (see
above).

Read through the snippet from `zenodo.org` and compared with the extracted files, the planes chosen there
independently (system tar's files, sorted by name, split by the decoded size):

- the bound arrays: all 782 and all 327 planes equal their file's R and G, and so do the same arrays with all
  three channels; z, c, y and x as integers, slices and negative indices give numpy's result. The test the issue
  asks for: plane 0 of the 299x299 array (`p1_wA1_t100_m10_c0_z0_l1_o0__2022_1_18_18_id25_objID26.jpg`, the
  first match by name), then plane 362 of the 224x224 array,
  `p1_wA1_t52_m18_c0_z1_l1_o0__2022_1_18_57_id1158_objID35.jpg`, the member `image-targz-glob` fails on;
- without `size`: the error states `782 are [224, 224]` and `327 are [299, 299]` with the first of each by name,
  and the folder `val/images/ (1109/1109 .jpg)`;
- the three unaugmented splits, `members: RP-splitteddata/2022_v1_zeroPadded_split_with_test/*[ltn]/images/*.jpg`
  with no count, from the job's block cache after the full scan: 6,868 planes of 224x224 and 4,929 of 299x299,
  the extracted files' numbers, in their name order; every seventh plane of each (983 and 706) equals its file;
  both arrays opened after one pass of 55 s over the cached archive with a peak of 733 MB of process memory, and
  the reads fetched no byte.

`harness smoke` passes with the shapes [782, 2, 224, 224] and [327, 2, 299, 299]; `harness describe --binding`
measures both; `harness crop --n 8` made 8 of 8 crops, all of the 299x299 array (none rejected for content, 21
for overlap). The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't
name the commit that adds it); a binding written by the worker names a commit that contains the snippet.
