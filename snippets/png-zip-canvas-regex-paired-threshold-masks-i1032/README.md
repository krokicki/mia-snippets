# png-zip-canvas-regex-paired-threshold-masks-i1032

Grey images in one zip, stored as PNGs of mixed layouts and bit depths in one folder, and their binary masks,
stored the same way, paired by a rule on the member name, where not every image has a mask. The planes are the
images that have a mask.

Written for the polymer nanocomposite SEM set (figshare 32906627), one zip of 39 MB with 206 PNG members, read by
range:

```
SEM_MASK/SEM/<name>.png     106 SEM images, 511 to 513 high and 512 wide
                            53 8-bit RGB with alpha, 24 8-bit grey, 16 16-bit grey, 11 16-bit grey with alpha, 2 8-bit RGB
SEM_MASK/MASK/<name>M.png   100 masks; the M goes before the first '_' or '(' of the image's name
                            51 8-bit RGB with alpha, 24 8-bit grey, 22 16-bit grey with alpha, 3 16-bit RGB with alpha
```

`SEM/CB4SF0(60).png` has the mask `MASK/CB4SF0M(60).png` and `SEM/Z4_4(40).png` has `MASK/Z4M_4(40).png`: no
suffix, no stem and no single text replacement pairs them. Six images have no mask.

## What it returns

- `array: images`: `zyx`, uint8 or uint16 as `bits` says, one paired image per z plane as one grey sample.
- `array: masks`: `zyx` uint8, plane k holding the mask of image k, 1 inside and 0 outside.

