# tiff-zip-glob-half-blend-disc-overlay-i1331

Reads a series of single-page TIFF files, one per slice, as one array: `zyx` (`yx` for one file), the planes in
the order of the **last number in each file name**. It was written for the Chang'E-6 regolith micro-CT deposit
(figshare 30135271), whose labels are not label maps but **viewing overlays**: 8-bit RGB pictures in which a
colour is blended at half strength with a grey copy of the image. `decode` says which of three kinds of file
the series is:

| `decode` | the files | read as |
|---|---|---|
| `grey` | a page of one integer sample: the image | the stored values, the page's dtype |
| `classes` | RGB, a pure class colour at half strength over the grey | `uint8` class ids |
| `instances` | RGB, one colour of a small palette per object at half strength over the grey | `uint32` ids of connected regions, per plane |

The blend is `floor((grey + colour) / 2)` per sample, so the grey under the colour is lost by half but the
colour is not: what a sample is raised by over the lowest of the three says which colour was blended in,
whatever the grey. No other snippet decodes a blend: `tiff-zip-glob-painted-classes-krokicki-239` wants exact
painted colours and `tiff-zip-staged-glob-hue-classes-krokicki-223` raises on one.

## What the three decodes do

**`grey`.** The page as stored. With `box` it is the part of every plane that the overlays cover.

**`classes`.** With `a` the lowest sample of a pixel, a pure colour (each sample 0 or 255) raises its samples
by 127 over an even grey and by 128 over an odd one, the others by 0: blue is `(a, a, a + 127)` or
`(a, a, a + 128)`, yellow `(a + 127, a + 127, a)` or `(a + 128, a + 128, a)`. The match is exact, no tolerance:
on the 8 slices measured (1, 250, 499, 500, 501, 505, 750, 1000) every pixel inside the labelled circle is one
of the six raises of blue, red and yellow. The id is the place of the colour in `classes`. A pixel is **0**
where

- it is grey (`r = g = b`): nothing is blended in;
- it is exactly a class colour over grey 0 (`(127, 0, 0)`, `(0, 0, 127)`, `(127, 127, 0)`): the image is masked
  to 0 there, and a class the segmentation gave to no image is not an annotation. In this deposit that is
  `(127, 0, 0)` on the same 924,829 pixels of every measured slice, all of them 1041 px or more from the
  centre of the page (on slice 505, 15 of them, in column 0, are blue or yellow over grey 0 instead);
- it lies outside the circle inscribed in the page (centre `((H - 1) / 2, (W - 1) / 2)`, radius
  `min(H, W) / 2 + 1`, so 1043 px here). The corners hold only the masked background and a burned-in scale
  bar with its text (rows 1986-2043, columns 1540-2043, the same pixels on every slice), whose antialiased
  edges over the red background are red-tinted greys; 13 of them per slice are exactly a red raise and would
  read as a class.

Any other pixel inside the circle raises, counting what the plane's pixels are raised by. A class is never
guessed.

**`instances`.** A pixel is 0 where it is grey (black outside the disc, the scale bar and every pixel that
is not an object included). A coloured pixel has the sample differences `(r - g, b - g)` of its palette
colour, one pair over an even grey and one over an odd grey, at most 1 apart. The deposit's palette has **63
colours** on every measured slice (103 difference pairs in 63 groups of one or two; two groups are never
nearer than 4), shared by the 6,000 to 8,300 regions of a slice, so **a colour is not an id**. The id is
therefore the 4-connected region of one palette colour within the plane, numbered from 1 in the order of each
region's first pixel (rows, then columns) and offset by the plane: plane `k` has ids `k * 65536 + 1, 2, ...`,
so no two planes share an id. What that does and does not give:

- **2D regions, not 3D objects.** The deposit colours a particle the same on neighbouring slices (its ids are
  3D), but a colour does not identify it, so regions are not followed through z: a particle is a new id on
  every plane, and a particle that a plane cuts into two pieces is two ids.
- **Touching particles of one colour are one region.** Particles do touch without a grey pixel between them:
  3,200 to 5,600 pairs of touching regions of different colours per measured slice. Were colours given at
  random, about one such pair in 62 would share a colour and be read as one region: some 50 to 90 of a
  slice's regions, about 1%. This cannot be measured from the overlays.
