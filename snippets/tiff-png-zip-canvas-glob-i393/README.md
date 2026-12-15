# tiff-png-zip-canvas-glob-i393

Reads a set of grey single-plane images that **differ in height and width**, members of a zip, as one array: one
image per z plane. It is for sets that the other canvas readers refuse because the files are not of one kind:

- **TIFF or PNG by the first bytes, not by the name.** A folder of `*.png` may hold TIFFs (a mask saved with
  tifffile under a `.png` name). `png-zip-canvas-glob-i333` and its relatives stop at such a file with
  `is not a PNG (starts b'II*\x00...')`; `tiff-tiles-canvas-glob` reads TIFF only.
- **8 and 16 bits in one array.** The array is always `uint16`; an 8-bit file's values are returned unchanged.
  `tiff-png-zip-staged-glob-krokicki-39` tells TIFF from PNG the same way but needs one shape and one dtype.
- **Ordered by a key**, so that an image folder and a mask folder that name one image differently
  (`tifs/7_xy.tif`, `masks/7_xy_masks.png`) pair plane for plane.

**This snippet adds pixels the files do not hold.** An array has one shape, so every plane is a canvas (height,
width). An image's pixels sit unchanged in the centre of its plane; the rest of the plane is 0. See *What the
fill means*.

- **URLs.** Each URL names one zip that holds images: a plain `<zip url>`, or `<outer zip url>::<inner zip
  member>` for a zip nested in another. An outer member glob (`<outer zip url>::*/images.zip`) is expanded with
  `io.expand` and stands for every inner zip it matches. The images of all the zips are one set, ordered by key;
  a zip named twice raises. The pattern for the images is a param and not a `::<glob>` part of the URL so that
  the URL is the zip: `harness fetch` and `stage` fetch every binding URL, and one zip is one download in a few
  large requests where a member glob is one request per image. A URL whose `::` part is an image or a pattern
  over images raises (`... is not a zip`), and so does one with two `::`.
- **`glob`** (required) picks the images inside each zip: an `fnmatch` pattern over member names (`*` also
  crosses `/`). A pattern with no match raises and lists the zip's file counts by folder and extension.
- **`key`** (optional) orders the planes. It is a regular expression matched against the whole base name (the
  member name after its last `/`, extension included); a file's key is what its capture groups hold. Planes are
  ordered by key, digit runs comparing as numbers (`9_xy` before `10_xy`). Without it the key is the base name
  without its extension. A name the expression does not match raises, and so do two files with one key. Give a
  raw and its labels the same expression, one that holds what identifies an image and leaves out what differs
  between the folders: arrays with the same keys are in the same order.
- **The canvas.** Without `params.canvas`, `open_array` reads the header of every matched image, in the order
  the images lie in the zip, and the canvas is the largest height and the largest width among them (not always
  those of one image). A PNG's header is its first 29 bytes. A TIFF's tags may follow its pixels, so a TIFF
  member is read (and inflated) whole. Over the network this costs about the bytes of the zip that the matched
  images span, once per job (69.9 MB and 9 s for the example), and nothing when the zip is in the raw cache.
- **`canvas: [height, width]`** (optional) gives the canvas and spares that read: only the first image's header
  is read at open, the others are checked when `read` decodes them. Give the numbers the snippet measured (see
  *Choosing params*), the same for a raw and its labels. An image of `h x w` occupies rows `(height - h) // 2`
  to `+ h` and columns `(width - w) // 2` to `+ w`; every other pixel is 0. An image taller or wider than a
  given canvas raises at `read`, naming the file and its size: nothing is ever cropped.
- **Files.** One grey plane each, of 8 or 16 unsigned bits, any height and width:
  - PNG: colour type 0. RGB, palette and alpha PNGs, grey PNGs of 1, 2 or 4 bits and grey
    PNGs with a transparent value (tRNS) raise.
  - TIFF: classic or BigTIFF, either byte order, any compression `tifffile` and `imagecodecs` decode, strips or
    tiles, one page in one series whose axes are `YX` once size-1 axes are dropped, PhotometricInterpretation
    MINISBLACK. A ColorMap beside MINISBLACK is ImageJ's display LUT; the samples are intensities and are
    returned as stored (15 of the example's TIFFs carry one). Stacks, RGB, palette (PALETTE) and inverted
    (MINISWHITE) TIFFs, and signed, 32-bit and float samples raise.
  - Anything else (a macOS `._` sidecar, a text file) raises with its first bytes.

  Every refusal names the file and says what it is: at open when the canvas is measured, at `read` when it is
  given.
- **Axes.** `zyx`; `z` is there for one image too. The z axis is a stack of independent images in key order,
  not depth.
- **dtype.** `uint16`, whatever the files: it does not depend on which file comes first or on `canvas`. A set of
  8-bit files only is returned as `uint16` too (`harness smoke` then warns that the record says `uint8`).
- **Access.** `plane`: `zipfile` inflates the member and checks its CRC, and the image is decoded whole
  whatever the region (`imagecodecs.png_decode`, `tifffile`). The last plane built is kept. A zip that `io.open`
  can read by range (a plain URL, a stored member of an outer zip) is read that way: its directory at open, each
  image's bytes when `read` asks (in `io`'s 1 MiB blocks). A deflated inner zip, or a server that ignores Range,
  raises `NeedsFetch` and the whole zip is staged with `io.fetch` at open. No pixel is decoded at open.
- **Voxel size.** `None`, always. The files of one array need not share a pixel size (the example's do not:
  33.9 to 108.3 nm per pixel by the ImageJ `XResolution` of the 118 TIFFs that state one, and its masks state
  none), and a plane has one grid, so the snippet states none rather than the first file's.

## What the fill means

