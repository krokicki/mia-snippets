# jpeg-targz-grey-canvas-folder-class-glob-i1647

Reads a set of grey (one-component) JPEG images that **differ in height and width**, members of a
gzip-compressed tar archive, as one array: the members a glob over their names matches, one image per z plane
(`zyx`, uint8). With `classes` it reads, from the same archive and the same params, the **class of each image as
a label**: the id of the folder the image lies in, over the image's own height x width on the same plane.

It was written for a deposit whose only annotation is the folder each image lies in
(`library/<class>/<class>_NNNN.jpg`, 42,564 object crops of 21 to 428 pixels a side in 108 class folders of one
tar.gz). The catalog had the two halves apart: `jpeg-targz-colour-canvas-glob-i1077`, which this snippet
follows, reads such images (as R = G = B) and gives no label, and `jpeg-tar-size-folder-class-glob-i1196` gives
the folder class of images in a plain tar, one array per exact size, and refuses a gzip stream.

**This snippet adds pixels the files do not hold.** An array has one shape, so every plane is a canvas of
`params.canvas` (height, width). A file's pixels sit unchanged in the centre of its plane; the rest of the plane
is `params.fill` (0 unless given). Nothing is cropped or resampled. **The label is not a mask of an object**: it
is an image-level class painted over the rectangle the image holds on its plane, the image's background
included, and 0 on the fill.

## What it reads

- **URL.** Exactly one per array: the archive's plain URL. The file is a gzip stream whatever its name says; a
  plain tar, a zip or another compression raises and says what the file starts with. The members are named by
  a param, not by `<url>::<glob>`, because `io` reads `::` as a zip member.
- **Images** (`members`, no `classes`). 8 bit JPEGs with one component, the regular members whose full names
  the glob matches, as one grey channel: axes `zyx`, dtype `uint8`, `access` `plane`. The values are the
  decoder's (`imagecodecs.jpeg_decode`), unchanged. A chosen JPEG with three components (colour) raises at open
  and says how many there are: nothing is converted to grey, and `jpeg-targz-colour-canvas-glob-i1077` reads
  those with the same choice, order and placement. A match that is not a JPEG, or one of another bit depth or
  number of components (CMYK), raises at open and says what the file is.
- **Label** (`classes`). The same members in the same order on the same canvas: plane k holds the id that
  `classes` gives the folder that holds image k directly (the last folder of its path: `copepod` for
  `library/copepod/a.jpg` and for `set1/copepod/a.jpg`) on rows `(H - h) // 2` to `+ h` and columns
  `(W - w) // 2` to `+ w`, where the image lies on the images' plane k, and 0 elsewhere. Axes `zyx`, dtype
  `uint8`, `access` `plane`. It is opened with the images' url, `members`, `count`, `canvas`, `skip_larger`,
  `skip_fitting` and `planes` (and no `fill`): both forms choose, order and place the images in the same code.
  The label needs only the sizes, so it also takes three-component JPEGs and pairs with an array of
  `jpeg-targz-colour-canvas-glob-i1077` bound with the same params.
- **AppleDouble sidecars are never images.** A matched member whose file name starts with `._` and whose data
  starts with the AppleDouble magic number (`00 05 16 07`) is left out, whatever the glob, and the errors say
  how many were.
- **Planes.** Plane k is the k-th chosen image, sorted by full member name as strings, whatever order the
  archive stores them in (for `library/<class>/<name>.jpg`: by class folder, then name as a string). `z` is
  there for one image too; it is a stack of independent images, not depth. Voxel size `None`: a JPEG's JFIF
  density is a print size and is not read as a pixel size.

## Reaching the members

A tar.gz has no index and cannot be read by range. `open_array` opens the archive with `io.open` and inflates
the gzip stream from its first byte, once, reading each member's tar header and the first 2 kB of each matched
member (the whole member where the frame header lies later): that costs every compressed byte up to the last
member wanted, and nothing behind it. The scan asks `io` for 1 MiB, then 2, 4, ... up to 32 MiB at a time. The
archive is never fetched whole, unless the server has no Range or Content-Length (`NeedsFetch`), where
`io.fetch` stages it.

The scan keeps no pixels. For each image it keeps the height, width and number of components its frame header
states and a copy of the inflater's state at the 1 MiB step of the archive the member starts in. `read`
re-enters the gzip stream there, so a plane of the images costs its own member and at most 1 MiB of compressed
bytes before it, served from `io`'s block cache: no network after the scan. A region that lies on the fill
reads nothing, and the last decoded member is kept. **A read of the label reads no byte.**

Arrays of one job that name the same url, `members` and `count` share one scan: the size classes of one
archive, and each label with its images.

