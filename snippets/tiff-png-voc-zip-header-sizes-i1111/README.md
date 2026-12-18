# tiff-png-voc-zip-header-sizes-i1111

Reads a zip of TIFF and PNG images, each with a Pascal VOC XML of its name **beside it** that states **no
`<size>`**, as arrays of one shape: one image per z plane with its channels as c, and the XML's `<object>` boxes
rasterised on the same plane.

The catalog's other VOC readers (`png-voc-zip-sizes-i483`, `tiff-jpeg-voc-zip-glob`,
`tiff-voc-zip-scaled-boxes-i447`, `jpeg-voc-zip-canvas-krokicki-28`) take a plane's grid from the XML's `<size>`
and raise where it is missing, and none reads a multi-channel TIFF. This snippet takes the grid from **the image's
own header**, which it reads for every matched image at open, and so also knows what the images are: their
heights and widths, channel counts and sample types. An array has one of each, and the binding says which files
it holds.

- **URLs.** The images, as member globs of one zip: `<zip url>::<folder>/*.tif` (`fnmatch` syntax, `*` also
  crosses `/`), one or several, or single members. They must match `.tif`, `.tiff` and `.png` members only. The
  XML of an image is the member of the same name with `.xml` in place of the extension, so an array of images
  and the array of its boxes take **the same urls**. A plain zip url, or a glob that matches nothing, raises with
  the zip's image folders as ready urls, each with its file count and how many of them have an XML.
- **Planes.** The chosen images in the order of their member names. An image without an XML raises and is named.
  An XML (or any other file) without an image is matched by no image url and is no plane: nothing shifts.
- **What an image is** (from its header, nothing is decoded at open):
  - a PNG, 8- or 16-bit, grey (1 channel) or RGB (3 channels);
  - a TIFF of grey pages, each page a channel: an ImageJ stack (`channels=N`, also with a colour map: ImageJ
    writes the colour a channel is displayed in as a TIFF colour map, and the stored values are intensities), a
    stack that tifffile describes (`{"shape": [N, height, width]}`), or any file whose pages all have one size
    and type; a single grey page is 1 channel;
  - a TIFF of one page whose samples are the channels: RGB, chunky or planar, and RGB with further samples (a
    fourth sample, which TIFF calls an extra sample, is a fourth channel);
  - samples of 8-, 16- or 32-bit integers; strips or tiles; any compression tifffile decodes (the example has
    none, LZW and deflate).
  A z or time stack (ImageJ `slices`, `frames`), pages of differing size, float samples, a colour map outside
  ImageJ, and PNGs with a palette, alpha or fewer than 8 bits raise and say what the file is.
- **`channels`, `dtype`** take the matched images of one channel count and one sample type. Each is needed only
  where the matched images differ in it.
- **`size`** says which images of that kind the array holds.
  - `size: [height, width]`: the files of that size. **Each plane is exactly its file**; nothing is added.
  - `size: canvas`: all of them. Every plane has the largest height and the largest width among them; a file
    sits unchanged at the **top left** of its plane (file pixel (y, x) is plane pixel (y, x), so a box's
    coordinates are plane coordinates) and the rest of the plane is 0, in the images and in the boxes. **This
    adds pixels the files do not hold**; see *What the fill means*.
  - Left out: all of them where they have one size, an error where they differ.
- **Images** (no `boxes`): `zcyx`, always with a c axis (1 for a grey image), in the file's sample type. c is
  the file's own order of pages or samples; which stain a channel is, the files of the example say in a TXT
  beside each image, which this snippet does not read.
- **Boxes** (`boxes` and `classes`): `zyx`, `uint16`, 0 where no box is.
  - `boxes: instance` fills each box with its 1-based `<object>` number in its file (ids restart in every
    plane); `boxes: semantic` with the 1-based position of its `<name>` in `classes`.
  - A box covers the pixels `[ymin, ymax) x [xmin, xmax)`, as in the catalog's other VOC readers.
  - A box that reaches past its image is cut to it. A box **without area** (`xmin = xmax` or `ymin = ymax`, a
    click that drew nothing) paints nothing and keeps its object number. A box that has an area and no pixel
    inside the image raises: the XML is then not on this image's grid.
  - Boxes are painted largest first (by the area the XML gives), so where two overlap the smaller one is on
    top; of two equal boxes the later one in the file. An overlapped pixel carries one value.
  - An XML with a `DOCTYPE` or entity declaration, a root other than `<annotation>`, an object without
    `<name>`, or a corner that is not a whole number raises. `<size>`, where a file has one, is not read.
- **The labels are boxes, not masks.** The array says where a box was drawn, not where a cell's outline is.
  Whether a binding may call that `instance` or `semantic` is a human's decision.