Both have the shape `(paired images, canvas height, canvas width)` and the same plane order, the images' member
names sorted as strings. `access` is `plane`, `voxel_size_nm` is None (a PNG's `pHYs` is a print resolution, not
the specimen's pixel size).

**Pairing.** The images are the members `glob` matches. `masks` is `[expression, replacement]`: a Python regular
expression that must match the whole member name of every chosen image, and the replacement that makes the mask's
member name from its groups. With `['SEM_MASK/SEM/([^_(]+)(.*)', 'SEM_MASK/MASK/\1M\2']` the first group is the
name up to the first `_` or `(`, the second the rest, and the mask is the first, an `M`, and the second, in the
other folder. An image the expression does not match raises at open, as do two images given one mask and a glob
that also takes mask files.

**An image without a mask is not a plane**, in either array. It is never a plane of zeros, which would label
what it shows as background. **A mask without an image is not read.** Neither is left out silently: open raises
with the names of both kinds, and the masks it looked for, until the binding states their numbers
(`unpaired_images`, `unpaired_masks`), and again whenever the numbers found differ.

**Each file is read by its own header.** A file is a PNG of 8 or 16 bits that is grey, grey with alpha, RGB or
RGB with alpha, in any mix within a folder; a palette file, a file of 1, 2 or 4 bits or one with a transparent
colour (`tRNS`) raises, saying what it is. Every file gives one sample per pixel:

- *Alpha* must be full scale (opaque) at every pixel and is dropped. A pixel that is not opaque raises with its
  place: what a transparent pixel shows is not decided here.
- *RGB* must be grey stored as RGB, the three samples equal at every pixel, and is read as one. Where they differ
  the read raises with the number of such pixels and the rows and columns they lie in. An image the binding names
  in `colour_marks` is the exception: a grey picture with something drawn on it in colour (here, a panel letter
  whose edges are colour-fringed). Its pixels with differing samples are the rounded mean of R, G and B, and the
  others as in any file. A mask whose samples differ always raises.

**Two bit depths in one array.** 8-bit and 16-bit files are two intensity scales, and an array has one dtype.
A PNG sample is a share of its file's full scale, so in a 16-bit array (`bits: 16`) an 8-bit file's samples are
given times 257: 255 becomes 65535 and v / 255 = 257 v / 65535 exactly, nothing is rounded. A 16-bit file is
given as stored. This is the one scaling the snippet does, and only on 8-bit files of a 16-bit array; an array of
8-bit files alone is `bits: 8` and as stored. A 16-bit file in an 8-bit array raises at read: nothing is cut
down.

**A mask is thresholded on its own scale.** The masks here are 0 and full scale with soft edges (values in
between at up to 10% of a mask's pixels), in 8 and 16 bits. A pixel is 1 where its sample is at least
`threshold` (default 0.5) of its file's full scale, rounded up: 128 of 255, 32768 of 65535. The label is 0 and 1
whatever the file's layout. The snippet does not test that a file is a mask: a picture named by the rule would be
thresholded like one, so the binding's author looks at what the rule pairs.

**Every plane is a canvas.** The images differ in size and an array has one shape, so an image sits unchanged in
the centre of its plane, at row `(height - h) // 2` and column `(width - w) // 2`, and the rest is 0. Its mask is
put at the same place. Nothing is cropped or resampled; an image larger than the canvas raises when read.

**A mask must have its image's height and width**, which the label array reads from the image's header at each
read. Any other size raises, naming both.

## Params

Raw and label take the same params except `array`. None needs `harness describe`: each error lists what the zip
or the files offer.

- `array`: `images` (raw) or `masks` (label). Without it the error names the two.
- `glob`: fnmatch pattern over the zip's member names for the images (`*` also crosses `/`), not the masks.
  Without it, or when it matches nothing, the error lists the zip's folders, each with its file counts by
  extension and its first and last file name.
- `masks`: `[expression, replacement]` as above. Chosen from the folders and names the `glob` error lists.
  Without it the error gives the first and last image name; when it finds no mask the error names the mask it
  looked for and lists the files of that folder; when it is not a valid expression and replacement the error
  says why.
- `unpaired_images`, `unpaired_masks`: default 0. The numbers of chosen images without a mask and of files in
  the masks' folders that are no chosen image's mask. Not chosen freely: open raises with the names and the
  numbers to give. Read the names first: masks that exist under names the rule does not make mean `masks` is
  wrong.
- `canvas`: `[height, width]` of every plane. Leave it out once: open reads the header of every paired image and
  raises with the range of sizes, the highest and the widest image, and the canvas to give.
- `bits`: 8 or 16, the depth of the images' array. Leave it out once, with `canvas`: the same error counts the
  files of each layout and names the value, 16 where any image is 16-bit. Needed by `images`; accepted on `masks`
  and not used there.
- `colour_marks`: default `[]`. Member names of paired RGB images whose samples differ where a mark is drawn in
  colour. Reading such an image raises unless it is named, with the number of pixels and the rows and columns
  they lie in: a few pixels in a corner are a mark, pixels all over are a colour picture, which is not read as
  grey (`leave_out`). Used by `images`; accepted on `masks`.
- `leave_out`: default `[]`. Member names of paired images left out of both arrays with their masks.
- `threshold`: default 0.5, above 0 and at most 1. Used by `masks`; accepted on `images`.

With `canvas` and `bits` given, open reads the zip's directory and no image. A read decodes one image or one
mask whole (a PNG has no smaller unit) and keeps the last plane, so the regions of one plane cost one decoding.
The label array also reads the first bytes of the image for its size.

## Tested on

`figshare-32906627-polymer-nanocomposite-sem-masks`: raw `(100, 513, 512)` uint16, label `(100, 513, 512)` uint8.
All 100 planes of both arrays were compared with the files decoded by another PNG decoder (pypng), scaled, placed
and thresholded independently. As shares of full scale the 76 8-bit and the 24 16-bit images agree after the
scaling (median p50 0.453 and 0.442, median p99 0.792 and 0.798). Four images carry a panel letter with
colour-fringed edges at 112 to 192 pixels and are named in `colour_marks`. The masks cover 1.6% to 12.2% of their
plane, and the masked pixels are brighter than the rest in every plane.

## Limits

- One zip holds the images and the masks; the zip is read by range, or fetched whole where the server refuses
  ranges.
- One mask per image, binary. Instance or class ids are not read.
- No palette PNGs, no PNGs under 8 bits, no transparency.
- A colour picture is not converted to grey; only marks the binding names are averaged.
- The fill around a smaller image is 0 in both arrays and is not data.
- The regular expression is the binding's: it is run on every chosen member name at open.
