# tiff-stack-projection-png-masks-zip-i811

Grey TIFF z-stacks that are annotated by **one 2D image each**, read as their projections, and those 2D images:
members of a zip, one file per z plane of the array.

Written for `zenodo-215600-axonal-boutons-two-photon` (issue #811): 100 two-photon stacks `ImageN.tif` of 10 to 73
pages, each with one `ImageN-labels.png` of filled boxes around the axonal boutons. A stack of 25 pages and a mask
of one plane share no grid, and no catalog snippet projects a stack, so nothing could pair them.

## What it reads

Each url is `<zip url>::<member or glob>` (`fnmatch` syntax, `*` also crosses `/`; the snippet takes globs). The
files the urls match are the planes of one array, `zyx`, `(files, height, width)`. The first file, in key order,
says what the array is by its first bytes:

| first file | every file is | plane k | dtype |
|---|---|---|---|
| TIFF | a stack of grey pages, uint8 or uint16, one sample a pixel, photometric MINISBLACK: an ImageJ stack of slices (`ZYX`) or a plain multi-page file (tifffile's `IYX` / `QYX`), either byte order, compressed or not; one page is a stack of depth 1 | file k reduced over its pages by `projection` | `mean`: float32; `max`: the stack's |
| PNG | one grey image of 8 or 16 bits (colour type 0) | file k as stored | uint8 or uint16 |

- Stacks may differ in depth. Height, width and sample type are the first file's, and a file that differs (or a
  PNG among stacks) raises when it is read, naming both files.
- `mean` is the sum of the pages divided by their number, as float32 and not rounded: 25 uint16 pages give
  fractions of a grey level, and rounding would be the snippet's own quantisation. `max` keeps the dtype.
- Nothing else is done to the pixels: no normalisation, no resampling, a mask of 0/255 stays 0/255.
- A hyperstack (channels, time), an RGB or float TIFF, a palette or colour PNG raise with what the file holds.

**Order.** z counts files, ordered by a key taken from each name (`key`), digit runs comparing as numbers. With
`'Image(\d+)(?:-labels)?\.\w+'`, `Data/Test data/Image1.tif` … `Image20.tif` are planes 0–19 and
`Data/Training data/Image21.tif` … `Image100.tif` planes 20–99, and `ImageN-labels.png` gets the same plane.

**Bytes.** The members are deflated, so a file cannot be read by range: each is fetched whole with `io.fetch`,
once (1.0 to 18.7 MB a stack here as the zip holds it, 585 MB for all 100; at most 1.2 kB a mask). Open reads the zip's directory and fetches the first file for
its header; nothing else is read until `read`. `access` is `plane`. From the staged file an uncompressed stack
whose pages follow one another (ImageJ's layout) is read only under the rows and columns asked for; a compressed
or scattered one is decoded whole.

**Voxel size.** ImageJ stacks made from Prairie View acquisitions keep the microscope's OME-XML in their slice
labels. Its `PhysicalSizeY` / `PhysicalSizeX` (micrometres) are the pixel size a stack states, taken only when the
element's `SizeY` / `SizeX` are the pages' height and width. The array reports for `y` and `x` what its **first**
file states, or None. A later file that states another size raises at read; one that states none is read. z has
no size, since it counts files (the files' own z step no longer applies to a projection). TIFF resolution tags
are not read: where these files have them they are a writer's default of 72 per inch. A PNG array reports None.

## Params

| param | for | how it is chosen |
|---|---|---|
| `projection` | TIFF stacks (needed), refused for PNGs | `mean` or `max`: what the dataset's 2D annotation was drawn on, from its paper or description. Without it the error says what the first file is (pages, size, dtype) and lists the two |
| `key` | both | a regular expression over the whole base name, whose capture groups are the file's key. Give a raw and its labels the same one, holding what identifies an image and leaving out what differs (suffix, extension). Default: the base name without its extension. A name it does not fit raises with the base names; two files of one key raise with both |
| `partner` | either array | the other array's urls. Open fails unless both have the same keys, naming the files without a partner. Costs no bytes beyond the zip's directory |

None of them needs `harness describe`: a url that matches nothing raises with the zip's file counts by folder and
extension, and a missing `projection` with the first stack's layout.

## What was measured on zenodo-215600 (all 200 members read)

- 100 TIFF, all 512 × 512 uint16, depths 10–73 (25 in 6 files). Three layouts: 81 ImageJ stacks (`ZYX`,
  big-endian, uncompressed, contiguous), 11 plain multi-page files with PackBits pages and 8 uncompressed ones
  whose pages do not follow one another (both `IYX`, little-endian). Stack maxima 459–4094 (12-bit range).
- Pixel size: 56 stacks state `PhysicalSizeX = PhysicalSizeY = 0.147027` µm, 44 state none, none states another;
  the array reports y, x = 147.027 nm (Image1 states it). Their `PhysicalSizeZ` is 1, 2 or 3 µm.
- 100 PNG, all 512 × 512 grey uint8 holding exactly {0, 255}; 0.16 % to 9.8 % of a mask is 255.
- Numbers 1–20 are in `Test data`, 21–100 in `Training data`, each once; every stack has a mask of its number.
- Every plane of the three arrays (mean, max, masks), whole and on a random 256 × 256 box, equals an independent
  read (`tifffile` of the staged member, `sum / depth` as float32, `max`, `png_decode`): 0 mismatches of 600.
- The masks lie on the projection **as stored**: the mean projection's mean under the mask is 1.5 to 9.9 times
  (median 4.1) its mean outside, in all 100 images; of the 8 flips and transpositions of the mask the stored one
  scores highest in 97 images (in the other three a transposed mask happens to cover another bright structure, a
  cell body in Image56, by 2–3 % in Image18 and Image30); and each image's own mask scores higher than its
  neighbour's (N + 1) in 99 of 99. Overlays of Image1 and Image56 show each box around one bouton.

## Known limits

- **Mean or max is the binding's claim, not the files'.** Nothing in the zip says what the boxes were drawn on. A
  box marks an x/y position, so it lies on the same pixels of either projection; the choice changes what the raw
  looks like, not where the labels are. The record says the paper (doi 10.1371/journal.pone.0183309) works on
  mean intensity projections; the paper could not be opened from the job that wrote this snippet, so a reviewer
  should confirm it there.
- A projection is a reduction: the raw array is not the deposited voxels, and its dtype under `mean` (float32)
  is not the files' (uint16), which `harness smoke` reports as a warning against the record.
- A box is not repeated through the depth of a stack; a 3D reader of these stacks has no 3D label to pair with.
- One height and width per array; no canvas for sets of differing sizes.
- The pixel size of a file is checked against the first file's when it is read, not at open (that would fetch
  every stack).
- Zip members only (`<zip>::<member>`); a plain URL per file is refused with the form to write.
