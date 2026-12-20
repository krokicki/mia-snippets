# jpeg-tar-size-glob-folder-class-i1195

Reads colour JPEG images, members of a **plain, uncompressed tar**, as one array per image size: the members a
glob over their names matches **that have one height and width** (`size`), one image per z plane with red, green
and blue as the c axis (`zcyx`, uint8). With `classes` the same members are read as a **label** instead: each
plane filled with the class id of the folder its member lies in (`zyx`, uint8).

It was written for a deposit of one tar per class, each holding `<Class>/L<n>_<hash>.jpg`, where a tar holds
images of more than one size (956 of 768x1024 and 6 of 1536x2048 in one, 308 of 768x1024 and 1 of 767x1023 in
another) under names that no glob can tell apart, and where the folder is the only annotation.
`png-jpeg-tar-glob-krokicki-171`, whose walk over a tar's headers this snippet follows, refuses such a tar: it
holds files of one size. `jpeg-targz-size-glob-i1168` reads images by size, and
`jpeg-zip-glob-folder-class-i972` paints a folder's class, but from a tar.gz and from a zip.

**Nothing is padded, cropped or resampled.** A glob whose images have several sizes is bound as several arrays,
one per size, all with the same url, `members`, `start` and `count`; each plane is one file's pixels as decoded.

## What it reads

- **URL.** Exactly one per array: the tar's plain URL. A tar.gz, a zip or anything else that does not start with
  a tar header raises and says so. The members are named by a param, not by `<url>::<glob>`, because `io` reads
  `::` as a zip member.
- **Images** (`members`). 8 bit JPEGs with three components (colour), the regular files whose full names the
  glob matches. A JPEG with one component (grey) among them is given with the same value in R, G and B, and the
  statement of sizes says how many there are. A match that is not a JPEG, or has another bit depth or number of
  components (CMYK), raises at open and says what the file is. A matched file named `._*` that starts with the
  AppleDouble magic number (`00 05 16 07`, the sidecar macOS tar writes beside a file) is left out.
- **Planes.** Plane k is the k-th image of `size`, sorted by full member name as strings, whatever order the tar
  stores them in. `z` is there for one image too; it is a stack of independent images, not depth. Axes `zcyx`,
  dtype `uint8`, `access` `plane`. Voxel size `None`: a JPEG's JFIF density is a print size and is not read as a
  pixel size.
- **Values** are the decoder's (`imagecodecs.jpeg_decode`, libjpeg-turbo: YCbCr to RGB), unchanged. A grey
  picture that was saved as a colour JPEG stays three channels, nearly but not exactly equal.
- **Label** (`classes`). The same members in the same order, chosen by the same url, `members`, `size`, `start`
  and `count`: `zyx` uint8, plane k filled with the id that `classes` gives the folder member k lies in (the
  last folder of its path). It is a class of the whole picture, not an outline: every pixel of the plane carries
  the id. `access` `chunk`: the ids are known at open, and a read fetches and decodes nothing.

## Reaching the members

A tar has no index: its members lie one after another, each behind a 512-byte header (and, in a PAX tar, an
extended header before it) that states its name and size. `open_array` opens the tar with `io.open` and walks the
headers by range reads, from the tar's first byte or from the header at `start`, to the `count`-th match or the
tar's end, and reads the first 2 kB of each matched member, where the JPEG frame header (SOF) states height,
width and components (further in, behind an EXIF block, the member is read on until the header is found). No
pixel is decoded at open.

