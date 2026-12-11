# png-rgba-jpeg-mask-pairs-zip-krokicki-210

Reads a set of picture tiles and their binary masks from **one zip**, where a picture and its mask are two
members **paired by name**: the pictures are 8-bit RGB PNGs with or without an alpha sample, the masks grey
8-bit JPEGs that hold a binary mask. The zip is bound twice with the same params but for `read`:

- `read: image`: the pictures, one per z plane, `zcyx`, `uint8`, c = red, green, blue;
- `read: mask`: their masks, one per z plane, `zyx`, `uint8`, 0 or 1.

Both arrays hold the same pairs in the same order, because each of them works out the pairs from both
patterns. It was written for a deposit that no snippet read correctly for three reasons, each of which is a rule
here:

1. **Pairing is by name, without regard to case.** `Binary_contrast_cropped_masked_fv-z1-chip1-h-cs2_r6_c0.jpg`
   is the mask of `Contrast_Cropped_Masked_FV-Z1-Chip1-H-CS2_R6_C0.png`. Two globs sorted by name do not pair
   such files: the lower-cased names sort after all the others.
2. **A pair whose picture and mask differ in size is not a plane.** Nothing is padded, cropped or resampled.
3. **The mask is thresholded, the alpha is applied.** See *Values*.

## Params

Every array needs `read`, `images`, `masks` and `size`. None is marked required, so that the snippet's own error
says what the zip offers; nothing here needs `harness describe`.

- **URL.** One URL, the zip. A second URL or a `::member` part raises: the members are chosen by the patterns.
  The zip is read by range (its directory at open, a member's bytes when needed, deflated members included); a
  server without Range raises `NeedsFetch` and the zip is staged whole with `io.fetch`.
- **`images`**, **`masks`**: member name patterns with exactly one `*` and no other wildcard, e.g.
  `source_data/training/images/*.png` and `source_data/training/masks/Binary_*.jpg`. The `*` stays inside one
  folder (it does not match `/`). The text the `*` stands for is the pair's name: a picture and a mask are a
  pair when their names are equal without regard to case. **Without a pattern, or when one matches nothing, open
  raises and lists the zip's folders** with the number of files of each extension
  (`source_data/training/images/ (110 .png); source_data/training/masks/ (110 .jpg); ...`). A matched file
  without a partner raises and names the files, as do two files whose names differ only in case. The planes are
  the pairs in the order of the pictures' member names, as strings.
- **`size: [height, width]`**: the shape of a plane. A pair is a plane only when its picture **and** its mask
  have exactly this size; every other pair is left out of both arrays. **Without `size`, open raises with what
  it measured**: each combination of picture and mask size and how many pairs have it, e.g. `the 110 pairs are,
  as height x width: 100 with picture 1024x1024 and mask 1024x1024 (e.g. ...R10_C0); 7 with picture 1024x681
  and mask 1024x1024 (e.g. ...); ...`. A `size` that no pair has raises with the same list.
- **`leave_out`** (optional): names of pairs to leave out of both arrays, each the `*` part of the picture's
  member name (case is ignored). It is for pairs a person found unusable; the snippet does not judge a pair
  itself. A name no pair has raises and lists the pairs' names.
- **`read`**: `image` or `mask`; anything else raises naming the two.

Choosing them: bind the zip with `read` only and run `harness smoke` (the error lists the folders), add the two
patterns and run it again (the error lists the sizes), add `size`.

## Values

- **Pictures.** 8-bit RGB or RGBA PNGs; a grey, palette or 16-bit PNG raises, at open, naming the file. The
  colour samples are returned as stored, except under alpha: **the alpha must be 0 or 255 at every pixel, and a
  pixel whose alpha is 0 is given as 0 in red, green and blue**, whatever colour is stored under it. A fully
  transparent pixel is not part of the picture, and the colour stored under it is whatever the writing program
  left (in the example's 100 full-size pictures 0 at 60% of such pixels and 255 at 40%, sometimes both in one
  tile, never anything else). An alpha with any other value raises when `read` reaches the file: nothing is blended. The alpha is not
  a channel of the array.
- **0 in the picture array therefore means either a stored 0 or a transparent pixel.** In the example no shown
  pixel is below 17, so the two do not meet there; in general they can.
- **Masks.** Grey 8-bit JPEGs (one component); a colour JPEG raises at open. **A mask pixel is 1 where the grey
  value is 128 or more, else 0.** A binary mask saved as JPEG holds values near 0 and near 255 (the example: 0 to
  9 and 245 to 255, nothing between), so the midpoint separates them wherever the compression noise stays below
  half the range. The threshold is fixed, not a param. The stored greys are not returned.
- **Axes.** `zcyx` and `zyx`; z is there for one pair too, and is the order of the names, not depth.
  **dtype** `uint8`. **Voxel size:** `None`: a PNG's `pHYs` and a JPEG's JFIF density are print sizes.
- **Access.** `plane`: a file is decoded whole whatever the region; the last plane decoded is kept, so the three
  c planes of a picture cost one decode.

## Known limits

- **Open reads the header of every paired file** (a PNG's IHDR, a JPEG's frame header), because the planes are
  the pairs of one size. `io` reads in 1 MiB blocks, so this costs about the bytes of the two folders: 52.9 MB
  of the example's 391.6 MB zip, about 25 s, once per job (the blocks stay in the job's cache, and both arrays and all
  later reads use them). No pixel is decoded at open.
