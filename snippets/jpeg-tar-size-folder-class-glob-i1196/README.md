# jpeg-tar-size-folder-class-glob-i1196

Reads the JPEG images of a plain, uncompressed tar as one array per image size, and their class, given by the
folder each image lies in, as a label on the same planes:

- **the images**: the members a glob over their names matches **that have one height and width** (`size`), one
  image per z plane with red, green and blue as the c axis (`zcyx`, uint8);
- **their class** (with `classes`): the same members in the same order, each plane filled with the id that
  `classes` gives the image's folder (`zyx`, uint8).

It was written for a deposit of one tar per class (`Fibres.tar` holds `Fibres/L9_<hash>.jpg`, ...), where the
folder is the only annotation and the images of one tar are not all of one size (947 of 768x1024 and 6 of
1536x2048 in `Biological.tar`), with names that do not tell the sizes apart. `png-jpeg-tar-glob-krokicki-171`
reads such a tar only where a glob can narrow to one size, and no tar reader gave a folder's class.

**Nothing is padded, cropped or resampled.** A glob whose images have several sizes is bound as several arrays,
one per size, all with the same url, `members` and `count`; each plane is one file's pixels as decoded.

## What it reads

- **URL.** Exactly one per array: the tar's plain URL. A tar.gz, a zip or anything else that does not start
  with a tar header raises and says what the file starts with. The members are named by a param, not by
  `<url>::<glob>`, because `io` reads `::` as a zip member.
- **Images** (`members`). 8 bit JPEGs with three components (colour), the regular members whose full names the
  glob matches. A JPEG with one component (grey) among them is given with the same value in R, G and B, and the
  statement of sizes says how many there are. A match that is not a JPEG, or has another bit depth or number of
  components (CMYK), raises at open and says what the file is.
- **AppleDouble sidecars are never images.** A matched member whose file name starts with `._` and whose data
  starts with the AppleDouble magic number (`00 05 16 07`) is left out, whatever the glob.
- **Planes.** Plane k is the k-th image of `size`, sorted by full member name as strings, whatever order the tar
  stores them in. `z` is there for one image too; it is a stack of independent images, not depth. `access` is
  `plane`. Voxel size `None`: a JPEG's JFIF density is a print size and is not read as a pixel size.
- **Image values** are the decoder's (`imagecodecs.jpeg_decode`, libjpeg-turbo: YCbCr to RGB), unchanged. c is
  the file's R, G, B, or the samples `channels` names in the order it names them. No sample is combined, scaled
  or converted.
- **Label values** (`classes`). An image's class is the name of the folder that holds it directly, the last
  folder of its path (`Fibres` for `Fibres/a.jpg` and for `set/Fibres/a.jpg`). Its plane holds the id that
  `classes` gives that name at every pixel: the class is of the whole image, not an outline of anything in it.
  The label is opened with the url, `members`, `count`, `size` and `planes` of the raw it pairs with; both forms
  choose and order the members in the same code, so plane k of the label is the class of plane k of the raw.

## Reaching the members

A tar has no index: its members lie one after another, each behind 512-byte header records (a pax or GNU
long-name record first, where it has one) that state its name and size. `open_array` opens the tar with
`io.open` and walks the headers from the tar's first byte, going from one to the next by the size field, up to
the `count`-th match or the tar's end. Of every member the glob matches it reads the first 2 kB as well, where
the JPEG's frame header (SOF) states height, width and components (further in where the header lies behind an
EXIF block). The sizes are therefore known before any pixel is decoded, and the errors state them.

`io` reads and keeps blocks of 1 MiB, so a header costs the block it lies in:

- a member of 2 MiB or more is **hopped over**: the walk asks for the block of the next header, one request,
  and the blocks between are never fetched (unless a read-ahead already held them);
- behind a shorter member the walk **reads on**, 1 MiB, then 2, 4, ... up to 32 MiB at a time (four 8 MiB
  requests side by side), since nearly every block between holds a header. **A tar of members shorter than
  1 MiB costs the walk all of its bytes**: `Fibres.tar` (153 JPEGs of about 0.5 MB) costs its 83,684,864.
  Those blocks are the ones the planes are read from afterwards, at no further cost.

The tar is never fetched whole, unless the server has no Range or Content-Length (`NeedsFetch`), where
`io.fetch` stages it. A tar that is in the raw cache is read in place, with no network.

