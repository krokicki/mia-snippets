# tiff-png-zip-label-crop-pairs-i919

Reads **pairs of a grey TIFF image and the PNG label map drawn on a crop of it**, both members of one zip, as
arrays of one pair per z plane (`zyx`, `uint8`). The label map covers the image's first rows and columns:
**label pixel (y, x) is image pixel (y, x)**, and the rows and columns the image has beyond its label map (an
SEM's info bar and a cut strip below, a strip at the right) have no label.

- **`read: raw`** gives each image cut to its label map's height and width from the top-left corner: the
  image's pixels as stored, without the part no label covers.
- **`read: label`** gives the label maps with the values they store.

Nothing is added to a file, nothing is resampled, and no image is placed on a canvas. Written because the
snippets that read a TIFF image and a PNG mask from a zip centre each file on a plane, which shifts such a
label map against its image (29 to 68 rows in the example) and labels the padding 0.

- **URL.** One plain zip URL (no `::`), the same for the raw and the label array. Two urls, or a member url,
  raise.
- **`raw`, `label`**: `fnmatch` patterns over the zip's member names (`*` also crosses `/`) for the images and
  for the label maps; both arrays take both. Left out, or matching nothing, open raises with the zip's folders
  and their file counts by extension (folders that differ only in numbers are one line, each number written
  `#`). A member both patterns match raises.
- **`key`**: a regular expression matched against the whole base name of every image and every label map; a
  file's key is what its capture groups hold. An image and a label map of the same key are a pair. Without it
  the key is the base name without its extension. **Every image needs exactly one label map and every label
  map its image**: otherwise open raises with the number of files left over on each side and up to 12 of them
  with their keys, from which the expression is corrected. Two files of one kind with the same key raise, and
  so does a name the expression does not match.
- **`size: [height, width]`**: an array has one shape, and the label maps of a set may differ in size. The
  array holds the pairs whose label map has exactly this size, each plane exactly that label map (or the same
  pixels of its image). Left out where the sizes differ, or naming a size no label map has, open raises with
  every size (up to 40), its number of pairs and its first label map, the most frequent first. Bind one raw
  and one label array per size; the counts add up to the number of pairs. Left out where all label maps have
  one size, the array is all pairs.
- **`values`** (needed with `read: label`, refused with `read: raw`): every value the label maps store. Values
  are returned as stored. A label map that holds a value outside the list, or a pixel whose three samples
  differ, raises at read with that file's values and pixel counts. **`values: []` makes open decode every
  paired label map**, whatever its size, and raise with each value, the number of files that hold it (the
  files are named where they are one or two), its pixel count and share, the files that hold coloured pixels,
  and the values that more than half of the files hold. Which class a value is the files do not say.
- **`omit`**: `fnmatch` patterns over the whole member names; every member one matches is left out before the
  globs are applied, so a pattern over what an image's and its label map's names share leaves the pair out.
  For a pair whose label map is not a clean one (it holds values that are no class, or colours). A pattern
  that matches nothing raises. Both arrays take the same list.
- **`staged: true`** takes the zip whole with one `io.fetch` at open; every file then comes from the local
  copy. By default each file is fetched as its own zip member, one request per file: every paired label map at
  open (its header gives the size; a deflated member has no shorter read than the whole member, and a label
  map is small), an image when `read` reaches its plane. It changes no pixel.
- **Files.** An image is a TIFF of one page of 8-bit grey samples (photometric MINISBLACK; any compression
  `tifffile` reads); anything else raises at read and says what the file holds. A label map is an 8-bit PNG
  without transparency: grey, or RGB whose three samples are equal at every pixel (a grey map saved as RGB,
  read as that value). Palette, alpha and 16-bit PNGs raise at open.
- **Order.** Planes are in the order of the images' member names (as strings). A raw and its label bound with
  the same `raw`, `label`, `key`, `size`, `omit` hold the same pairs in the same order.
- **Axes** `zyx`, z being a stack of independent pairs, there for one pair too. **dtype** `uint8` for both.
  **Voxel size** `None`: none is read from the files, and one array may mix magnifications.
- **Access** `plane`: a file is fetched and decoded whole whatever the region; the last plane is kept.

## Choosing params

Nothing here needs `harness describe`; the snippet's own errors say what the zip offers.

1. Bind the zip's url with `read: raw` and run `harness smoke`: the error lists the zip's folders. Choose `raw`
   and `label` from it, anchored at their folders and ending with the extension.
2. Smoke again: where names differ between the two folders the error lists the files left over with their
   keys. Write `key` so that both names give the same groups.
3. Add a label array with `values: []`: the error lists what the label maps store and names the files that
   hold rare values or colours. Give the classes' values as `values`; leave a file that is not a clean label
   map out with `omit` (and say so in `reasons`), then run it again to see that only the classes remain.
4. Smoke the raw array without `size`: where the label maps differ in size the error lists the sizes. Bind
   one raw and one label array per size.

## Known limits

- The label map is taken to lie at the image's top left. The snippet cannot check that (it would have to
  compare pictures); it only raises, at read, when an image is smaller than its label map. Check the offset on
  the data before binding, as was done for the example.