- **Access.** `plane`: a region of a plane costs fetching its file (`io.fetch` of the one zip member, which the
  harness inflates and checks), never the zip. Of a TIFF only the strips or tiles that meet the region are
  decoded; a PNG is one deflate stream and is decoded whole. The last file stays open, so its channels and
  patches cost one fetch. A plane of boxes costs no bytes (the XMLs were read at open) and only the region asked
  for is painted.
- **Voxel size:** `None`. In the example the pixel size differs from image to image (each TXT states one, and
  some TIFF headers another: the record keeps `voxel_size_nm` null), and an array has one.

## What open reads

The zip's directory, and for every matched image the start of its member (64 KiB of a TIFF, the IHDR of a PNG),
inflated from a range read of the zip; `io` keeps the zip in 1 MiB blocks, so that is one or two blocks per
image, asked for in runs where they are adjacent. A TIFF whose first IFD does not lie in those 64 KiB (LZW
files written with the IFD at the end: Zhao and Genedeva in the example), or does not tell how many pages
follow, is fetched whole instead, and the fetch serves the later read. An array of boxes reads the XML of every
matched image as well. Every array of a binding opens this way, and `io` fetches each block once for all of
them. A zip that cannot be read by range (a deflated inner zip, a server without Range) is staged whole.

A layout taken from the first IFD (ImageJ's or tifffile's page count) is checked against the whole file when a
plane is read; a file that then is something else raises.

## Choosing params

Nothing has to be measured and no other tool has to look into the files; each error lists the choices.

- **urls**: `harness list <zip url>` shows the members; or give the zip url alone and the error lists the image
  folders as urls: `'<zip>::to_zip/hcat-data/Confocal/Bird/*.tif' (35, 35 with XML), ...`.
