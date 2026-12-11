# png-targz-canvas-glob-krokicki-200

Reads a set of grey PNG images that **differ in height and width**, members of a gzip-compressed tar archive, as
one array: the members a glob over their names matches, one image per z plane (`zyx`). It was written for object
images cut to the size of each object (2 to 2056 pixels high and 37 to 2335 wide in the example, 634,459 of them
in one archive), which the other tar.gz readers cannot stack: they need every member to have the first member's
shape.

**This snippet adds pixels the files do not hold.** An array has one shape, so every plane is a canvas of
`params.canvas` (height, width). A file's pixels sit unchanged in the centre of its plane; the rest of the plane
is `params.fill` (0 unless given). Nothing is cropped or resampled.

It is `png-zip-canvas-glob-krokicki-73` for a container that has no index: the archive is inflated once at open
(`image-targz-glob`'s way of reaching members), and that one pass also reads the PNG header of every image the
glob matches. The sizes are therefore known before any pixel is read: the array can be limited to the images of
a size class (`skip_larger`, `skip_fitting`), a file that does not fit is an error at open and not in the middle
of a job, and the errors state the archive's folders and the images' sizes, so no other tool is needed to choose
the params.

## What it reads

- **URL.** Exactly one per array: the archive's plain URL. The file is a gzip stream whatever its name says (the
  example's is called `.tar`); a plain tar, a zip or another compression raises and says what the file starts
  with. The members are named by a param, not by `<url>::<glob>`, because `io` reads `::` as a zip member.
- **Images** (`members`). 8 or 16 bit grey PNGs (colour type 0), the regular members whose full names the glob
  matches. All images of one array have the first one's bit depth. A match that is not a PNG, or is a palette,
  RGB or alpha PNG, raises at open and says what the file is.
- **Planes.** Plane k is the k-th chosen image, sorted by full member name as strings, whatever order the
  archive stores them in (for `imgs/<class>/<id>.png`: by class folder, then id as a string). `z` is there for
  one image too; it is a stack of independent images, not depth. Axes `zyx`, dtype `uint8` or `uint16` as
  stored, `access` `plane`. Voxel size `None`: nothing in a PNG is read as a pixel size.
- **Values** are the decoder's (`imagecodecs`), unchanged.

## Reaching the members

A tar.gz has no index and cannot be read by range. `open_array` opens the archive with `io.open` and inflates the
gzip stream from its first byte, once, reading each member's tar header and the first 29 bytes of each matched
member: that costs every compressed byte up to the last member wanted, and nothing behind it. The scan asks `io`
for 1 MiB, then 2, 4, ... up to 32 MiB at a time. The archive is never fetched whole, unless the server has no
Range or Content-Length (`NeedsFetch`), where `io.fetch` stages it.

The scan keeps no pixels. For each matched member it keeps the height and width its header states and a copy of
the inflater's state at the 1 MiB step of the archive the member starts in (about 40 kB per step, shared by the
members of one step). `read` re-enters the gzip stream there, so a plane costs its own member and at most 1 MiB
of compressed bytes before it, served from `io`'s block cache: no network after the scan. A region that lies on
the fill reads nothing. The last decoded member is kept, so the patches of one image cost one decoding.

Arrays of one job that name the same url, `members` and `count` (the size classes of one archive) share one
scan.

## Choosing params

Every choice can be made from this snippet's own errors (`harness smoke` shows them).

- `members`: a glob over the full member names (`fnmatch` syntax, case-sensitive: `*`, `?`, `[...]`; `*` also
  crosses `/`), e.g. `imgs/*/*.png` for the images of every folder or `imgs/Copepoda/*.png` for one. A name
  without glob characters is one member, and the scan stops at it. Bind without it, or with a glob that matches
  nothing, and the error lists the archive's folders in archive order with the number of files in each, e.g.
  `the archive has imgs/Ctenophora/ (204 files), imgs/other<Cnidaria/ (412 files), ...` (that error reads the
  archive to its end).
- `count`: how many members the glob is to match. The scan stops at the `count`-th match in archive order;
  fewer matches raise, with the folder list. Without it the archive is inflated to its end, which is all of its
  bytes. A match further into the archive than the `count`-th is not seen, so `count` is for the start of an
  archive: a folder whose full number of files the folder list gives (tar stores a folder's files together, and
  the list is in archive order), or a part of the archive to try the params on. It counts matches before the
  size params leave any out. Give it and the reason in the binding.
