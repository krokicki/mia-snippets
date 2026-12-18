# jpeg-targz-colour-canvas-glob-i1077

Reads a set of colour JPEG images that **differ in height and width**, members of a gzip-compressed tar archive,
as one array: the members a glob over their names matches, one image per z plane with red, green and blue as the
c axis (`zcyx`, uint8). It was written for object images cut to the size of each object (19 to 3040 pixels high
and 17 to 4056 wide in the example, 186,374 of them in one archive of 1.8 GB), which the other tar.gz readers
cannot stack: `image-targz-glob` needs every member to have the first member's shape, and
`png-targz-canvas-glob-krokicki-200`, which this snippet follows, reads grey PNGs only.

**This snippet adds pixels the files do not hold.** An array has one shape, so every plane is a canvas of
`params.canvas` (height, width). A file's pixels sit unchanged in the centre of its plane; the rest of the plane
is `params.fill` (0 unless given) in all three channels. Nothing is cropped or resampled.

A tar.gz has no index, so the archive is inflated once at open, and that one pass also reads the JPEG frame header
of every image the glob matches. The sizes are therefore known before any pixel is decoded: the array can be
limited to the images of a size class (`skip_larger`, `skip_fitting`), a file that does not fit is an error at
open and not in the middle of a job, and the errors state the archive's folders and the images' sizes, so no
other tool is needed to choose the params.

## What it reads

- **URL.** Exactly one per array: the archive's plain URL. The file is a gzip stream whatever its name says (the
  example's is called `.tar`); a plain tar, a zip or another compression raises and says what the file starts
  with. The members are named by a param, not by `<url>::<glob>`, because `io` reads `::` as a zip member.
- **Images** (`members`). 8 bit JPEGs with three components (colour), the regular members whose full names the
  glob matches. A JPEG with one component (grey) among them is given with the same value in R, G and B. A match
  that is not a JPEG, or has another bit depth or number of components (CMYK), raises at open and says what the
  file is.
- **AppleDouble sidecars are never images.** macOS tar writes beside every file `x.jpg` a member `._x.jpg` that
  holds its extended attributes; it has the image's extension and any glob over `*.jpg` matches it. A matched
  member whose file name starts with `._` and whose data starts with the AppleDouble magic number
  (`00 05 16 07`) is left out, whatever the glob, and the errors say how many were. A `._*` member that holds
  anything else is treated as any other match.
- **Planes.** Plane k is the k-th chosen image, sorted by full member name as strings, whatever order the
  archive stores them in (for `imgs/<class>/<id>.jpg`: by class folder, then id as a string). `z` is there for
  one image too; it is a stack of independent images, not depth. Axes `zcyx`, dtype `uint8`, `access` `plane`.
  Voxel size `None`: a JPEG's JFIF density is a print size and is not read as a pixel size.
- **Values** are the decoder's (`imagecodecs.jpeg_decode`, libjpeg-turbo: YCbCr to RGB), unchanged.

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
of compressed bytes before it, served from `io`'s block cache: no network after the scan. A region that lies on
the fill reads nothing. The last decoded member is kept, so the channels and the patches of one image cost one
decoding.

Arrays of one job that name the same url, `members` and `count` (the size classes of one archive) share one
scan.

## Choosing params

Every choice can be made from this snippet's own errors (`harness smoke` shows them).

- `members`: a glob over the full member names (`fnmatch` syntax, case-sensitive: `*`, `?`, `[...]`; `*` also
  crosses `/`), e.g. `set/imgs/*/*.jpg` for the images of every folder or `set/imgs/Copepoda/*.jpg` for one. A
  name without glob characters is one member, and the scan stops at it. Bind without it, or with a glob that
  matches no image, and the error lists the archive's folders in archive order with the files of each
  extension in each, e.g. `Planktoscope_reference/ (2/2 .gz, 1/1 .tsv, 1/1 .png);
  Planktoscope_reference/imgs/Salpingella_Tintinnidiidae/ (698/698 .jpg); ...`: the first number is the
  folder's files, the second the files of that extension in the archive up to the folder's end. Files whose
  names start with `.` (`._*`, `.DS_Store`) are not in these numbers; the error ends with how many there are.
  That error reads the archive to its end.
