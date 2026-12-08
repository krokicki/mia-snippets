# gif-grey-tiles-glob-krokicki-90

Reads a set of one-image 8-bit grey files, **GIF** or single-page grey TIFF, and presents it as one `uint8`
array: one file per z plane (`zyx`), or no z axis for a single file (`yx`). The format is taken from each
file's first bytes, not its name. It exists for datasets whose images and masks are GIF files, which no other
snippet reads, and whose folders mix in a few TIFFs under a `.gif` name.

- **URLs.** Each URL is a plain file, a zip member `<zip url>::<member>`, a zip member glob
  `<zip url>::<pattern>` or a glob over an HTTP directory index `<dir url>/::<pattern>` (`fnmatch` syntax: `*`,
  `?`, `[...]`, `[!...]`; `*` also crosses `/`). A glob is expanded with `io.expand` and sorted by name; several
  URLs are concatenated in binding order, and a file named twice raises. To leave one file out of a folder, bind
  the folder as several globs that skip it (`00[!6]_*.gif` and `0[!0]?_*.gif` leave out `006_*.gif`).
- **GIF** (`GIF87a`, `GIF89a`). A GIF stores an index per pixel and a colour table. A pixel's value here is
  the **grey level of its colour table entry**, never the stored index, so a mask saved with a palette reads as
  the greys a viewer shows. The snippet walks the file's blocks itself and requires:
  - one image. A file with several (an animation, tiles on a screen) or none raises with their number, sizes
    and positions;
  - an image that covers the whole logical screen, else the other pixels have no value and it raises;
  - a colour table, the image's own or else the global one;
  - every colour **the pixels use** to be a grey (R = G = B). Otherwise it raises and lists `index: (R, G, B)`
    of the first eight such colours, so a coloured class map is never reduced to its red sample. Unused table
    entries are not looked at;
  - no pixel with the index that a graphic control extension makes transparent (a transparent index that no
    pixel uses is fine).

  The indices come from giflib through `imagecodecs.gif_decode(..., asrgb=False)`, which undoes the LZW coding
  and interlacing and raises when the pixel data ends early; a file cut inside a block, or without its trailer,
  raises as truncated. There is no `palette: index` param: where the table is the grey ramp (entry i is
  (i, i, i), as in the example's files) index and grey level are the same number.
- **TIFF.** One page, one series, axes `YX`, `uint8`, photometric `MINISBLACK`, read as stored with `tifffile`.
  Anything else (16 bit, RGB, palette, `MINISWHITE`, a stack) raises and says what the file holds. This is for
  the stray TIFF in a GIF folder; `image-tiles-glob-krokicki-9` reads sets of TIFF, PNG and JPEG tiles.
- **Any other file** raises with its first bytes.
- **Files of one array** must all have the first file's height and width; one that differs raises at `read`
  with both sizes.
- **`pair_urls`, `unpaired`: planes by file stem.** Without them planes are in expansion order (sorted by name
  per glob). With `pair_urls` (the URLs, globs included, of the array this one pairs with, copied from that
  array's binding entry), plane k is the file whose stem equals the stem of file k of `pair_urls`. A stem is
  the file name without directories and without its last extension. Open fails when a file of `pair_urls` has
  no file here, when two files on one side share a stem, and when a file here has no partner, unless
  `unpaired: drop` is set, which leaves those files out. The error counts the stems without a partner on each
  side and names the first eight, and names `unpaired: drop` when that would settle it.
  - Use `pair_urls` alone on a label to have its one-to-one pairing with the raw checked at open rather than
    assumed from two globs sorting alike.
  - Use `pair_urls` with `unpaired: drop` on a **raw** whose label covers only part of it (a second grader's
    masks of 43 of 207 images): the raw then holds exactly the images that have a mask, in the masks' order,
    and the label stays in glob order.

  Put `pair_urls` on one of the two arrays and leave the other in glob order: this snippet sees only the other
  array's URLs and takes them in `io.expand` order, URL by URL. Both params are chosen from the folder
  listings (`harness list <zip url>`) and from this snippet's own errors; nothing about them needs the file
  contents.
- **Access.** `plane`: one file is one z plane, and any region of it costs the whole file (a GIF has no random
  access). A stored member or a Range-capable plain URL is read through `io.open`; a deflated member (or a
  server ignoring Range) raises `NeedsFetch` and is staged whole with `io.fetch`. `open_array` expands the
  globs (for `pair_urls` too: the same zip directory or one more, no file data) and reads the first file only,
  for the plane's size; the other files are fetched when `read` asks for them. The last decoded file is kept.
- **dtype** `uint8`, always. **Voxel size:** `None`: a GIF states no pixel size, and TIFF resolution tags
  describe print size.

## Known limits

- Grey only. A GIF whose pixels use a colour with R, G, B that differ raises; there is no mapping from colours
  to class ids and no access to the stored indices.
- One image per file. Animated or multi-image GIFs raise; nothing is composed from frames.
- `open_array` reads the first file only, so a later file that is damaged, coloured or of another size shows
  at `read` of its plane. For the example every plane of every array was read once (see below).
- PNG, JPEG, BMP and multi-page or colour TIFF are not read.
- Stems are compared without directories, so two files with the same name in different folders of one array
  raise once `pair_urls` is used; such a set needs one binding entry per folder.
- Each file is read whole into memory: for tiles, not for large images. Over HTTP each deflated zip member
  costs its own requests, made lazily per plane.
- Interlaced GIFs rely on giflib de-interlacing the rows, which it did on a synthetic interlaced file with the
  harness's pinned `imagecodecs` (2026.10.10); the example's files are not interlaced.

## Example

`examples/duke-zemborain-snp-net-corneal-nerves.yaml`: in vivo corneal confocal microscopy images of the
subbasal nerve plexus with semantic masks, in `Raw.zip` (202 MB, deflated members) behind a Duke Box
shared-file URL.

- Raw 0 `Raw/SNP-Net/imgs/*.gif`: `zyx` (207, 384, 384) `uint8`. 205 files are GIF89a (one 384x384 image, a
  256-entry global colour table that is the grey ramp, not interlaced); 2 are uncompressed 8-bit grey TIFFs
  named `.gif` (`006_OS_000002.gif`, `008_OD_000001.gif`).
- Label 0 `Raw/SNP-Net/masks/*.gif`, paired to raw 0 by stem (`pair_urls`): 207 GIFs holding only 0
  background, 84 nerve, 169 immune cell and 254 neuroma.
- Raw 1 and label 1: the second grader's masks `Raw/SNP-Net/masks_other/` (43 files, same names and values)
  and the images they exist for, chosen from `imgs/` with `pair_urls` and `unpaired: drop`. One of the 43,
  `006_OS_000002.gif`, is left out by the globs: it is not drawn on the image of that name (no overlap with
  the first grader's mask, where the other 42 have a Dice of 0.59 to 0.80), so the pair has 42 planes.

Every plane of the four arrays (498 reads) was read through the snippet and compared with a separate decode
of the same zip member (an LZW decoder written for the test, the colour table applied by hand; `tifffile` for
the two TIFFs): all equal. The z axis is a stack of independent images, not a volume. The example binding's
`snippets_commit` is the commit before this snippet's own (a binding can't name the commit that adds it); a
binding written by the worker names a commit that contains the snippet.
