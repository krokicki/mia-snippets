# tiff-grey-lut-zip-canvas-glob-i493

Reads a set of grey single-plane TIFFs that **differ in height and width** and are **not of one kind**, members
of a zip, as one array: one image per z plane. The kinds it reads together:

- 8-bit grey (PhotometricInterpretation MINISBLACK),
- 16-bit grey (MINISBLACK, with or without a ColorMap tag beside it),
- 8-bit **palette** files (PhotometricInterpretation PALETTE) whose colormap is a **grey display LUT**.

It is for sets that the other canvas readers stop at: `tiff-png-zip-canvas-glob-i393` reads 8 and 16 bits
together but refuses every palette file, and `tiff-palette-nested-zip-canvas-krokicki-75` reads a palette only
when its colormap is the plain ramp (entry i = grey level i) and needs one dtype for the array.

**This snippet adds pixels the files do not hold.** An array has one shape, so every plane is a canvas (height,
width). An image's pixels sit unchanged in the centre of its plane; the rest of the plane is 0. See *What the
fill means*.

## What a palette file's values are

The stored indices, unchanged. The colormap is never applied.

ImageJ keeps an image's pixel values and its lookup table (LUT) apart: the LUT says how bright each value is
shown. The example's files, written by ImageJ 1.54, show how it saves the two: an 8-bit image whose LUT is not
the plain ramp is a palette TIFF, values as indices and the LUT as the ColorMap, and a 16-bit image with the
same LUT keeps MINISBLACK and has the ColorMap beside it. So a palette file out of ImageJ is a grey image with a
display setting, as long as the LUT is grey.

The snippet reads a palette file only when its colormap says so itself:

- every entry is grey: red = green = blue;
- the grey never falls as the index rises, and the last entry is brighter than the first.