- `count`: how many images the glob is to match. The scan stops at the `count`-th match in archive order; fewer
  matches raise, with the folder list. Without it the archive is inflated to its end, which is all of its bytes.
  A match further into the archive than the `count`-th is not seen, so `count` is for the start of an archive:
  - the folders up to one's end: the second number of that folder's entry in the list, where the glob matches
    every file of the extension and the archive stores a folder's files together (tar does, when it packs a
    directory tree);
  - or a part of the archive to try the params on (the errors about sizes then say that they describe the first
    `count` matches only).

  It counts images, before the size params leave any out. Give it and the reason in the binding.
- `canvas`: bind without it and the error states the sizes, e.g. `the 20 images are 60 to 434 pixels high and 99
  to 574 wide (height x width; 5 fit 256x256, 19 fit 512x512, 20 fit 1024x1024); the tallest is ... (434x126),
  the widest ... (144x574). Counted by the smallest [height, width] of 64, 128, 256, ... that holds each, the
  size classes are: [64, 256] 1, [64, 512] 2, ... The smallest canvas that holds them all is canvas: [434, 574],
  of which 81% would be fill`. A canvas smaller than the largest image gives the same statement and names one
  image that does not fit.
  - Where one canvas holds every image without most of every plane being fill, give that.
  - Where the sizes spread widely, a canvas that holds the largest makes every other plane almost entirely fill.
    Bind size classes instead, all with the same url, `members` and `count`: one array per `[H, W]` the error
    counts, with `canvas: [H, W], skip_larger: true, skip_fitting: [[H/2, W], [H, W/2]]` (one size where the
    class has no smaller one on that side, none for `[64, 64]`). Each image is then in exactly one array, higher
    than H/2 and wider than W/2 of its plane, so it fills more than a quarter of it. A class of a few images can
    be left out, or joined to a neighbour by giving that one a larger canvas; say in the binding how many images
    no array holds.
  - An array whose canvas is no larger than the crop size (256) on a side is cropped at that extent (a 128x512
    canvas gives 128x128 crops at places along x); on a canvas larger than the crop size a crop is a window at
    a random place of the plane, and the sampler draws an array in proportion to its crop positions.
- `skip_larger`, `skip_fitting`: as above. `skip_fitting` is one size `[height, width]` or a list of sizes;
  an image that fits any of them is left out.
- `fill`: 0 unless the images have a uniform background of another value, which the plane then continues: bind
  without it and look at the raw's `p99` and `max` in `harness describe --binding`.
- `planes`: the number of planes, from a first open (smoke's `shapes`), so a changed archive fails at open
  instead of shifting z.

## What the fill means

- The fill is not data. An image may hold the fill value too, so it cannot be told from data by its value; an
  image's extent on its plane follows from its height and width only (rows `(H - h) // 2` to `+ h`, columns
  `(W - w) // 2` to `+ w`).
- The fill is one value in all three channels (a grey). A background that is tinted, or that varies from image
  to image, is not continued exactly: the image's edge shows on the plane.
- A crop on which one value holds more than 95% of the pixels fails the harness's content filter, so a small
  object on a large canvas is dropped where the crop lies on the fill; that is why the canvas should be close
  to the images' size.
- The planes are independent images. z is the order of the member names, and position on the canvas says nothing
  about where an object lay in the frame it was cut from.

## Known limits