## Choosing params

Every choice can be made from this snippet's own errors (`harness smoke` shows them).

- `members`: a glob over the full member names (`fnmatch` syntax, case-sensitive: `*`, `?`, `[...]`; `*` also
  crosses `/`), e.g. `library/*/*.jpg` for the images of every folder or `library/copepod/*.jpg` for one. A
  name without glob characters is one member, and the scan stops at it. Bind without it, or with a glob that
  matches no image, and the error lists the archive's folders in archive order with the files of each
  extension in each, e.g. `lib/b/ (2/2 .jpg); lib/a/ (3/5 .jpg)`: the first number is the folder's files, the
  second the files of that extension in the archive up to the folder's end. Files whose names start with `.`
  are not in these numbers; the error ends with how many there are. That error reads the archive to its end.
- `count`: how many images the glob is to match. The scan stops at the `count`-th match in archive order;
  fewer matches raise, with the folder list. Without it the archive is inflated to its end, which is all of
  its bytes. A match further into the archive than the `count`-th is not seen, so `count` is for the start of
  an archive too large for a job, or a part to try the params on. It counts images, before the size params
  leave any out.
- `canvas`: bind without it and the error states the sizes, e.g. `the 42564 images are 21 to 428 pixels high
  and 21 to 428 wide (height x width; 14367 fit 64x64, 30271 fit 128x128, 40344 fit 256x256, 42564 fit
  512x512); the tallest is ... Counted by the smallest [height, width] of 64, 128, 256, ... that holds each,
  the size classes are: [64, 64] 14367, [64, 128] ... The smallest canvas that holds them all is canvas:
  [428, 428], of which 94% would be fill`. A canvas smaller than the largest image gives the same statement
  and names one image that does not fit.
  - Where one canvas holds every image without most of every plane being fill, give that.
  - Where the sizes spread widely, bind size classes instead, all with the same url, `members` and `count`:
    e.g. `canvas: [64, 64], skip_larger: true`, then `canvas: [128, 128], skip_larger: true, skip_fitting:
    [64, 64]`, then `canvas: [256, 256], skip_larger: true, skip_fitting: [128, 128]`. Each image is then in
    exactly one array; say in the binding how many images no array holds.
  - An array whose canvas is no larger than the crop size (256) is cropped whole, one image per crop; on a
    larger canvas a crop is a window at a random place of the plane.
- `skip_larger`, `skip_fitting`: as above. `skip_fitting` is one size `[height, width]` or a list of sizes; an
  image that fits any of them is left out.
- `fill` (images only): 0 unless the images have a uniform background of another value, which the plane then
  continues, e.g. 255 for objects on white. Bind without it and look at the raw's `p99` and `max` in
  `harness describe --binding`, or at the border of a few images. A label given `fill` raises: it is 0 outside
  its image.
- `classes` (label only): folder name -> id from 1 to 255. Bind the label with a placeholder, `classes: {x: 1}`,
  and the error lists every folder that the glob's images lie in, in name order, each with the number of its
  images in this array and among all the glob matches, e.g. `'acantharia_protist_type1' (76/76),
  'acantharia_protist_type2' (0/504), ...`. Number the names and give the same mapping on every label of the
  archive (names no chosen image lies in are ignored, so one mapping serves all size classes). Two names may
  share an id, which joins classes into a group. 0 is "no class" to the harness and the value outside the
  image, so no folder gets it. A folder named by a number may be written as a number; the top level of the
  archive is the name `''`.
