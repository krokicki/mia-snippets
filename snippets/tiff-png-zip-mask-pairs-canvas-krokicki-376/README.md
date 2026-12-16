# tiff-png-zip-mask-pairs-canvas-krokicki-376

Reads a set of colour pictures that **differ in height and width**, each with a single-channel mask file of the
same size, all members of one zip, as two arrays that pair plane for plane:

- `read: images`: one picture per z plane, R, G, B as c (`zcyx`, uint8), the raw;
- `read: masks`: the mask of each of those pictures on the same plane (`zyx`, stored values unchanged), the label.

It was written for 772 H&E pictures with tumour masks in one 17.5 GB zip of deflated members, 350x466 to
6004x8400 pixels, which no snippet could bind without one entry per file and every file fetched at open.

**This snippet adds pixels the files do not hold.** An array has one shape, so every plane is a canvas of
`params.canvas` (height, width). A file's pixels sit unchanged at the top left of its plane (file pixel (y, x) is
plane pixel (y, x)); the rest of the plane is 0. Nothing is cropped or resampled.

**The sizes come from the masks, not from the pictures.** The pictures here are TIFFs whose image file directory
(IFD) lies after the pixel data, in members the zip deflates: a deflated member is inflated from its start, so
the height and width of such a picture cost the whole member (17.5 GB for the set). Its mask states the same size
in a header at its start and deflates to almost nothing. Open therefore reads the zip's directory and the header
of the mask of every picture the glob chooses, in both forms, and no picture: about 25 MB in a few requests for
the 772 pairs. A picture whose height and width are not its mask's raises when it is read, naming both files.

## What it reads

- **URLs.** Each URL is one zip, a plain `<zip url>` (no `::member`; several are concatenated in binding order).
  The file pattern is a param, so that the URL is the zip. The zip is read by range (a server without Range has
  it staged whole); members may be stored or deflated.
- **Pictures** (`glob`). Members whose name matches, sorted by member name as strings (`_Case212.tif` before
  `_case1.tif` before `_case10.tif`; z is a stack of independent pictures, not depth). Each is a **TIFF of one
  page or a PNG, told apart by its first bytes and not by its name**: 8 bits per sample, 3 samples (RGB) or 4 (RGB
  and alpha). TIFFs are decoded by tifffile (LZW with a predictor in the example; any codec it reads), PNGs by
  imagecodecs. The array has c = R, G, B. **A fourth sample is dropped only where it is 255 in every pixel of the
  picture**; a picture with any other alpha raises at read, with the number of such pixels, and so does a grey,
  16-bit, multi-page or planar picture or a file that is neither format.
- **Masks** (`masks: [old, new]`). The mask of a picture is the member whose name is the picture's with `old`
  replaced by `new`, **compared without the extension and with letter case ignored**:
  `['_images/_case', '_masks/Mask_case']` pairs `SCCA_images/_case12.tif` with `SCCA_masks/Mask_case12.tif`, and
  also `_Case212.tif` with `Mask_case212.tif` and `_case583.png` with `Mask_case583.tif`. Every picture must
  have exactly one mask: open fails otherwise and names the pictures and the name looked for. A mask is a file of
  one channel, a single-page TIFF or a PNG; its header (a classic TIFF's first IFD, a PNG's IHDR) is read from the
  first 1024 bytes of the member, and a mask that does not state its size there is read whole. The masks of an
  array must have one dtype. Their stored values are returned (0 and 255 in the example).
- **Array.** `access` is `plane`: a region that meets a file costs that member whole (`io.fetch`, which checks the
  zip's CRC and keeps the file in the cache), a region that lies on the fill costs nothing. The last decoded file
  is kept, so the channels and patches of one plane cost one decoding. Voxel size `None`: the example's files
  carry a resolution tag of 500 per inch, a print resolution and not a calibration, and the snippet reads no
  pixel size from any file.

## Choosing params

Every choice can be made from this snippet's own errors (`harness smoke` shows them) and the zip's listing
(`harness list`).

- `read`: `images` for the raw, `masks` for the label. A label takes its raw's urls and its raw's other params
  unchanged; the two arrays then hold the same pictures in the same order.
- `glob`: the pictures, anchored at their folder (`Dataset/*_images/*`; `*` also crosses `/`, matching is
  case-sensitive). Without it, or when it matches nothing, the error lists the zip's folders, each with its
  number of files and its first file. Keep extensions and name prefixes out of it where files differ in them
  (`_case*.tif` would miss `_Case212.tif` and `_case583.png`), and pin the result with `count`.
- `masks`: from two names in the listing, a picture's and its mask's: the piece that differs, long enough to
  occur once. Without it the error states the first picture's name and the zip's folders; with one that finds no
  mask (or two) for some picture, the error names those pictures and the name looked for.
- `canvas`: bind without it once. Open then fails with the range of the heights and widths, how many pictures fit
  256x256, 512x512, ..., the tallest and the widest picture, and `canvas: [H, W]`, the smallest canvas that
  holds them all. That costs the mask headers only.
- `skip_larger`, `skip_fitting`: where the sizes spread widely, bind size classes instead of one canvas that is
  mostly fill: one array with a small canvas and `skip_larger: true`, the next with a larger canvas and
  `skip_fitting` the smaller one. Each picture is then in exactly one array. The example has three classes.
- `count`: the number of planes open reports for the array (smoke's `shapes`), once it is right.

## Known limits

- Every picture must have a mask: the snippet has no other source for a picture's size. A set without masks, or
  with masks whose size is not their picture's, is not for this snippet.
- A wrong picture is found when it is read, not at open: one with an alpha that is not opaque, of another size
  than its mask, or of another kind. Open reads no picture, so it cannot say. Of the example's 772 pictures, the
  tests decoded seven: `_case551.tif`, `_case557.tif`, `_case582.tif`, `_case583.png` and `_case710.tif` (RGBA
  with an opaque alpha), `_Case212.tif` (RGB) and the one a test crop job drew.
- A read costs the whole member of each plane it meets, 0.25 to 156 MB here, and the planes of the largest class
  are 50 megapixels.
- The canvas is filled with 0 in both arrays: black beside an H&E picture's white background. It is not data.
- Names are compared with letter case ignored, so two members that differ only in case or extension
  (`Mask_case1.tif` and `Mask_case1.png`) are two masks for one picture, which raises.
- Zips nested in another zip are not read.

## Tested on

`zenodo-18624029-oscc-primary-ln-he-masks` (`examples/`): all 772 picture and mask pairs of
`SCCA_images`/`SCCA_masks` (605) and `LN_HE_images`/`LN_HE_masks` (167), in three size classes (626, 70 and 76
planes). `harness smoke` opens the six arrays and reads the first picture and its mask for 36 MB.
