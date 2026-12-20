# png-rgb-targz-canvas-channels-glob-i1214

Reads a set of grey or colour PNG images that **differ in height and width**, members of a gzip-compressed tar
archive, as one array: the members a glob over their names matches, one image per z plane, **with a choice of
the stored samples**. It was written for single-cell crops kept as 8 bit RGB PNGs whose three samples are not a
colour but three images (a protein channel, a nucleus channel and the cell's segmentation mask), every crop cut
to its own size. The raw is the samples `channels: [0, 1]` (`zcyx`), and the label is the sample `channels: [2]`
read through `threshold` as a mask of 0 and 1 (`zyx`), on the same canvas and in the same plane order.

It is `png-targz-canvas-glob-krokicki-200` (grey PNGs only) for colour PNGs, with `channels` and `threshold`
added. `png-targz-size-pairs-glob-krokicki-266` holds one size per array and picks no sample, and
`image-targz-glob` needs every member to have the first member's shape.

**This snippet adds pixels the files do not hold.** An array has one shape, so every plane is a canvas of
`params.canvas` (height, width). A file's pixels sit unchanged in the centre of its plane; the rest of the plane
is `params.fill` (0 unless given), in every channel. Nothing is cropped or resampled, and no colour is converted.

## What it reads

- **URL.** Exactly one per array: the archive's plain URL. The file must be a gzip stream; a plain tar, a zip or
  another compression raises and says what the file starts with. The members are named by a param, not by
  `<url>::<glob>`, because `io` reads `::` as a zip member.
- **Images** (`members`). 8 or 16 bit PNGs that are grey, grey with alpha, RGB or RGB with alpha: the regular
  members whose full names the glob matches. All matched images must be of one kind (bit depth and colour
  type): images that differ raise at open with the number of each kind. A match that is not a PNG, a palette
  PNG (it stores indices into a colour table, not samples) or a PNG of 1, 2 or 4 bit raises at open and says
  what the file is.
- **Samples** (`channels`). A PNG stores its samples in a fixed order: grey `0`; grey with alpha `0, 1`; RGB
  `0, 1, 2`; RGB with alpha `0, 1, 2, 3`. `channels` lists the ones the array holds, in the order given.
  Several samples are `zcyx`; one sample is `zyx`. Without `channels` the array holds every stored sample.
- **Masks** (`threshold`). With `threshold: T` the array is `zyx`, `uint8`, 1 where the one chosen sample is T
  or more and 0 elsewhere. It needs exactly one sample (`channels: [k]`, or a grey PNG).
- **Planes.** Plane k is the k-th chosen image, sorted by full member name as strings, whatever order the
  archive stores them in. `z` is there for one image too; it is a stack of independent images, not depth. dtype
  `uint8` or `uint16` as stored (`uint8` with `threshold`), `access` `plane`. Voxel size `None`: nothing in a
  PNG is read as a pixel size.
- **Values** are the decoder's (`imagecodecs`), unchanged, except through `threshold`.

**Raw and label from the same files.** Which images an array holds, their order and their place on the canvas
depend only on `members`, `count`, `canvas`, `skip_larger` and `skip_fitting`. Two arrays that give the same
values for these (and the same url) hold the same file in plane k at the same rows and columns, whatever their
`channels`, `threshold` and `fill`. Give `planes` in both, so that either fails at open if that ever differs.

## Reaching the members

A tar.gz has no index and cannot be read by range. `open_array` opens the archive with `io.open` and inflates the
gzip stream from its first byte, once, reading each member's tar header and the first 29 bytes of each matched
member: that costs every compressed byte up to the last member wanted, and nothing behind it. The scan asks `io`
for 1 MiB, then 2, 4, ... up to 32 MiB at a time. The archive is never fetched whole, unless the server has no
Range or Content-Length (`NeedsFetch`), where `io.fetch` stages it.

The scan keeps no pixels. For each matched member it keeps the height, width and kind its header states and a
copy of the inflater's state at the 1 MiB step of the archive the member starts in (about 40 kB per step, shared
by the members of one step). `read` re-enters the gzip stream there, so a plane costs its own member and at most
1 MiB of compressed bytes before it, served from `io`'s block cache: no network after the scan. A region that
lies on the fill reads nothing. The last decoded member is kept, so the patches of one image cost one decoding.

