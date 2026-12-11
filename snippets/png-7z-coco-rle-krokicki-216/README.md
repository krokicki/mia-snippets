# png-7z-coco-rle-krokicki-216

Reads **one image that is a PNG member of a 7z archive**, and **the instance masks a COCO JSON file holds for
that image**, where the COCO file is a file of its own (not beside the images) and its segmentations are
**run-length masks** (RLE). One array is one image, so images of differing size need no canvas and no stacking:
a dataset is bound with one raw and one label per image, both carrying the same `image`.

It exists because `jpeg-png-7z-glob-krokicki-11` gives a palette PNG only as indices it says nothing about, and
stacks members of one shape only, and because `coco-url-polygons-krokicki-30` and `coco-json-polygons` refuse
RLE segmentations.

## What it reads

The array has one url, and the file behind it says which of the two it is (its first bytes, not its name):

| the url is | the array is | params |
|---|---|---|
| a 7z archive | the PNG member `image` names | `image`, `palette` |
| anything else, parsed as COCO JSON | the masks of the `images` entry `image` names | `image`, `category` |

A `<url>::<member>` url is refused: that form is a zip member's address.

### The image

- **The 7z container** is parsed here, over the standard library's `lzma` (no `py7zr`), as
  `jpeg-png-7z-glob-krokicki-11` parses it: signature header, header (plain or packed), folders, the streams
  packed in each folder with their sizes and CRC32s, file names. Directories and empty files are not members.
  A folder is unpacked when it has one coder, **Copy, LZMA or LZMA2**; the image's folder being anything else
  (a BCJ or Delta filter chain, PPMd, BZip2, Deflate, AES) raises at open with the codec ids. The member read is
  checked against the archive's CRC32.
- **The member** is the one whose whole name is `image`, or else the one whose last path step is the last path
  step of `image` (`24.png` finds `test_png/24.png`). The file must be a PNG by its first bytes.
- **Palette PNG** (colour type 3; 1, 2, 4 or 8 bit). `palette` is required and says which value a pixel gets:
  - `rgb`: the palette colour of its index, `cyx` with `c` = R, G, B, as libpng expands it.
  - `intensity`: its stored index, `yx`. It is taken **only where the palette is a ramp over the index**: one
    entry for every index the bit depth allows, and each of R, G, B either equal to the index in every entry or
    0 in every entry, e.g. entry i = (i, 0, i). Such a file is a one-channel image shown in a colour, and the
    index is its intensity. Any other palette raises, and the decoded pixels are checked against the ramp again.

  Transparent palette entries (a `tRNS` value below 255) raise.
- **Grey PNG** (8 or 16 bit): `yx`. **RGB PNG** (8 or 16 bit): `cyx`. `palette` is refused for both.
- dtype `uint8`, or `uint16` for 16 bit files. `access` is `plane`. Voxel size `None` (`pHYs` is a print size).

### The masks

- **The file** is parsed whole with `json`, once per process. It needs the `images` and `annotations` lists of a
  COCO file.
- **The image** is the `images` entry whose `file_name` is `image`, or else whose last path step is that of
  `image`. The plane is the `height` x `width` the entry states. **No image is read**: that the plane is the
  image's size is the harness's check of a label against its raw.
- **Its annotations** are those whose `image_id` is the entry's `id`, in file order. Each segmentation is one of
  - a compressed run-length mask `{"size": [h, w], "counts": "<string>"}`, the string decoded as pycocotools
    decodes it (`rleFrString`): 5 bits a character, sign and continuation bits, and from the fourth number on a
    difference to the number two before;
  - an uncompressed one, `counts` being a list of whole numbers;
  - polygon rings `[[x0, y0, x1, y1, ...], ...]`, drawn as pycocotools draws them (`rleFrPoly`: the outline
    traced on a grid five times finer, each column filled between its crossings), several rings joined.

  Run lengths are of zeros and ones in turn, zeros first, **down the columns** (column-major). `size` must be
  the entry's height and width, and the lengths must add up to height x width; either failing raises. The kinds
  may be mixed in one file.
- **Values.** `yx`, `uint16`. A pixel holds the 1-based number of its annotation among the image's annotations
  (of `category`, where given) in file order; 0 is background. Ids restart in every image.
- **Overlapping masks.** A plane holds one id per pixel. Where masks overlap, **the one covering fewer pixels is
  on top, of equals the later in the file** (the rule of `coco-url-polygons-krokicki-30`). A mask that lies
  wholly under masks no larger than itself, an exact copy of another for one, has no pixel in the plane, and its
  number is then missing from the ids.
- An annotation with `iscrowd` set raises: a crowd mask is not one instance. `bbox` and `area` are not used.
- `access` is `plane`. Voxel size `None`.

## Choosing params

Every choice can be made from this snippet's own errors (`harness smoke` shows them).

- `image`: bind without it once. For an archive the error lists the members with bytes; for a COCO file it
  lists the entries, each with its height x width and its number of annotations
  (`24.png (1276x1351, 261 annotations), ...`). Bind an image and its masks with the same value. An image that
  one side lacks cannot be bound as a pair; say so in the binding.
- `palette`: bind a palette PNG without it once. The error says what the palette is, e.g. `a palette PNG (256
  colours, a ramp over the index: entry i is (i, 0, i) as (R, G, B))`, or `not a ramp over the index: the first
  are (...)`. For a ramp, `intensity` is the image's one channel, and `rgb` is the same values as coloured
  copies (empty planes for the samples the ramp leaves 0). For any other palette only `rgb` fits.