- `canvas`: bind without it and the error states the sizes, e.g. `the 634459 images are 2 to 2056 pixels high
  and 37 to 2335 wide (height x width; 577435 fit 64x64, 623681 fit 128x128, 632388 fit 256x256, 634088 fit
  512x512, ...)` (the example). A canvas smaller than the largest image gives the same statement and names one
  image that does not fit.
  - Where one canvas holds every image without most of every plane being fill, give that.
  - Where the sizes spread widely, a canvas that holds the largest makes every other plane almost entirely fill
    (crops drawn on it are then mostly empty and fail the harness's content filter). Bind size classes instead:
    one array with `canvas: [64, 64], skip_larger: true`, the next with `canvas: [128, 128], skip_larger: true,
    skip_fitting: [64, 64]`, and so on, all with the same url, `members` and `count`. An array whose canvas is no
    larger than the crop size (256) is cropped whole, one image per crop; on a larger canvas a crop is a window
    at a random place of the plane, and the sampler draws an array in proportion to its crop positions, so a few
    planes larger than the crop size take nearly every crop from the arrays that are cropped whole. Say in the
    binding how many images no array holds.
- `skip_larger`, `skip_fitting`: as above.
- `fill`: 0 unless the images have a uniform background of another value, which the plane then continues (254
  for the example's near-white background: bind without it and look at the raw's `max` and `p99` in `harness
  describe --binding`).
- `planes`: the number of planes, from a first open (smoke's `shapes`), so a changed archive fails at open
  instead of shifting z.

## What the fill means

- The fill is not data. An image may hold the fill value too, so it cannot be told from data by its value; an
  image's extent on its plane follows from its height and width only (rows `(H - h) // 2` to `+ h`, columns
  `(W - w) // 2` to `+ w`).
- With a fill equal to the images' background the plane looks like a larger image of the same object. A crop
  on which one value holds more than 95% of the pixels fails the harness's content filter, so a small object on
  a large canvas is dropped; that is why the canvas should be close to the images' size.
- The planes are independent images. z is the order of the member names, and position on the canvas says nothing
  about where an object lay in the frame it was cut from.

## Known limits

- **Bytes and time.** The scan costs the archive's compressed bytes up to the last member wanted, on every job
  (the block cache is per job), and the time to inflate them and to read a tar header per member (about 20 s of
  CPU for the example's 586 MB and 634,459 members, besides the download). Members deep in a multi-GB archive
  can pass the job's byte cap (`BudgetExceeded`).
- **Memory.** The scan keeps a record per matched member and the inflater's state per MiB of archive: about
  600 MB for the example's 634,459 members and 559 MiB, held once for the arrays that share the scan.
- A plane costs inflating up to 1 MiB of the archive (some milliseconds) besides decoding its image.
- Each member is read whole into memory, so this is for small images, not for whole slides.
- Only gzip-compressed tar; a plain `.tar`, `.tar.bz2` or `.tar.xz` is not read. One archive per array; a
  member name that occurs twice in the matched set raises.
- Grey PNGs of 8 or 16 bit only (1, 2 and 4 bit, palette, RGB and alpha raise at open); a grey PNG with a
  transparent colour (tRNS) decodes with an alpha sample and raises at read. There is no label form: the
  snippet reads images, and paints nothing from a folder name or a table.
- The size classes are rectangles given by the binding; images no class holds are not in any array.
- 16 bit files, a server without Range, `count` and the error paths were exercised on synthetic archives only;
  the example is 8-bit grey PNGs read to the archive's end.

## Example

`examples/seanoe-101948-uvp6net-plankton.yaml`: SEANOE 101948, UVP6Net, `119452.tar` (a gzip stream of 586 MB
under a `.tar` name; 1.05 GB of tar): 634,459 images of plankton and marine particles from the UVP6 in situ
camera, one per object, as `imgs/<taxon>/<objid>.png` in 54 taxon folders (`imgs/detritus/` holds 508,817).

Measured on the downloaded archive (the record describes one sampled image):

- **Images**: all 8-bit grey PNGs with no chunk but IHDR, IDAT and IEND; 2 to 2056 pixels high and 37 to 2335
  wide, median 26x37. 577,435 fit 64x64, 623,681 fit 128x128, 632,388 fit 256x256; 2,071 are larger. Dark
  objects on a near-white background: of 3,176 images decoded across the archive the most frequent border value
  is 254 in 69%, 253 in 17% and 252 in 13%, and the maximum is 254 in 88%; none holds 255.
- **Order**: the archive stores a folder's files together, the folders and the files in no name order; the
  planes are sorted by name.
- `119453.tar` (UVPEC_imgs) holds the same objects again in 20 class folders (595,595 of its 595,596 object ids
  are in `119452.tar`) with every pixel value inverted (255 - value in all 568 images compared), so it is not
  bound.

Bound as three raws with `members: imgs/*/*.png`, `skip_larger: true` and `fill: 254`, to the archive's end:
the images that fit 64x64 on a 64x64 canvas (577,435 planes), those that fit 128x128 but not 64x64 on a 128x128
canvas (46,246) and those that fit 256x256 but not 128x128 on a 256x256 canvas (8,707). Each plane is cropped
whole. The 2,071 images larger than 256x256 (0.33%) are in no array. On average 73%, 71% and 76% of a plane is
fill, and 94%, 96% and 93% of the planes pass the harness's content filter (the planes compared below); on one
256x256 canvas for the two upper classes it would be 90% fill and 51%. No label is bound: the only annotation is
a class per object (the folder name), not a mask.

Read through the snippet from `www.seanoe.org` (585,603,182 bytes, the whole archive, once per job) and compared
with a separate decoding of the downloaded archive, the planes chosen there independently from a listing of its
members: 8,711 planes of the 64x64 array, 8,709 of the 128x128 array and all 8,707 of the 256x256 array are
their image's pixels at the stated place and 254 elsewhere, and the three arrays have the listing's numbers of
planes in its name order. Plane 15889 of the 64x64 array is `imgs/Ctenophora/287270944.png` (32x49, the member
the same-shape tar.gz readers fail on), plane 15905 `imgs/Ctenophora/295099674.png` (44x45), and plane 1394 of
the 256x256 array `imgs/Ctenophora/294999740.png` (215x112, the archive's first member). `harness smoke` passes
with the shapes [577435, 64, 64], [46246, 128, 128] and [8707, 256, 256]; `harness crop --n 8` made 8 of 8 crops
(6 of 64x64, 2 of 128x128; 4 draws rejected for content and 21 for overlap: the sampler draws four positions on
a plane, and a plane that is cropped whole has one). The example binding's `snippets_commit` is the commit
before this snippet's own (a binding can't name the commit that adds it); a binding written by the worker names
a commit that contains the snippet.