Arrays of one job that name the same url, `members` and `count` (a raw and its label, or the size classes of one
archive) share one scan.

## Choosing params

Every choice can be made from this snippet's own errors (`harness smoke` shows them) and the record.

- `members`: a glob over the full member names (`fnmatch` syntax, case-sensitive: `*`, `?`, `[...]`; `*` also
  crosses `/`), e.g. `HPACustom/test/*/*.png` for every folder or `HPACustom/test/ENSG00000003249/*.png` for
  one. A name without glob characters is one member, and the scan stops at it. Bind without it, or with a glob
  that matches nothing, and the error lists the archive's folders in archive order with the number of files in
  each. That error reads the archive to its end, so on an archive larger than the job's byte cap it is
  `BudgetExceeded` instead: take the folder names from the record's layout there.
- `count`: how many members the glob is to match. The scan stops at the `count`-th match in archive order;
  fewer matches raise, with the folder list. Without it the archive is inflated to its end, which is all of its
  bytes: **an archive larger than the job's byte cap can only be bound with a `count`**, and only a part at its
  start. A match further into the archive than the `count`-th is not seen. It counts matches before the size
  params leave any out. Give it and the reason in the binding.
- `canvas`: bind without it and the error states the sizes, e.g. `the 21 images are 326 to 840 pixels high and
  326 to 1043 wide (height x width; 3 fit 512x512, 19 fit 1024x1024, 21 fit 2048x2048); they are 8 bit RGB PNGs,
  which store 3 samples per pixel: 0 (red), 1 (green), 2 (blue)` (the example). The smallest canvas that holds
  every image is the largest height and the largest width of that statement (`[840, 1043]`). A canvas smaller
  than the largest image gives the same statement and names one image that does not fit.
  - Where the sizes spread widely, a canvas that holds the largest makes the other planes mostly fill (crops
    drawn on fill fail the harness's content filter). Bind size classes instead: one raw with `canvas: [512,
    512], skip_larger: true`, the next with `canvas: [1024, 1024], skip_larger: true, skip_fitting: [512, 512]`,
    and so on, each with its own label of the same size params. Say in the binding how many images no array
    holds.
- `channels`: the error for a missing canvas, and for a sample the images do not store, says which samples
  they store (`0 (red), 1 (green), 2 (blue)`: the names are PNG's, for the position only). What each sample is,
  the files do not say: it comes from the record or the dataset's description (for the example, the record's
  `alignment_notes`: c0 protein, c1 nucleus, c2 cell mask). Leave a mask sample out of the raw and bind it as a
  label.
- `threshold`: for the label. The files do not state it; take it from the values the record gives for the mask
  (0 and 255 in the example, so `255`). Where the record does not say, bind the sample without `threshold` as a
  raw of one channel and look at its `min`, `p50` and `max` in `harness describe --binding`.
- `skip_larger`, `skip_fitting`: as above.
- `fill`: 0 unless the images have a uniform background of another value in every chosen sample. With
  `threshold` it is 0 or 1, and 0 (background) is what a label wants.
- `planes`: the number of planes, from a first open (smoke's `shapes`), so a changed archive fails at open
  instead of shifting z.

## What the fill means

- The fill is not data. An image may hold the fill value too, so it cannot be told from data by its value; an
  image's extent on its plane follows from its height and width only (rows `(H - h) // 2` to `+ h`, columns
  `(W - w) // 2` to `+ w`).
- A label read with `threshold` is 0 on the fill: the fill is background, not "unlabelled".
- A crop on which one value holds more than 95% of the pixels fails the harness's content filter, so windows
  that fall on the fill are drawn again; that is why the canvas should be close to the images' size.
- The planes are independent images. z is the order of the member names, and position on the canvas says nothing
  about where a cell lay in the field it was cut from.

## Known limits

- **Bytes and time.** The scan costs the archive's compressed bytes up to the last member wanted, on every job
  (the block cache is per job). An archive larger than the job's byte cap is never read to its end
  (`BudgetExceeded`); `count` binds its start only, and members deep in it cannot be reached by this snippet.