- **`channels`, `dtype`, `size`**: give the urls alone. Where the images differ the error says what they are:
  `channels 3, dtype uint16: 1 file(s) of 1 size(s) [height, width], canvas [918, 682], sizes [918, 682] (1
  file(s), the first 012_bird_mouse_confocal.tif); channels 4, dtype uint16: 34 file(s) ...`. One array per
  kind. Few sizes: one array per size and nothing is padded. Many sizes: `canvas`, with what the fill means.
  A file whose kind is odd (see the example's Stepanyan/031) shows in that list and is left out by `channels`.
- **`boxes`**: `instance` or `semantic`, from what the record says the annotation is; without it the array is
  the images.
- **`classes`**: from the record; give `boxes` without it (or with a wrong list) and the error names every
  `<name>` in the XMLs of the matched images with its object count: `'IHC' (1116), 'OHC' (3549)`.
- An array of images and its boxes get the same urls, `channels`, `dtype` and `size`; they then hold the same
  file in the same plane.

## What the fill means (`size: canvas` only)

- The 0 beyond an image is not data, and an image may hold real 0 pixels too. The plane does not carry its
  image's extent.
- The harness draws crops anywhere on the canvas. A crop can show the right or bottom edge of an image with
  black beyond it, and its intensity stretch includes the fill. A crop wholly in the fill is constant and the
  harness's content filter drops it.
- One large image sets the canvas for all the files of its array: bind folders (or sizes) apart rather than
  one glob over everything.

## Known limits

- A TIFF of several pages is read as the channels of one 2D image. The snippet cannot tell a z stack that does
  not say so (no ImageJ `slices`) from channels; the example's files are projections.
- A file whose header misstates the image is read as its header says. The example has one:
  `Stepanyan/031_stepanyan_mouse_confocal.tif` is 1,216 pages of 1920x2 (a 1216x1920 image of 2 channels saved
  with the channels last, so every page is one image row). It shows as `channels 1216` in the error's list, the
  binding's `channels: 4` leaves it out, and bound alone its boxes raise as lying outside the image.
- An ImageJ colour map is not applied, and the display ranges and LUTs of ImageJ files are not read.
- Open reads a header per matched image, for every array: one or two 1 MiB blocks of the zip each, and one
  request each where the images lie apart. Zenodo limits requests, and `io` then waits.
- Each PNG is decoded whole; reading a z range stacks that many planes in memory.
- All urls of an array name one zip. No JPEG, no polygons; VOC fields other than `<object><name>` and
  `<bndbox>` are not read (`difficult`, `truncated`, `pose`, `<size>`, `<filename>`).
- More than 65,535 objects in one file, or classes, raise.
- The box convention is not stated in the files. In the example 28 boxes reach 1 to 4 pixels past the right or
  bottom edge (or 1 past the left) and are cut, and 413 start at 0.
- Grey PNGs, 16-bit PNGs, 32-bit and signed samples, tiled TIFFs, single-page grey TIFFs, pages without ImageJ
  or tifffile description, and the refusals were exercised on synthetic zips only.

## Example

`examples/zenodo-10476880-cochlear-hair-cells-bbox.yaml`: the HCAT cochlear hair cell set, one 4.6 GB zip
(every member deflated) with 571 TIFFs and 65 PNGs under
`to_zip/hcat-data/{Confocal,Epifluorescence}/<lab>[/<subset>]/`, each beside a one-line VOC XML (632 of the 636
without `<size>`) and a TXT; 106,294 boxes named `IHC` (24,598) and `OHC` (81,696). 9 further XMLs (Landegger/004
and eight of Stepanyan) have no image. The images are of 8 kinds (2 to 5 channels, `uint8` or `uint16`) and of
1 to 35 sizes per folder: ImageJ stacks of 2 to 5 grey pages (four folders with a colour map), tifffile stacks
of 2 pages, RGB pages of 8 and 16 bits (uncompressed, LZW, deflate, chunky and planar), RGB pages with a fourth
sample (Stepanyan) and 8-bit RGB PNGs (Liberman/Rat and Primate).

The example binds 12 of the 21 folders as 20 raws (340 images), each with an `instance` and a `semantic` label:
the three the issue names (Liberman/Rat as one raw per size, Liberman/Human, Bird) and nine small ones that
between them hold every form above. Opening an array costs a request per image header, and Zenodo limits
requests (about 8 a minute when this was tested), so the other nine folders are left to a production binding.
The whole set is 31 raws, one per folder and kind, 635 of the 636 images (all but Stepanyan/031); under
`{zip}::to_zip/hcat-data/` they are:

| urls | params | planes |
|---|---|---|
| `Confocal/Liberman/Rat/*.png` | `{size: [512, 1024]}` | 6 |
| `Confocal/Liberman/Rat/*.png` | `{size: [600, 1024]}` | 18 |
| `Confocal/Liberman/Rat/*.png` | `{size: [640, 1024]}` | 15 |
| `Confocal/Liberman/Rat/*.png` | `{size: [768, 1024]}` | 1 |
| `Confocal/Liberman/Rat/*.png` | `{size: [1024, 1024]}` | 1 |
| `Confocal/Liberman/Human/*.tif` | `{dtype: "uint8", size: "canvas"}` | 99 |
| `Confocal/Liberman/Human/*.tif` | `{dtype: "uint16", size: "canvas"}` | 41 |
| `Confocal/Bird/*.tif` | `{channels: 4}` | 34 |
| `Confocal/Bird/*.tif` | `{channels: 3}` | 1 |
| `Confocal/Ballesteros/*.tif` | `{size: "canvas"}` | 7 |
| `Confocal/Cunningham/*.tif` | `{}` | 116 |
| `Confocal/Edge/*.tif` | `{size: "canvas"}` | 5 |
| `Confocal/Genedeva/*.tif` | `{}` | 2 |
| `Confocal/Indzhykulian/whole_cochlea/*.tif` | `{size: "canvas"}` | 17 |
| `Confocal/Landegger/*.tif` | `{}` | 4 |
| `Confocal/Liberman/Primate/*.png` | `{size: "canvas"}` | 24 |
| `Confocal/Manor/Airyscan/*.tif` | `{channels: 4}` | 9 |
| `Confocal/Manor/Airyscan/*.tif` | `{channels: 3, size: "canvas"}` | 4 |
| `Confocal/Manor/Spinning Disk/*.tif` | `{}` | 1 |
| `Confocal/Ricci/*.tif` | `{channels: 3}` | 3 |
| `Confocal/Ricci/*.tif` | `{channels: 2}` | 3 |
| `Confocal/Rutherford/*.tif` | `{size: "canvas"}` | 6 |
| `Confocal/Shrestha/*.tif` | `{}` | 5 |
| `Confocal/Stepanyan/*.tif` | `{channels: 4}` | 29 |
| `Confocal/Tarchini/base/*.tif` | `{channels: 2}` | 7 |
| `Confocal/Tarchini/base/*.tif` | `{channels: 3}` | 1 |
| `Confocal/Velez/*.tif` | `{}` | 9 |
| `Confocal/Walters/*.tif` | `{}` | 40 |
| `Confocal/Zhao/*.tif` | `{}` | 89 |
| `Epifluorescence/Richardson-and-Kros/*.tif` | `{channels: 3}` | 30 |
| `Epifluorescence/Richardson-and-Kros/*.tif` | `{channels: 2, size: "canvas"}` | 8 |

Tested on all 31, from a downloaded copy of the zip read through `io`: every plane of the 93 arrays (635
images, and the `instance` and `semantic` box planes of each: 106,210 boxes) equals a separate reading of the zip
(plain `zipfile`, `tifffile.asarray` and `imagecodecs`, `ElementTree` and a separate rasterisation), whole and
on a random part of the plane read first, with the fill of a canvas checked to be 0. `harness smoke` passes on
the example binding and on the binding of all 31, and `harness crop --n 4` on the latter gave crops whose box
overlays lie on the hair cells. Over the network, by range, the snippet opened Liberman/Rat (41 headers, 22 MB:
the whole folder) and Bird (35 headers, 41 MB of the folder's 132 MB) and listed their kinds and sizes.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