- **Bytes and time.** The scan costs the archive's compressed bytes up to the last member wanted, on every job
  that reads it from the network (the block cache is per job), and the time to inflate them and to read a tar
  header per member (about 34 s of CPU for the example's 1.8 GB and 373,086 members, besides the download: 7
  minutes in all from the example's host). Members deep in a multi-GB archive can pass the job's byte cap
  (`BudgetExceeded`); `count` bounds the scan to the start of the archive, and nothing bounds it to a folder
  that lies late in it.
- **Memory.** The scan keeps a record per image and the inflater's state per MiB of archive that holds one
  (a peak of about 700 MB of process memory during the scan of the example's 373,086 members and 1,712 MiB;
  what is kept is held once for the arrays that share the scan).
- One step of 1 MiB of compressed bytes is inflated at once, whatever it inflates to: fine for JPEGs, which do
  not compress, large for an archive that also holds highly compressible members of many GB.
- A plane costs inflating up to 1 MiB of the archive (some milliseconds) besides decoding its image.
- Each member is read whole into memory and decoded whole, so this is for small images, not for whole slides.
- Only gzip-compressed tar; a plain `.tar`, `.tar.bz2` or `.tar.xz` is not read. One archive per array; a
  member name that occurs twice in the matched set raises.
- 8 bit JPEGs with three components or one; 12 bit, CMYK and a height given after the scan (DNL) raise at open.
  There is no label form: the snippet reads images, and paints nothing from a folder name or a table.
- The size classes are rectangles given by the binding; images no class holds are not in any array.
- Grey JPEGs, a frame header behind a long EXIF block, a `._*` member that is an image, pax headers, several
  gzip streams in one file, padding behind the stream, a server without Range and the error paths were
  exercised on synthetic archives only; the example is baseline three-component JPEGs.

## Example

`examples/seanoe-110078-planktoscope-reference-plankton.yaml`: SEANOE 110078, PlanktoScope_reference,
`124113.tar` (a gzip stream of 1,795,033,007 bytes under a `.tar` name): 186,374 images of plankton and other
objects from the PlanktoScope flow-through microscope, one per segmented object, as
`Planktoscope_reference/imgs/<taxon>/<object>.jpg` in 266 taxon folders.

Measured on the downloaded archive, extracted with system tar (the record describes one sampled image):

- **Members**: 373,086 regular files. 186,374 are JPEGs under `imgs/`, all 8 bit with three components:
  179,720 directly in a taxon folder and 6,654 one folder deeper (`imgs/<taxon>/export_16266_20250314_1756/`
  in 56 taxa, and four numbered subfolders), which `imgs/*/*.jpg` matches as well. They are the 186,374 rows of
  `taxa.csv.gz` (`img_file_name`), no more and no fewer; the record's `n_items` (169,149) is lower. 186,706
  members are `._*` AppleDouble sidecars, one beside every file and folder, and two are `.DS_Store`.
- **Sizes**: 19 to 3040 pixels high and 17 to 4056 wide, median 171x227. 697 fit 64x64, 20,878 fit 128x128,
  92,942 fit 256x256, 159,348 fit 512x512, 181,927 fit 1024x1024. The snippet's statement of sizes gives the
  same numbers for every square and every `[height, width]` class.
- **Background**: objects on light grey. Of 4,660 images decoded across the archive the most frequent border
  colour is (245, 245, 245) in 69%, (244, 244, 244) in 11% and (255, 255, 255) in 1%; 255 is the maximum of
  nearly every image.
- **Order**: the archive stores the four tables first (45 MB), then each of the 323 image folders as one run of
  files, the folders and the files in no name order; the planes are sorted by name. The first image is
  `imgs/Salpingella_Tintinnidiidae/10_58_16_846417_0.jpg` (117x476), the record's sample.

Bound as three raws with `members: Planktoscope_reference/imgs/*/*.jpg`, `skip_larger: true` and `fill: 245`,
to the archive's end: the images that fit 64x64 on a 64x64 canvas (697 planes), those that fit 128x128 but not
64x64 on a 128x128 canvas (20,181) and those that fit 256x256 but not 128x128 on a 256x256 canvas (72,064). Each
plane is cropped whole, one object per crop. 36%, 45% and 58% of the arrays is fill, and of 697, 3,364 and 3,003
planes tested all but one pass the harness's content filter. **The 93,432 images larger than 256 pixels on a
side (50.1%) are in no array**: on a larger canvas a crop is a window of an object, and the sampler would draw
nearly every crop from those arrays (the binding's reasons say how to bind them; a human should decide). No
label is bound: the only annotation is a class per object (the folder name, `taxa.csv.gz`), not a mask.

Read through the snippet from `www.seanoe.org` (1,795,033,007 bytes, the whole archive, once per job; 7 minutes)
and compared with the extracted files, the planes chosen there independently from system tar's listing: the
three arrays have the listing's numbers of planes in its name order, and all 697 planes of the 64x64 array,
2,524 of the 128x128 array and 2,575 of the 256x256 array are their image's pixels at the stated place and 245
elsewhere; the reads after the scan fetched no further byte. With `count: 20` and `canvas: [512, 1024]` the 20
planes are the archive's first 20 images in name order, each equal to its file: plane 6 is
`10_58_16_846417_0.jpg` (117x476), the first match, and plane 10 `11_15_54_292993_64.jpg` (186x415), the member
the same-shape reader fails on. `harness smoke` passes with the shapes [697, 3, 64, 64], [20181, 3, 128, 128]
and [72064, 3, 256, 256]; `harness crop --n 8` made 8 of 8 crops (all of the 256x256 array; no draw rejected for
content, 21 for overlap: the sampler draws four positions on a plane, and a plane that is cropped whole has
one). The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
