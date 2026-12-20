# qptiff-channels-canvas-range-glob-i1370

Reads a set of PerkinElmer/Akoya QPTIFF files that **differ in height and width**, one file per field of view,
chosen by glob over an HTTP directory index, as one array: one file per z plane on a canvas, the file's
full-resolution channel pages as channels (`zcyx`). It was written for 778 inForm component files of tissue
microarray cores (173.6 GB, 100 to 260 MB each, three sizes mixed under one naming scheme) whose masks are read
by `tiff-zip-channel-canvas-glob-i479`. Of the readers that existed, `tiff-channels-glob` reads these files but
needs one shape per array, and `tiff-zip-channel-canvas-glob-i479` has the canvas but refuses a file of two
tifffile series and fetches a file whole.

**This snippet adds pixels the files do not hold.** An array has one shape, so every plane is `canvas` (height,
width). A file's pixels sit unchanged in the centre of its plane, at row `(height - h) // 2` and column
`(width - w) // 2`; the rest of the plane is 0. Nothing is cropped, resampled or rescaled. That is where
`tiff-zip-channel-canvas-glob-i479` places a file, so masks read by it on the same canvas lie on their image.

## What it reads

- **URLs.** Each url is a plain file url or `<dir url>/::<glob>` over an HTTP directory index, which the harness
  expands (`io.expand`). This snippet takes globs. Every file is one z plane. A glob that matches nothing, a
  file named twice and a zip member raise: files are read by range, and zip members are not.
- **Files.** A QPTIFF says what each page is in the page's ImageDescription, an XML document
  `PerkinElmer-QPI-ImageDescription` with an `ImageType`. The file starts with its `FullResolution` pages, one
  per channel, each with the channel's `Name`; they are the channels, in page order. What follows them is read
  past: the RGB `Thumbnail`, the `ReducedResolution` pages (one per channel, in the larger files of the
  example), and any macro or label page. The channel pages must be grey (one sample per pixel, MINISBLACK) and
  of one size and type; integer and float samples, either byte order, strips or tiles, any compression that
  tifffile decodes with imagecodecs. A TIFF without a QPI description, a QPTIFF whose first page is not
  FullResolution, and a brightfield QPTIFF (an RGB FullResolution page) raise, saying what the file is.
- **Both layouts in one set.** The example's 2008x2008 files keep a page in LZW strips of 16 rows, its
  2216x2216 and 2416x2416 files in LZW tiles of 512x512; a file's layout is its own and is read as it is.
- **One kind per array.** Every file must have the first file's channel names in its order, its dtype and its
  pixel size (within 0.1%). A file that differs raises when it is read and lists both files' channels.
- **Array.** `zcyx`, the files' dtype. `voxel_size_nm` is `{y, x}` from the first file's Y/XResolution and
  ResolutionUnit, which a QPTIFF defines as the scanner's pixels per unit (496.467 nm in the example); z is a
  stack of independent images and has no size. `access` is `chunk` where the first file's pages are stored in
  several strips or tiles, `plane` where each page is one strip.