- The 0 around an image is not data. An image may hold real 0 pixels too (184,577 of the example's 57,207,614
  raw pixels are 0, and 0 is the background of its masks), so the fill cannot be told from data by its value; an
  image's extent can be recomputed from its height and width only.
- The harness draws crops anywhere on the canvas. A crop therefore shows an image, or a part of it, with black
  around it, and its intensity stretch includes the fill. A crop that holds no image pixel is constant and the
  harness's content filter drops it; so is a crop whose image covers less than 5% of it.
- One large image makes every other plane of the array mostly fill, and `harness crop` gives up after
  `10 * n` draws. The glob is the only way to split a set, so bind images of very different sizes as several
  arrays where the member names tell them apart. The example does: one array per view (`*_xy`, `*_xz`, `*_yz`)
  is 86.6% fill and a random box holds enough of an image in about 30% of the draws (by the sizes of the
  images); one array over all 120 files (`2924 x 2924`) is 94.4% fill, about 12% of the draws, and
  `harness crop --n 4` made 1 crop of 4 from it.
- A label is placed by its own height and width. A mask that is not of its image's size is centred all the same
  and is then off its image; the snippet reads one array at a time and cannot see that. Compare the sizes of
  the pairs before binding a folder of masks to a folder of images (the example's 120 pairs agree).
- The planes are independent images. z is the order of the keys, not depth, and position on the canvas says
  nothing about where an image lay in the field it was cut from.

## Choosing params

No param needs `harness describe`: the snippet says what the zip offers.

- `glob`: the record's path pattern for the images, anchored at their folder. A bare `*.png` also matches macOS
  sidecars (`__MACOSX/masks/._a.png`), which raise. A pattern that matches nothing raises with the zip's file
  counts by folder and extension (up to 40 folders), to choose from.
- `key`: start without it; names that differ between a raw's and a label's folder only after the part that
  orders them (`7_xy`, `7_xy_masks`) usually sort alike already. Give it when the folders name an image
  differently in a way that changes the order, or to make the pairing explicit: an expression whose groups hold
  the parts that identify an image. An expression that does not fit raises with the first base name it fails on;
  one that leaves out too much raises with the two files that share a key.
- `canvas`: leave it out, and `harness smoke` reports the array's shape `[n, height, width]` as the snippet
  measured it. To spare later jobs the read of every header, put that height and width in the binding as
  `canvas`, with a reason. A canvas that is too small cannot give a wrong plane, only an error that names the
  first image that does not fit; a canvas larger than measured only adds fill.

## Known limits

- The fill, above. A set whose images share one shape belongs to a reader that adds nothing
  (`tiff-png-zip-staged-glob-krokicki-39`, `image-tiles-glob`).
- With a given `canvas`, the size and kind of every image but the first are checked at `read`, image by image,
  not at open.
- Each image is decoded whole and each plane is a full canvas in memory (`2 x height x width` bytes); reading a
  z range stacks that many canvases. A stored member holding an uncompressed TIFF is read whole too, although
  its rows could be read in part.
- Measuring the canvas reads every TIFF member whole (a TIFF's tags may be anywhere in the file), so for a set
  of TIFFs it costs the set's size in the zip.
- A deflated inner zip is fetched whole at open even when one image is wanted, since its directory is at its
  end.
- One grey plane per file: no stacks, no colour, no channels, no JPEG.
- No voxel size (above). Where every file of a folder has one pixel size, this snippet still states none.
- The example is deflated members of a zip at a plain URL: big-endian ImageJ TIFFs, PNGs of 8 and 16 bits and
  little-endian TIFFs written by tifffile. Stored members, BigTIFF, compressed and tiled TIFFs, 8-bit TIFFs,
  the refused kinds of file, nested zips and several URLs were exercised on synthetic zips over a local range
  server only.

## Example

`examples/caltechdata-3yvt7-dm257-celegans-germline-nuclei.yaml`: CaltechDATA record 3yvt7-dm257,
`Cellpose_germlineNuclei-1.0_2023.zip` (94.0 MB; the download URL redirects to `caltech2.osn.mghpcc.org`).
120 2D slices of *C. elegans* germline nuclei, `training/trainingData/tifs/<n>_<view>.tif` (n = 0..119, view
xy, xz or yz), each with an instance mask `masks/<n>_<view>_masks.png`; 104x1996 to 2924x397 pixels, every mask
of its image's size. The images are uint16 big-endian ImageJ TIFFs, uncompressed. Of the masks, 82 are 16-bit
PNGs, 21 are 8-bit PNGs and 17 are uint16 TIFFs written by tifffile under their `.png` names (n = 89..100 and
115..119). All members are deflated but 4 masks.

Bound as three raws with their labels, one per view: xy `(70, 2924, 1409)`, xz `(26, 2924, 1194)`, yz
`(24, 668, 2924)`.

Tested from data.caltech.edu by range requests: without `canvas` the snippet measured those three canvases
(smoke: 69,929,425 bytes, 9 s); with them, smoke cost 4,917,713 bytes and 2.5 s, `harness describe --binding`
read five planes of each label (one 4-connected component per id on nearly all), and `harness crop --n 4` made
4 crops of 4 with each of three seeds (3 to 11 boxes rejected for content), which `harness verify` passed once
the record carried a licence. All 120 planes of the images and of the masks were then read through the snippet
from a copy of the zip behind a local range server and compared with a decoding of every member that uses
neither `tifffile` nor `imagecodecs` (the TIFF strip read from its IFD by hand, the PNG inflated and unfiltered
with `zlib`): each plane holds its file's pixels at the stated place and 0 elsewhere, and a TIFF under a `.png`
name is read after a PNG (plane 88 to 89, 114 to 115, and 54 to 100 with a given canvas).

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