- Ids cover particle interiors only: on the measured slices every coloured pixel but 210 at most per slice is
  class 1 of the semantic overlay, and edges and pores are 0. 3 to 8% of the regions are a single pixel.
- A plane whose difference pairs chain three or more within 1 of each other (two palette colours that cannot
  be told apart), or with more than 4096 pairs (not a palette), raises.

## Params

- **URLs.** A plain file, a zip member `<zip url>::<member>`, a zip member glob `<zip url>::<pattern>` or a
  glob over an HTTP directory index `<dir url>/::<pattern>` (`fnmatch` syntax; `*` also crosses `/`). A glob is
  expanded with `io.expand`, without macOS sidecars. **Order:** the files of all URLs together are sorted by
  the last run of digits in each name (`CE6_Raw_Slice_00500.tif` is 500), which is the slice number here; a
  name without a number, or a number that two names have, raises. **How to choose them:** bind a glob; when it
  matches nothing the error lists what the zip holds, per folder the number of files and the first six names.
- **`decode`**: `grey`, `classes` or `instances`. A grey page needs none. **How to choose it:** bind without
  it; an RGB page raises and names the two overlay decodes. Which of the two a zip is, the deposit's file
  names and description say (`Semantic_Segmentation_label_overlay`, `Instance_Segmentation_label_overlay`).
- **`classes`** (needed with `decode: classes`): the pure colour `[r, g, b]` of class id 1, 2, ... in turn,
  each sample 0 or 255, e.g. `[[0, 0, 255], [255, 0, 0], [255, 255, 0]]`. **How to choose it:** bind without
  it. `open_array` raises and counts, on 3 planes spread through the stack, what the samples are raised by and
  which pure colour that is (`raised by (0, 0, 128) over the lowest sample, a half-strength blend of
  [0, 0, 255]: 878773 pixels`). Which colour is which class is not in the files: take it from the deposit's
  documents and give it as the reason.
- **`box`**: `[y0, x0, height, width]`, the rows and columns of every plane to present. It puts an image on
  the grid of overlays that are a crop of it. **How to choose it:** the files do not state it; it is measured
  (below) and the measurement is the reason. A box outside the planes raises with their size.
- **`pair_urls`**: the urls of the array this one pairs with. Both are resolved (no file is opened) and must
  give the same slice numbers plane for plane, or `open_array` raises with the numbers on one side only.

## The placement in this deposit

The overlays are 2084 x 2084, the raw slices 2516 x 2516. Overlay pixel `(y, x)` is raw pixel
`(y + 220, x + 238)`, a 1:1 crop that is **not centred**: the normalised cross-correlation of the overlay's
grey (recovered exactly from the semantic overlay as twice the lowest sample, plus 1 where the raise is 128)
with the raw, over all 433 x 433 integer offsets, peaks there on slices 1, 250, 500, 750 and 1000 (0.83 to
0.96), and each of nine 380 x 380 blocks spread over the plane has its best offset there on each of those
slices (45 of 45, 0.79 to 0.99), so there is no scale or rotation. A centred crop, offset (216, 216),
correlates below 0.5. The correlation is below 1 because the overlay's grey is a filtered 8-bit copy,
not a function of the raw pixel. The raw is itself masked to 0 outside a circle of radius 1258 px.

## Access and cost

`access` is `plane`: a file is one plane. A stored member is read by range; the members of this deposit are
deflated (the TIFFs inside are uncompressed), so a plane is one member staged whole with `io.fetch`: about
8.9 MB for a raw slice, 3 to 3.5 MB for an overlay. Opening an array reads the zip's directory and the first
file's header. The plane decoded last is kept, so the crops of one plane decode it once (0.2 to 0.4 s).

## Limits

- `voxel_size_nm` is `None`: the raw headers have `XResolution 0/1` and the overlays `1/1` without a unit.
- Single-page files only; palette TIFFs, float pages and RGB pages that are not 8-bit raise.
- `classes` reads pure colours (samples 0 or 255) at half strength only, and assumes the labelled region is
  the circle inscribed in the page; an overlay labelled into its corners would lose them.
- A class colour over an image pixel that is really 0 inside the disc cannot be told from the masked
  background and reads as 0; no such pixel was found nearer the centre than 1041 px on the measured slices.
- Instance ids are regions of one plane (see above), and at most 65,535 per plane.