- **No scales.** The ReducedResolution pages are not offered as `scales`: not every file has them (the
  example's 58 smallest have none), and a canvas offset that is odd has no place on a half-resolution grid.

## What open and read cost

The harness reads by range in blocks of 1 MiB, so a header costs one block where the IFDs lie together at the
start of the file, as inForm writes them (the last IFD of each of the example's files lies below 128 KiB).

- **Open, with `canvas`:** the directory index and the header of the first file: about 1.3 MB and 1 s for the
  example's 778 files.
- **Open, without `canvas`:** the header of every file, asked for side by side: 816 MB and 138 s for the 778
  files.
- **Read:** a plane not seen before costs its header, which says where the file lies on the canvas and is
  checked against the canvas and the first file. A region that lies entirely on the fill then returns 0 without
  reading a pixel. Otherwise the strips or tiles of the channels asked for that meet the region's rows and
  columns are asked for in one `io.read_many` and decoded; a strip or tile is decoded whole, as LZW makes it.
  In the example a 256x256 box of one channel cost 17.8 MB of a 141.9 MB strip file (17 strips, which lie
  between the other channels' strips, a block each) and 7.3 and 8.4 MB of a 213.9 and a 263.2 MB tiled file; a
  box of all ten channels 41 to 63 MB; a whole plane of all channels the strip file nearly whole and 174 and
  213 MB of the tiled ones (all but their reduced pages). The headers of the last four files stay open.

## Choosing params

Every choice can be made from this snippet's own errors (`harness smoke` shows them) and the directory's listing
(`harness list`).

- **urls and `suffix`:** one glob for the array, e.g. `<dir url>/::*_component_data.tif` with
  `suffix: _component_data.tif`. `suffix` is what follows the image's name; planes are ordered by the name
  without it, which is the order `tiff-zip-channel-canvas-glob-i479` gives the masks with their own suffix.
  That the two folders hold the same names is not checked here (the raw and its masks lie in different folders
  with different endings): compare the listings, as the example's binding did. The harness checks that the
  arrays have the same number of planes.
- **`canvas`:** `[height, width]` that holds the largest file, the same for a raw and its labels. Open the array
  once without `canvas` and take y and x of the shape `harness smoke` reports; where the masks have their
  images' sizes and are small files, measuring them with their reader costs less. A canvas that is too small
  raises when a larger file is read, naming the file and its size.
- **Channels** are not chosen: all of them are read, the array's c is the page order, and a file whose names
  are not the first file's raises with both lists. The example's are listed below.

## Known limits

- With `canvas`, a file that does not fit, or is of another kind, is found when it is read, not at open. Bind
  the canvas as measured, not as guessed.
- The fill is 0 and cannot be told from data by its value (component images are 0 where there is no signal).
  The harness draws crops anywhere on a plane; its content filter drops a crop on the fill.
- No file is taken whole: a host without range requests, and a zip member, raise. QPTIFFs of one shape in a zip
  are read by `tiff-channels-glob`.
- Whole-slide QPTIFFs (a pyramid per channel, gigabytes a plane) were not tried and are not what this is for:
  no scale is offered.
- A QPTIFF written with its IFDs between the pages' data costs a block per page for its header.
- LZW strips and tiles, float32, little-endian files with the IFDs at the start are the example's. Uncompressed
  and big-endian files, uint16 samples, one strip per page, files of two channel counts, name orders, types
  and pixel sizes, a harness without `read_many` and the error paths were exercised on synthetic QPTIFFs only
  (6 test cases over the harness's range server, not part of this directory).

## Example

`examples/s-biad4129-nmibc-nerve-vessel-multiplex-if.yaml`: BioImage Archive S-BIAD4129,
`Files/unmixed_multicomponent_images/` with 778 `<core>_component_data.tif` and
`Files/segmentation_masks/{nerve,vessel}_analysis/` with 778 `<core>_binary_seg_maps.tif` each. The raw is read
by this snippet, the two labels (page 1 of each mask file, the object ids) by `tiff-zip-channel-canvas-glob-i479`,
all three on the canvas 2416x2416.

Read from the header of all 778 component files (this snippet opened without `canvas`, then each header again):

| files | size | layout | pages in the file |
|---|---|---|---|
| 58 | 2008x2008 | LZW strips of 16 rows | 10 FullResolution, 1 Thumbnail |
| 130 | 2216x2216 | LZW tiles of 512x512 | 10 FullResolution, 1 Thumbnail, 10 ReducedResolution |
| 590 | 2416x2416 | LZW tiles of 512x512 | 10 FullResolution, 1 Thumbnail, 10 ReducedResolution |

All are float32 with the channels `PGP9.5 (Opal 480)`, `CD31 (Opal 520)`, `VACHT (Opal 540)`,
`VGLUT1 (Opal 570)`, `TH (Opal 620)`, `SYP (Opal 650)`, `SP (Opal 690)`, `panCK (Opal 780)`, `DAPI`,
`Autofluorescence` in that order, and pixels of 496.467 nm. TMA01 holds 58 files of 2008 and 17 of 2416, TMA02
is 2216 throughout and the other five TMAs are 2416, so no glob splits the names by shape; the fill is 5% of
the array.

Tested from `ftp.ebi.ac.uk`:

- `harness smoke` on the binding: ok, no warnings, shapes (778, 10, 2416, 2416) and twice (778, 2416, 2416),
  5,775,281 bytes fetched, in 5 s and, when the host dropped requests, in 2 min 20 s.
- Pixels against tifffile: for `NMIBC_TMA01_Core_11_A_7210_47634` (2008, strips, plane 0),
  `NMIBC_TMA05_Core_17_J_18929_54778` (2416, tiles, plane 389) and `NMIBC_TMA02_Core_10_F_13470_43958` (2216,
  tiles, plane 77), in that order through one opened array, the whole plane of all ten channels equals
  `tifffile`'s `series[0]` of the file fetched whole, placed at (204, 204), (0, 0) and (100, 100); so do a
  256x256 box of one and of all channels and 15 regions each with steps, a reversed x, single rows and boxes
  across the edge of the file.
- The three folders, file by file: the three listings hold the same 778 names in the same order once sorted
  without their suffixes, and every mask of both folders (2 pages of uint32) has its image's height and width.
- Raw against labels, through both snippets as bound, on planes 0, 77 and 389: the mean of CD31 inside the
  vessel objects (5.9, 2.8, 2.9; 0.1 to 0.3 outside) is highest with the label unshifted among shifts of up to 8
  pixels, and so is the mean of PGP9.5 inside the nerve objects on plane 77 (3.0 against 0.1 outside).
- `harness describe --binding`: ok, no warnings; the raw's channel percentiles on plane 389 and the labels'
  ids on 5 planes each (median 1 component per nerve id, 1 to 2 per vessel id).
- `harness crop --n 4` (seed 1): 4 of 4 crops (planes 45, 518, 88 and 698), 1 draw rejected for content, no
  warnings, 41.5 MB fetched in 17 s; in the preview the vessel outlines lie on the CD31 signal.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