- A set with many label map sizes needs as many arrays (21 in the example, 14 of them of one pair).
- Open fetches every paired label map (one request each, unless `staged`), and each array of a binding opens
  the same files again, from the job's cache. Images are not looked at when an array is opened: an image that
  is not a single-page 8-bit grey TIFF, or is smaller than its label map, raises when `read` reaches it.
- With `size`, z counts the pairs of that size in name order; which file a plane is follows from the names
  and the sizes only.
- A pair is left out as a whole (`omit`); the snippet does not repair a label map.
- One zip at a plain URL; no nested zips. Stored (uncompressed) members, compressed TIFFs, `staged` and the
  errors for files of other kinds were exercised on synthetic zips only.

## Example

`examples/drp-259-nankai-mudrock-sem-pores.yaml`: "Mudrock images from Nankai Trough" (Digital Rocks Portal
259), one zip of 236,129,366 bytes with 49 SEM images (`<depth>/<name>.tif`, deflated; 25 of 1886x2048 and 24
of 943x1024, uncompressed single-page uint8) and, one folder down, 49 label maps `*siltpores.png` and 49
overlay pictures `*newSeg*.png`. 21 raw and 21 label arrays, one per label map size, hold 48 pairs:
`[813, 1024]` 13, `[1762, 2043]` 7, `[1764, 2043]` 4, `[885, 1021]` and `[1756, 2048]` 3 each, `[1768, 2043]`
and `[1770, 2043]` 2 each, and 14 sizes of one pair.

What the files hold, from a decoding of all of them that does not use this snippet (`zipfile`, `tifffile`,
`imagecodecs` on the downloaded zip):

- **Top left, all 49 pairs.** Each overlay picture is its image with the pores painted over. Wherever an
  overlay is unpainted it equals its image pixel for pixel at offset (0, 0) (at the centred offset 2 to 7 % of
  the pixels agree). For the 33 pairs whose overlay has the label map's size that fixes the label map's place.
  For the other 16 (label map 813 or 1756 rows, overlay 880 to 884 or 1765 to 1767) the label map's pores
  (240) agree with the overlay's painted pixels best at offset (0, 0) of all 10 to 72 vertical offsets the two
  sizes allow (91 to 99.7 % of the pixels). Independently, for all 49 pairs the image is darkest under the
  label map's pores at (0, 0) of every offset the sizes allow.
- **Values.** 47 label maps are 8-bit grey PNGs and hold exactly 0, 120 and 240. Two are RGB PNGs:
  `2D-18H-4_D_15Kx_mixx_003_crop_siltpores.png` has R = G = B at every pixel and holds 0, 120, 240;
  `2D-18H-4_F_15Kx_mix_005_cropp_siltpores.png` has a painted region (rows 933 to 1242, columns 1140 to 1326)
  of 9794 pixels of grey 230 and 1307 pixels of near-grey colours, 11,119 pixels (0.31 %) that are no class.
  The example leaves that pair out with `omit`; with it, `read` raises at its plane.
- **Names.** Label maps end in `_crop_siltpores`, `_siltpores` or `_cropp_siltpores`, and one has `mixx` where
  its image has `mix`; the example's `key` pairs all 49.

What was tested:

- All 48 planes of the 21 raw and 21 label arrays were read through the snippet from the downloaded zip and
  compared with that decoding (image `[:h, :w]`, label map as stored), whole and as a 256x256 region at the
  far corner: no difference. The pairs include the `mixx` one (after `2D_3H_3_119_121_15_kx_01` in the
  `[1762, 2043]` array) and 943x1024 images beside 1886x2048 ones in other arrays.
- The errors on the real zip: `read: raw` alone lists the folders; the globs without `key` leave 49 images and
  49 label maps over; `values: []` reports 0, 120, 240 in 49 files and 27 further values in the one `_cropp`
  file, named, with its 1307 coloured pixels, and after `omit` 0, 120, 240 only (59.09 %, 20.50 %, 20.41 %);
  no `size` lists the 21 sizes; the `_cropp` plane, not left out, raises at read.
- From web.corral.tacc.utexas.edu through the harness's `io`, in an empty workspace: `harness smoke` of the
  example binding: ok, the 21 shapes above for raw and label alike, no warning, 5,556,113 bytes fetched (the
  48 label maps at open, one 943x1024 image at read) in 8 minutes 41 seconds; 71 requests, of which the host
  dropped 20 that the harness asked again. The host gave about 60 kB/s a connection: the whole zip took 13
  minutes.
- Synthetic zips over the harness's range server cover the rest: deflated and stored members, regions, sizes
  and their errors, keys and their errors, `values` and its report, `omit`, RGB label maps with equal and with
  differing samples, images of other kinds (16-bit, RGB, two pages, inverted grey, not a TIFF, smaller than
  the label map), label maps of other kinds, `staged` (one download, no request at read) and the number of
  requests by member (the directory and one per label map at open, one per image at read).

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