- `planes`: the number of planes, from a first open (smoke's `shapes`), so a changed archive fails at open
  instead of shifting z. The same number on the images and their label.

## What the fill and the label mean

- The fill is not data. An image may hold the fill value too, so the fill cannot be told from data by its
  value in the images; the label tells it: it is nonzero exactly on the image's rectangle.
- The label says which class the object of a plane is, not where the object is. Every pixel of the image's
  rectangle has the id, the background around the object too.
- A crop on which one value holds more than 95% of the pixels fails the harness's content filter, so a small
  object on a large canvas is dropped; that is why the canvas should be close to the images' size.
- The planes are independent images. z is the order of the member names, and position on the canvas says
  nothing about where an object lay in the frame it was cut from.

## Known limits

- **Bytes and time.** The scan costs the archive's compressed bytes up to the last member wanted, on every
  job that reads it from the network (the block cache is per job), and the time to inflate them and to read a
  tar header per member. Members deep in a multi-GB archive can pass the job's byte cap (`BudgetExceeded`);
  `count` bounds the scan to the start of the archive, and nothing bounds it to a folder that lies late in it.
- **Memory.** The scan keeps a record per image and the inflater's state (about 40 kB) per MiB of archive that
  holds one.
- One step of 1 MiB of compressed bytes is inflated at once, whatever it inflates to: fine for JPEGs, which do
  not compress, large for an archive that also holds highly compressible members of many GB.
- Each member is read whole into memory and decoded whole, so this is for small images, not for whole slides.
- Only gzip-compressed tar; a plain `.tar`, `.tar.bz2` or `.tar.xz` is not read. One archive per array; a
  member name that occurs twice in the matched set raises.
- Images: 8 bit JPEGs with one component only. 12 bit, CMYK and a height given after the scan (DNL) raise at
  open in both forms.
- The class is the last folder of a member's path and nothing else: no table is read, and a class that is
  part of the file name, or a folder higher up, is not a class to this snippet. At most 255 ids.
- The size classes are rectangles given by the binding; images no class holds are not in any array.
- Colour JPEGs (the raise in the image form, the label beside `jpeg-targz-colour-canvas-glob-i1077`'s planes),
  `count`, a member at the archive's top level, folders named by numbers, AppleDouble sidecars, a server
  without Range and the error paths were exercised on synthetic archives only; the example is one-component
  baseline JPEGs.

## Example

`examples/zenodo-836492-isiis-plankton-cnn-training-library.yaml`: Zenodo 836492, the training library of Luo
et al.'s plankton classifier (In Situ Ichthyoplankton Imaging System), `Luo_etal_training_library.tar.gz`
(122,942,819 bytes): crops of single objects, dark on a white background, as
`Luo_etal_training_library/<class>/<class>_NNNN.jpg`.

Measured on the downloaded archive with Python's `tarfile` and `imagecodecs`, apart from the snippet:

- **Members**: 42,666 regular files in 108 class folders: 42,564 JPEGs (the record's number), all 8 bit with
  one component, 96 `.DS_Store` and 6 `Thumbs.db`. The folders lie in the archive one after another, in reverse name order (`zoea` first).
- **Sizes**: 21 to 428 pixels high and 21 to 428 wide, median 65x79. 14,367 fit 64x64, 30,271 fit 128x128,
  40,344 fit 256x256, all fit 512x512. The snippet's statement of sizes gives the same numbers.
- **Background**: the most frequent value on an image's border is 255 in 42,559 of the 42,564 images.
- **Classes**: 73 of the 108 folders have images that fit 64x64, 106 have images in the 128x128 class and 96
  in the 256x256 class; every folder has images in at least one of the three.

Bound as three raws and three labels with `members: Luo_etal_training_library/*/*.jpg` and `skip_larger:
true`, to the archive's end: the images that fit 64x64 (14,367 planes), those that fit 128x128 but not 64x64
(15,904) and those that fit 256x256 but not 128x128 (10,073), with `fill: 255` on the raws and the 108 folders
as ids 1 to 108 in name order on the labels. Each plane is cropped whole, one object per crop. 50%, 60% and
71% of the arrays is fill. **The 2,220 images larger than 256 pixels on a side (5.2%) are in no array** (the
binding's reasons say why and how to bind them; a human should decide).

Read through the snippet from a local copy of the archive behind the harness's range server and compared with
the separate listing: the three arrays have the listing's numbers of planes in its name order, and every one
of the 40,344 image planes is its file's pixels at the stated place and 255 elsewhere, every one of the 40,344
label planes its folder's id on that rectangle and 0 elsewhere. The six arrays cost one pass over the archive
(122,942,819 bytes, 18 requests) and no byte after it. From `zenodo.org`, `harness smoke` passes with the
shapes [14367, 64, 64], [15904, 128, 128] and [10073, 256, 256] for raws and labels (122,942,819 bytes, about
75 s), and `harness crop --n 8` made 8 of 8 crops, each with its label (4 draws rejected for content, 21 for
overlap: the sampler draws four positions on a plane, and a plane that is cropped whole has one, so the
overlap rejections are draws of a plane already taken).

The record's other two archives have the same layout and open with the same params; they are not bound in the
example, because their folders are the 38 groups, another vocabulary than the library's 108 classes. Opened
through `harness smoke` with `members: "*.jpg"` and `classes: {x: 1}`, the error lists 38 folders for each:
`Luo_etal_FT_images.tar.gz` (70,217,912 bytes) holds 43,241 JPEGs (the record says 42,548) and
`Luo_etal_confusionmatrix_validated.tar.gz` (82,811,529 bytes) 75,000, in `set1..set5/<group>/`, where the
class is the group folder and the set is not part of it. Their planes were not compared with the files.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