- Pairs left out by `size` are not readable through this snippet at all; where a small picture sits in a larger
  mask is not something the files say.
- A transparent pixel and a stored 0 are the same value in the picture array (above). The mask is not changed
  where the picture is transparent: a mask pixel can lie on a pixel the picture does not show (1.3% of the mask
  pixels of the example's planes).
- A picture that is transparent everywhere is a plane of zeros with whatever its mask holds. The snippet cannot
  know this without decoding, so it is `leave_out` that removes such pairs (16 in the example).
- JPEG masks carry compression noise at object borders: a border pixel can fall on either side of 128.
- One zip per array, pictures and masks in the same zip; no nested zips.
- RGB PNGs without alpha, an alpha that is neither 0 nor 255, stored and deflated members of both kinds, a
  server without Range and the error cases were exercised on synthetic zips only. The example's pictures are all
  RGBA, stored; its masks are deflated.

## Example

`examples/zenodo-24141816-micp-radial-flow-caco3-microfluidic.yaml`: the 110 manual training pairs of a
microfluidic calcium carbonate precipitation study, in `03_data_and_code.zip` (391.6 MB):
`source_data/training/images/<name>.png`, 8-bit RGBA, and `source_data/training/masks/Binary_<name>.jpg`, grey
JPEG, 1024x1024. 39 of the 110 masks have their `<name>` in lower case. The binding reads 84 pairs as
`(84, 3, 1024, 1024)` and `(84, 1024, 1024)`.

What the files hold (the zip was downloaded and all 220 members decoded separately with `imagecodecs`):

- Pictures: all RGBA with R = G = B at every pixel; alpha is 0 or 255 only. Every picture has transparent
  pixels: the tiles are cut from an image in which everything but the chip's channels is masked out.
- Masks: greys 0 to 9 and 245 to 255, none from 10 to 244; all 1024x1024.
- **10 pairs left out by `size`**: their pictures are 1024x681 (7), 332x1024 (2) and 332x681 (1), the tiles
  named `R17` and `C13`, while their masks are 1024x1024. The deposit's README says of them that
  "no padding, cropping or resizing has been guessed". All 10 of these pictures are transparent at every pixel.
- **16 pairs left out by `leave_out`**: 14 pictures of 1024x1024 are transparent at every pixel, yet their
  masks mark 1.6% to 15.6% of the tile; 2 more (`...Chip1-H-CS9_R14_C4`, `...Chip1-M-CS8_R14_C4`) are
  transparent at 99.92% of their pixels and every mask pixel lies under a transparent one. These masks annotate
  something their pictures do not show. Which pictures the masks were drawn on is not stated in the deposit;
  this was found by decoding and is a person's decision to review.
- In the 84 planes kept, 65.9% of the picture pixels are transparent (given as 0), 8.7% of the mask pixels are
  1, and 1.3% of those lie under a transparent pixel (at most 4.3% in one plane): the masks follow what the
  pictures show.

What was tested:

- All 100 pairs of 1024x1024 were read through the snippet from the downloaded zip, whole planes and regions,
  and compared with the separate decoding (colour where alpha is 255 and 0 elsewhere; grey above 127): no
  difference. With `leave_out` the remaining planes are the same pairs in the same order.
- From zenodo.org through the harness's `io`: `harness smoke` (ok, both shapes, 52.9 MB, 26 s; its patch is
  plane 0, the pair `...Chip1-H-CS1_R10_C0`), `harness crop --n 4` (4 crops, 1 box rejected for content and 1
  for overlap; the four label PNGs and raw PNGs equal the snippet's reading of the downloaded zip at the same
  boxes; `harness preview` draws the mask outlines on the crystals), and `harness describe --binding` (1 id on
  each of 12 label planes, where `jpeg-zip-glob` gave 15 to 17). Smoke without `size` gives the list of sizes
  quoted above, the 10 smaller pictures among them.
- Synthetic zips cover the rest (see *Known limits*).

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