`io` reads in blocks of 1 MiB. A member of 4 MiB or more is hopped over: the walk asks for the block its header
lies in and not for its body. Behind a smaller member the walk reads on, 2 MiB, then 4, up to 32 MiB a read
(four of `io`'s range requests side by side), so that a request holds many headers. **For images under 1 MiB
the walk therefore costs the tar's bytes from `start` to where it ends**: every block holds a header. Those are
the bytes the planes are read from, so reading a plane afterwards costs no network in the same job. The tar is
never fetched whole, unless the server has no Range or Content-Length (`NeedsFetch`), where `io.fetch` stages
it. A tar that is in the raw cache is read in place.

Arrays of one job that name the same url, `start`, `members` and `count` (the sizes of one glob, and the label
of each) share one walk. `read` takes one member by range and decodes it; the last decoded member is kept, so
the channels and the patches of one image cost one decoding.

## Choosing params

Every choice can be made from this snippet's own errors (`harness smoke` shows them); no other tool has to know
the format.

- `members`: a glob over the full member names (`fnmatch` syntax, case-sensitive: `*`, `?`, `[...]`; `*` also
  crosses `/`; a leading `./` of a name is dropped), e.g. `Fibres/*.jpg`. A name without glob characters is one
  member, and the walk stops at it. Bind without it and the error lists the folders of the tar's first 256
  files (or `count` files) from `start`, in the tar's order, e.g. `'Fibres/' (150 files: 150 .jpg; first header
  at byte 0)`, and says where that walk stopped. A glob that matches no image lists the folders of the whole
  walk.
- `size`: `[height, width]`. Bind without it. Where all the matched images have one size the array opens, and
  `size` need not be given. Where they differ, the error states each size with the number of images that have
  it and the first of them by name, the most frequent first, e.g. `the 309 images have 2 sizes as [height,
  width]: 308 are [768, 1024] (the first by name: '.../L3_0153....jpg'); 1 is [767, 1023] (the first by name:
  '...')`. Bind one array per size that is wanted, each with its `size` and all with the same url, `members`,
  `start` and `count`; say in the binding which sizes no array holds. A `size` that no image has raises with
  the same statement.
- `classes`: only on a label. `{folder name: id}` with ids from 1 to 255, e.g. `{Biological: 1, Fibres: 2}`;
  the names are the folders the images lie in (the last folder of each path), which the folder listing shows,
  and the ids are the binding's choice (the record's order of classes, where it has one). Give the label the
  url, `members`, `size`, `start` and `count` of its raw. One mapping can serve every label of a dataset: names
  that no chosen image lies in are ignored. An image in a folder the mapping does not name raises, and the
  error lists the folders the chosen images lie in with their numbers.
- `count` and `start`: the span of the tar an array reads. `count` is how many images the glob is to match:
  the walk stops at the `count`-th match in archive order, and fewer matches raise. `start` is the byte of the
  header the walk begins at, a multiple of 512; what lies before it is not seen and costs nothing. They are for
  - a folder of a larger tar: `start` at the folder's `first header at byte N` and `count` its number of files,
    both from the listing;
  - a tar too large for one job's byte cap, bound in spans: the first array has `count: N`; every error of a
    walk that `count` ended says `the walk stopped ... after N files, at byte B of S (it began at byte A, about
    X bytes a file) ... params.start: B walks on from there`, and the next array has `start: B` (and a `count`
    of its own, or none for the rest). To get that statement for a span that would open, bind it once with a
    `size` no image has (`[1, 1]`): the error then states the sizes of the span's images and where it stopped.
    The bytes a file takes on average say how many files fit under the cap.

  `count` counts images of every size, before `size` leaves any out, so the arrays of one glob all take the
  same `count` and `start`. Give them and the reason in the binding.

An array whose planes are no larger than the crop size (256) is cropped whole; on larger planes a crop is a
window at a random place of the plane. The sampler draws an array in proportion to its crop positions, so of two
arrays of one glob the one with the larger planes gets more crops per image.

## Known limits

- **Bytes.** For images under 1 MiB each, opening an array costs the tar's bytes from `start` to the end of
  its walk, on every job that reads it from the network (the block cache is per job), and every array of a
  binding is opened by every job. A binding whose spans add up to more than the job's byte cap fails with
  `BudgetExceeded`, however few planes are read. `start` and `count` bound one array; nothing makes the walk
  itself cheaper, because a tar states a member's place only in the header before it.
  A walk that `count` ends has asked for up to 32 MiB behind its last file (the read it was in), so a short span
  costs somewhat more than its files (20 files of 10.6 MB: 15.7 MB).
- **Memory.** The walk keeps a record per matched image (name, place, size) and reads up to 32 MiB at a time.
  Each member is read whole and decoded whole, so this is for pictures, not for whole slides.
- One tar per array; a member name that occurs twice in the matched set raises. Sparse members are not read.
- Only a plain tar: `.tar.gz`, `.tar.bz2`, `.tar.zst` are not read.
- 8 bit JPEGs with three components or one; 12 bit, CMYK and a height given after the scan (DNL) raise at open.
- The label is the folder's class painted over the whole plane. The snippet reads no table of classes and does
  not check that a folder's name is a class: the binding says which folders are.
- The planes of a `start`/`count` span are sorted by name within the span, not across spans.