- **Memory.** The scan keeps a record per matched member and the inflater's state per MiB of archive that holds
  a matched member (about 40 kB each).
- A plane costs inflating up to 1 MiB of the archive (some milliseconds) besides decoding its image. Each member
  is read and decoded whole, so this is for small images, not for whole slides.
- Only gzip-compressed tar; a plain `.tar`, `.tar.bz2` or `.tar.xz` is not read. One archive per array; a
  member name that occurs twice in the matched set raises.
- One kind per array: 8 or 16 bit, grey, grey with alpha, RGB or RGB with alpha. Palette PNGs and PNGs of 1, 2
  or 4 bit raise at open; a PNG with a transparent colour (a tRNS chunk) decodes with an alpha sample its header
  does not count and raises at read.
- `threshold` makes one mask of one sample: 1 at T or more. It does not check that the sample holds two values
  only, reads no instance ids and joins no samples; a mask stored as 0 and 1 is read with `threshold: 1`.
- The fill is one value for every channel.
- No time axis and no pixel size: the snippet reads independent 2D images.
- 16 bit files, grey and alpha PNGs, `skip_larger`, `skip_fitting`, `fill`, a server without Range and the error
  paths were exercised on synthetic archives only; the example is 8 bit RGB PNGs at the start of one archive.

## Example

`examples/zenodo-20352173-protlocnet-hpa-opencell-single-cell.yaml`: Zenodo 20352173, ProtLocNet,
`ProtLocNetData.tar.gz` (21.0 GB of gzip tar): single-cell crops from the HPA and OpenCell collections as
`HPACustom/test/<Ensembl gene id>/<uuid>.png`, with a train split and an OpenCell part further in that neither
the record nor this test reached.

Measured through the snippet and on a separate decoding of the archive's first 8 MiB (zlib, tarfile and pypng,
not this snippet's code):

- **Images**: the 21 PNGs of the first gene folder, `HPACustom/test/ENSG00000003249/`, are 8 bit RGB with 21
  different sizes, 326 to 840 pixels high and 326 to 1043 wide. The first 400 PNGs of `HPACustom/test/*/*.png`
  (99.6 MB of the archive, headers only) are all 8 bit RGB, 154 to 1248 pixels high and 103 to 2040 wide (65 fit
  512x512, 366 fit 1024x1024).
- **Samples** (the 21): sample 2 holds the values 0 and 255 only, and covers 36% to 73% of a crop. Samples 0
  and 1 are grey images of 90 to 256 levels and are 0 in every pixel outside the mask: each crop is already
  cut out along its cell.
- **Order**: the archive does not store the folder's files in name order; the planes are sorted by name.

Bound as one raw, `channels: [0, 1]` (protein, nucleus; `zcyx`, shape [21, 2, 840, 1043], uint8), and one label,
`channels: [2], threshold: 255` (the cell mask as 0 and 1; `zyx`, shape [21, 840, 1043]), both with `members:
HPACustom/test/ENSG00000003249/*.png`, `count: 21`, `canvas: [840, 1043]` and `planes: 21`. The scan stops
7,340,032 bytes into the archive. On average 51% of a plane is fill (11% to 83%).

All 21 planes of the raw and of the label equal the separate decoding: the file's samples 0 and 1 (the label:
sample 2 equal to 255) at rows `(840 - h) // 2` and columns `(1043 - w) // 2` on, and 0 elsewhere, in the name
order of the separate listing; so do boxes across an image's edge and single channels. `harness smoke` passes
with those shapes and no warnings; `harness crop --n 8` made 8 of 8 crops (5 draws rejected for content, 2 for
overlap), and the previews show the mask's outline on the cell's edge. The binding covers one gene folder at the
archive's start, as the issue's draft does; a wider glob (`HPACustom/test/*/*.png` with a larger `count`) opens
the same way and wants size classes. The example binding's `snippets_commit` is the commit before this snippet's
own (a binding can't name the commit that adds it); a binding written by the worker names a commit that contains
the snippet.