`read` of an image plane takes its member by range (from the job's blocks where the walk fetched them) and
decodes it; the last decoded member is kept, so the channels and the patches of one image cost one decoding.
`read` of a label plane reads nothing: the walk already read the frame header that gives the plane its size.

Arrays of one job that name the same url, `members` and `count` (the sizes of one glob, and each raw and its
label) share one walk.

## Choosing params

Every choice can be made from this snippet's own errors (`harness smoke` shows them).

- `members`: a glob over the full member names (`fnmatch` syntax, case-sensitive: `*`, `?`, `[...]`; `*` also
  crosses `/`), e.g. `Fibres/*.jpg`. A name without glob characters is one member, and the walk stops at it.
  Bind without it and the error lists the folders of the tar's first 256 files (or `count` files) in archive
  order with the files of each extension in each, e.g. `'Biological/' (256 files: 256 .jpg); the walk stopped
  after 256 files, at byte 192489984 of 700318720`. A glob that matches no image lists the folders of the whole
  walk.
- `size`: `[height, width]`. Bind without it. Where all the matched images have one size the array opens, and
  `size` need not be given. Where they differ, the error states each size with the number of images that have it
  and the first of them by name, the most frequent first, e.g. `the 953 images have 2 sizes as [height, width]:
  947 are [768, 1024] (the first by name: Biological/L7_00dd...jpg); 6 are [1536, 2048] (the first by name:
  ...)`, and then the folders the walk saw. Bind one array per size that is wanted, each with its `size` and all
  with the same url, `members` and `count`; say in the binding which sizes no array holds. A `size` that no
  image has raises with the same statement.
- `classes`: folder name -> id from 1 to 255, on a label only. The names are the folders the images lie in:
  bound with a mapping that lacks one, the error lists every folder the chosen images lie in with its number of
  images (`lie in the folders 'Biological' (947 images)`). The ids are the binding's choice (the folder names
  state no number); give the same mapping to every label of a dataset, so that an id means one class everywhere.
  0 is "no class" to the harness.
- `count`: how many images the glob is to match. The walk stops at the `count`-th match in archive order; fewer
  matches raise, with the folder list. Without it the tar is walked to its end. A match further into the tar
  than the `count`-th is not seen, so `count` is for the start of a tar: the part of a large tar that fits the
  job's byte cap, or a part to try the params on (the errors then say that they describe the first `count`
  matches and the folders of the tar's start only). It counts images of every size, before `size` leaves any
  out, so the arrays of one glob, and a label and its raw, all take the same `count`. A tar stores its members
  in the order they were packed, which need not be by name: the first `count` are a part of the folder, not the
  first names of it.
- `planes`: the number of planes of the array: the number the statement of sizes gives for its `size` (smoke's
  `shapes` gives it too), so a changed tar fails at open instead of shifting z.
- `channels`: which of the three samples the image array holds, `0` R, `1` G, `2` B; without it all three. A
  JPEG does not say that its samples repeat one grey value or that one is empty; it is seen in the values. Bind
  without `channels` and run `harness describe --binding`: it gives each channel's `min`, `p1`, `p50`, `p99`
  and `max` on the middle plane of each array. One plane is a hint: look at more images than one before leaving
  a sample out, and give the numbers in the binding. It is not taken together with `classes`.

An array whose planes are no larger than the crop size (256) is cropped whole, one image per crop; on larger
planes a crop is a window at a random place of the plane. The sampler draws an array in proportion to its crop
positions, so of two arrays of one glob the one with the larger planes gets more crops per image. The snippet
cannot change that (it neither pads nor crops).

## Known limits

- **Bytes.** The walk costs every 1 MiB block that holds a header up to the last member wanted, on every job
  that reads the tar from the network (the block cache is per job): all of a tar whose members are shorter than
  1 MiB. A multi-GB tar of such members can pass the job's byte cap (`BudgetExceeded`); `count` bounds the walk
  to the start of the tar, and nothing bounds it to a part that lies late in it.
- **Requests.** The walk is one request per 8 MiB it reads on and one per hop (13 for the 80 MiB of
  `Fibres.tar`). A host that limits requests counts them: b2share.eudat.eu answered the harness 429 with
  `x-ratelimit-limit: 5000`, `x-ratelimit-remaining: 0` and `retry-after: 999` while this snippet was tested,
  and `io` then waits, up to its patience, so a job can take long or fail there whatever it reads.
- **Read-ahead.** Behind short members the walk asks for up to 32 MiB at once, so it can fetch up to that much
  behind the `count`-th match, and a long member that lies inside a read-ahead is fetched with it, not hopped
  over (on a tar with 57 members of 8 MB among 3,355 of 0.5 MB the walk fetched 2.17 of 2.27 GB).
- The class is the folder's name and nothing else: a deposit whose folders are not classes, or that states the
  class elsewhere (a table, the file name), is not read as a label by this snippet.
- Each member is read whole into memory and decoded whole, so this is for small images, not for whole slides.
- Only a plain tar; a `.tar.gz`, `.tar.bz2` or `.tar.xz` is not read. One tar per array; a member name that
  occurs twice in the matched set raises. Sparse members and links are not files to the walk.
- 8 bit JPEGs with three components or one; 12 bit, CMYK and a height given after the scan (DNL) raise at open.