- `category`: only where the error asks for it (an image with annotations of several categories), from the
  names, ids and counts it lists. One label array per category.

## What it costs

No member of a 7z folder can be had by range, and a solid archive is one folder. `open_array` stages the
archive whole with `io.fetch` (once per job) and unpacks the image's folder, which is kept for the process, so
the arrays of one archive unpack it once (folders of 1 GiB at most together; a longer folder is unpacked
forward to the member at each open, and only the member kept). Open reads the PNG's header and palette and
decodes nothing. `read` decodes the PNG whole, or draws all of the image's masks, and keeps the last image and
the last mask plane of the process, so the patches of one image cost one decoding.

## Known limits

- One image per array. A set of many images is as many binding entries, and nothing is stacked.
- PNG members only: a TIFF or JPEG member raises with its first bytes. No PNG with an alpha channel (colour
  types 4 and 6), no grey PNG under 8 bit, no `tRNS` transparency.
- One archive in one file: no multi-volume archives, no header that keeps folders or names in an external
  stream, no encrypted header. liblzma takes LZMA streams with `lc + lp <= 4` only.
- The whole archive is fetched before anything is read, and the COCO file is held parsed in memory (a file of
  hundreds of MB takes several times its size).
- Overlapping masks are flattened by the one rule above. Masks that overlap, as the example's do, lose the
  shared pixels of the larger one; a format with one mask per instance would keep them, and the binding format
  has none.
- A `file_name` that several `images` entries share raises; so does a member name that is there twice.
- Instance ids only: no class ids, no crowd masks. More than 65535 annotations in one image raise.
- The polygon drawing and the string decoding were checked against a line-by-line transcription of
  pycocotools' C code (`maskApi.c`), not against the library itself, which the test environment does not hold;
  the run-length masks were also checked against the files' own `area` (below). A ring with a point given twice
  in a row is drawn as if it were given once (the C code divides by zero there and does not use the result).
- Grey and RGB PNGs, 16 bit files, 1 to 4 bit palettes, palettes that are not ramps, uncompressed `counts`,
  several rings, `category`, Copy and LZMA folders and the error paths were exercised on synthetic input only;
  the example's files are 8 bit ramp-palette PNGs in solid LZMA2 archives with compressed RLE and 53 one-ring
  polygons.

## Example

`examples/zenodo-18596465-fusionx-cell-fusion-cellx.yaml`: Zenodo 18596465, the FusionX CellX training set:
fluorescence images of fusing cells with one instance mask per cell, as `train_png.7z` + `train_png.json` and
`test_png.7z` + `test_png.json` (31.5 MB together). Measured on all four files:

- **The archives** are solid: one LZMA2 folder each (5,797,634 and 25,053,833 bytes unpacked), header packed.
  `test_png.7z` holds `test_png/<n>.png` for n = 2, 7, 24, 36, 46, 48, 50 and `test_png/57.tif`;
  `train_png.7z` holds 51 `train_png/<n>.png` and `train_png/Thumbs.db`. All CRC32s pass.
- **The PNGs** (58) are 8 bit palette PNGs, 188 to 2760 pixels high and 243 to 1830 wide, no two of one size.
  Every palette is the same 256 entries (i, 0, i): a magenta ramp. So each file is a one-channel image, and
  `palette: rgb` gives R = B = the index and G = 0 in every pixel (all 58 decoded and compared with a separate
  decoding of indices and colours). The example binds `palette: intensity`; the issue asked for the colours,
  which `rgb` gives, and a human should say which is wanted.
- **The COCO files** list 8 and 52 images, 770 and 5,129 annotations, one category `Cells` (id 1), `iscrowd` 0
  throughout. 5,846 segmentations are compressed RLE and 53, all of train `10.png`, are one-ring polygons. Every
  RLE mask decodes to exactly its annotation's `area` in pixels; its `bbox` is the mask's own box for 5,243, one
  pixel off for 594 and more for 9 (the stored box is the larger in the three looked at). Every plane the snippet draws equals a
  separate drawing of the same annotations.
- **Images and entries do not match one to one.** `9.png` is an entry of both COCO files (338x346, the same 48
  annotations) and a member of neither archive. `36.png` is an entry of both (the same 116 annotations) and a
  member of `test_png.7z` only. `train_png/57.png` and `test_png/57.tif` hold the same 2022x1830 pixels and no
  COCO file has an entry for them. The binding holds the 57 images that have a PNG and an entry in the same
  split: 7 of test (722 annotations) and 50 of train (4,965).
- **The masks overlap.** Over all entries 7% of the labelled pixels lie in more than one mask (up to 7), half of
  the masks share 18% or more of their pixels with another, and 81 masks are exact copies of another mask of
  their image. In the 57 bound planes 5,605 of the 5,687 annotations keep at least one pixel and 82 keep none;
  61% of the pixels are labelled.

`harness smoke` passes on the binding, opened from `zenodo.org` (57 raws and 57 labels, each label the shape of
its raw, 31,522,849 bytes fetched, the record's dtype `unknown` its only warnings). `harness crop --n 4` made 4
of 4 crops with each of two seeds, and the overlays show the mask outlines on the cell membranes. The example
binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit that adds
it); a binding written by the worker names a commit that contains the snippet.