Then a larger index is never shown darker, and the indices are the intensities. Applying such a LUT would only
lose values (the example's maps 256 indices to 193 grey levels). Any other palette raises, naming the file and
describing the colormap: its size, its first three entries, and where it stops being a grey rising LUT (the first
entry that is a colour, or the first index at which the grey falls, an inverting LUT being named as one). The
snippet does not guess what such indices mean: under a colour palette they may be classes or picture colours,
and under a falling grey the stored values run opposite to what the author saw.

The colormaps that were accepted are reported on the opened array as `colormaps`: each distinct colormap in words
(`256 grey entries (red = green = blue, of 16 bits) that never fall, from 0 at index 0 to 49152 at index 255,
193 distinct levels`) with the files that carry it. It covers the files whose headers were read so far: all of
them when the canvas was measured. The harness does not print it; it is there for a test or a debugging round
that opens the array.

A ColorMap beside MINISBLACK is not looked at: the samples are grey values by the file's own word.

## URLs and params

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
  ordered by key, digit runs comparing as numbers (`img_9` before `img_10`). Without it the key is the base name
  without its extension, which already pairs two folders that give an image one name (`source/img_7.tif`,
  `target/img_7.tif`). A name the expression does not match raises, and so do two files with one key.
- **The canvas and the dtype, measured.** Without `canvas`, `open_array` reads the header of every matched
  image. The canvas is the largest height and the largest width among them (not always those of one image), and
  the dtype is the one that holds every file: `uint8` when every file has 8-bit samples, else `uint16`. A TIFF's
  tags may follow its pixels, so each member is read (and inflated) whole for its header. That is every matched
  byte, so a zip whose matched members are half of it or more (by compressed size) is taken whole with
  `io.fetch`: one download in large pieces, kept in the dataset cache, where range reads would be a request for
  every member. A zip of which the images are a small part is read by range, member by member. Nothing is read
  over the network when the zip is in the raw cache.
- **`canvas: [height, width]`** with **`dtype`** (`uint8` or `uint16`), both optional, give what the snippet
  would measure and spare that read: only the first image's header is read at open, and the others are checked
  when `read` decodes them. `canvas` needs `dtype` (without the headers the snippet cannot tell it) and raises
  without it. Give the numbers the snippet measured (see *Choosing params*), the same canvas for a raw and its
  labels. An image of `h x w` occupies rows `(height - h) // 2` to `+ h` and columns `(width - w) // 2` to
  `+ w`; every other pixel is 0. An image taller or wider than a given canvas raises at `read`, naming the file
  and its size, and so does a 16-bit file in an array given as `uint8`: nothing is ever cropped or cut. `dtype`
  alone (canvas measured) is checked at open; `uint16` for a set of 8-bit files is allowed.
- **Files.** One plane each, of 8 or 16 unsigned bits, any height and width: classic TIFF or BigTIFF, either
  byte order, any compression `tifffile` and `imagecodecs` decode, strips or tiles, one page in one series whose
  axes are `YX` once size-1 axes are dropped, PhotometricInterpretation MINISBLACK or PALETTE (as above).
  Stacks, RGB, inverted grey (MINISWHITE), signed, 32-bit and float samples raise, and so does anything that is
  no TIFF (a macOS `._` sidecar, a `.DS_Store`), with its first bytes. Every refusal names the file and says
  what it is: at open when the canvas is measured, at `read` when it is given.
- **Axes.** `zyx`; `z` is there for one image too. The z axis is a stack of independent images in key order,
  not depth.
- **Values.** As stored. An 8-bit file in a `uint16` array keeps its values 0..255 beside 16-bit files of any
  range: the snippet rescales nothing, and the planes of such an array are on different intensity scales.
- **Access.** `plane`: `zipfile` inflates the member and checks its CRC, and `tifffile` decodes the image whole
  whatever the region. The last plane built is kept. A zip that `io.open` can read by range (a plain URL, a
  stored member of an outer zip) is read that way unless measuring took it whole: its directory at open, each
  image's bytes when `read` asks. A deflated inner zip, or a server that ignores Range, raises `NeedsFetch` and
  the whole zip is staged with `io.fetch` at open. No pixel is decoded at open.
- **Voxel size.** `None`, always. The files of one array need not share a pixel size (the example's do not:
  64.54 to 109.64 nm per pixel by their ImageJ `XResolution`, and three state none), and a plane has one grid,
  so the snippet states none rather than the first file's.

## What the fill means

- The 0 around an image is not data. An image may hold real 0 pixels too (1,830,005 of the example's
  413,488,027 training image pixels are 0, and 0 is the background of its masks), so the fill cannot be told
  from data by its value; an image's extent can be recomputed from its height and width only.
- The harness draws crops anywhere on the canvas. A crop therefore shows an image, or a part of it, with black
  around it, and its intensity stretch includes the fill. A crop that holds no image pixel is constant and the
  harness's content filter drops it; so is a crop whose image covers less than 5% of it.
- One large image makes every other plane of the array mostly fill (the example's arrays are 52.1% and 55.8%
  fill), and `harness crop` gives up after `10 * n` draws. The glob is the only way to split a set, so bind
  images of very different sizes as several arrays where the member names tell them apart (the example's
  `img_N` do not).
- A label is placed by its own height and width. A mask that is not of its image's size is centred all the same
  and is then off its image; the snippet reads one array at a time and cannot see that. Compare the sizes of
  the pairs before binding a folder of masks to a folder of images (the example's 237 pairs agree).
- The planes are independent images. z is the order of the keys, not depth, and position on the canvas says
  nothing about where an image lay in the field it was cut from.

## Choosing params

No param needs `harness describe`'s format parsers: the snippet says what the zip offers and what it measured.

- `glob`: the record's path pattern for the images, anchored at their folder. A bare `*.tif` also matches macOS
  sidecars (`__MACOSX/images/._a.tif`), which raise. A pattern that matches nothing raises with the zip's file
  counts by folder and extension (up to 40 folders), to choose from.
- `key`: start without it. Give it when the folders name an image differently (`7.tif`, `7_mask.tif`): an
  expression whose groups hold the parts that identify an image, the same for a raw and its labels. An
  expression that does not fit raises with the first base name it fails on; one that leaves out too much raises
  with the two files that share a key.
- `canvas` and `dtype`: leave both out. `harness smoke` then reports each array's shape `[n, height, width]` as
  the snippet measured it, and warns when an array's dtype is not the record's; `harness describe --binding`
  (which opens the arrays through the snippet) reports each array's dtype. To spare later jobs the read of every
  header, put that height and width and that dtype in the binding, with a reason. Wrong numbers cannot give a
  wrong plane, only an error that names the first image that does not fit; a canvas larger than measured only
  adds fill.

## Known limits

- The fill, above. A set whose images share one shape belongs to a reader that adds nothing.
- 8- and 16-bit files in one array are on different scales (above); the snippet does not bring them to one.
- A palette's colormap decides alone whether the file is read. A grey rising LUT over values that are not
  intensities (class numbers shown in greys) is read as intensities; a grey image under a colour LUT or an
  inverting LUT is refused although ImageJ would call its indices pixel values.
- With a given `canvas`, the size and kind of every image but the first are checked at `read`, image by image,
  not at open, and `colormaps` grows as files are read.
- Each image is decoded whole and each plane is a full canvas in memory (`height x width` samples); reading a z
  range stacks that many canvases. A stored member holding an uncompressed TIFF is read whole too, although its
  rows could be read in part.
- Measuring reads every matched member whole (a TIFF's tags may be anywhere in the file): the set's size in the
  zip, or the whole zip when the set is half of it or more. A zip that large and over the job's byte cap can
  only be opened with `canvas` and `dtype` given.
- A deflated inner zip is fetched whole at open even when one image is wanted, since its directory is at its
  end.
- One grey plane per file: no stacks, no colour, no channels, no PNG or JPEG.
- No voxel size (above). Where every file of a folder has one pixel size, this snippet still states none.
- The example is deflated members of zips at plain URLs: big-endian uncompressed single-strip ImageJ TIFFs, with
  one colormap. Stored members, BigTIFF, little-endian, compressed and tiled TIFFs, the plain-ramp palette, the
  refused palettes and files, nested zips and several URLs were exercised on synthetic zips over a local range
  server only.

## Example

`examples/zenodo-20597920-irm-microtubules.yaml`: Zenodo record 20597920, *IRM_InVitroMT*, interference
reflection microscopy images of in vitro microtubules with manually drawn binary masks, in two zips at
`zenodo.org`.

| zip | images | masks | sizes (height x width) |
| --- | --- | --- | --- |
| `Training_dataset.zip` (465,895,413 bytes) | `Training_dataset/Training_source/img_N.tif`, 206 | `Training_dataset/Training_target/img_N.tif`, 206 | 706x732 to 2048x2048 |
| `Test_dataset.zip` (82,390,309 bytes) | `Test_dataset/Prediction_source/img_N.tif`, 31 | `Test_dataset/Prediction_target/img_N.tif`, 31 | 1022x1024 to 1952x1952 |

Every TIFF is a single-page big-endian ImageJ file, uncompressed in one strip, in a deflated member; each zip
also holds a `.DS_Store` and `__MACOSX` sidecars, which the globs leave out. A mask has its image's file name,
height and width (all 237 pairs).

- `Training_source`: 79 uint8 grey, 87 uint16 grey (9 with a ColorMap beside MINISBLACK) and 40 uint8 palette
  files (`img_100` to `img_149`, less the ten of that run that are in the test set; all 1024x1024).
- `Prediction_source`: 31 uint16 grey (11 with a ColorMap).
- Masks: uint8 grey without a colormap, holding exactly 0 and 255.
- One colormap throughout, in the 40 palette files and beside the 20 uint16 files alike (they are the same
  acquisitions, `img_100` to `img_159`): 256 grey entries rising from 0 to 49152 (of 65535) in 193 levels, grey
  level `i * 192 // 255`. It dims the display and is not applied.

Bound as one raw and one label per zip: training `(206, 2048, 2048)`, raw `uint16` and label `uint8`; test
`(31, 1952, 1952)`, raw `uint16` and label `uint8`.

Tested:

- From zenodo.org with `harness smoke`: the example binding (canvas and dtype given) is `ok` with no warning,
  7,220,506 bytes. The same binding without `canvas` and `dtype` is `ok` with no warning too: the snippet
  measured the shapes `[206, 2048, 2048]` and `[31, 1952, 1952]` and the record's dtypes (raw `uint16`, label
  `uint8`), taking both zips whole (549,214,772 bytes, 5 min 54 s). An earlier version that measured by range
  reads, one request per member, had fetched 72 MB when it was stopped after several minutes.
- `harness crop --n 4` on the example binding made 4 crops of 4 (1 box rejected for content, 1 for overlap;
  18,754,842 bytes), two of them placed on an annotation; in `harness preview`'s overlays the mask outlines lie
  on the microtubules, and a crop at an image's edge shows the fill beside it. `harness verify` passed every
  check on them but one, `crop.json has no licence`: the issue's record block carries no licence.
- All 474 planes were read through the snippet from copies of the zips behind a local range server and compared
  with a decoding of every member that uses neither `tifffile` nor the snippet (IFD and strip read by hand):
  each plane holds its file's pixels at the stated place and 0 elsewhere, the palette files' planes hold their
  stored indices, and the planes are in the order of N. With a given canvas, `img_10.tif` (uint8 grey), then
  `img_100.tif` and `img_149.tif` (palette), then `img_10.tif` again and `img_158.tif` (uint16 with a ColorMap)
  were read by region and compared the same way.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
