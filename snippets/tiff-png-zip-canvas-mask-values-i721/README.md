# tiff-png-zip-canvas-mask-values-i721

Images of differing height and width in a zip, TIFF or PNG, one per z plane on a canvas; and masks among them read
by the values they store. Supersedes `tiff-png-zip-canvas-glob-i393`, and reads the colour pictures that
`tiff-png-rgb-zip-canvas-glob-i418` reads, so one snippet binds a raw and its labels.

## What it reads

Each url names one zip (a plain URL, or a zip nested in another: `<outer zip>::<inner zip>`, also as a glob over
inner zips). `glob` chooses its members; every match is one z plane. A file is a PNG or a TIFF by its first bytes,
whatever its name says. The first file, in key order, says what the array is:

| the files | the array |
|---|---|
| RGB pictures, 8 bits a sample, 3 or 4 samples a pixel (PNG colour types 2 and 6; a TIFF of one page, YXS or SYX, photometric RGB) | `zcyx` uint8, c = R, G, B |
| grey images of 8 or 16 unsigned bits (PNG colour type 0; a TIFF of one page, YX, MINISBLACK), mixed freely | `zyx` uint16, values unchanged |
| grey images bound with `values`: masks | `zyx`, uint8 when every listed value is at most 255, else uint16 |

A file of the other kind than the first, a palette PNG, a grey PNG with alpha or a transparent colour, a TIFF of
several pages or of floats raises, at open for the first file and when it is read for the others, and says what
the file holds.

**The canvas.** An array has one shape, so every plane is `canvas` = [height, width]. An image of h x w sits
unchanged at row `(height - h) // 2` and column `(width - w) // 2` and the rest of the plane is 0. Nothing is
cropped or resampled. All three forms place alike, so a picture and a mask of the same size, bound with the same
canvas, lie on each other pixel for pixel.

**Alpha.** A picture's fourth sample is never returned. It is left out where it is 255 on every pixel; a picture
with other values raises when it is read, with how many pixels and where, until the binding says `alpha: ignore`.

**Masks by value.** A grey file read as stored says nothing about what its values mean, and a binary label takes
every nonzero pixel for foreground. In `zenodo-18351890-rrquant-hypocotyl-stereo-masks` 51 of the 54 masks store
0 and 255 and three store 77 and 255, with no 0: 77 is their background, and read as stored those three planes
were foreground over the whole picture. So a mask array states its values:

- `values` lists every value the files store. A file that holds another raises when it is read, with its values
  and their pixel counts.
- `keep` names the values of the labelled class. Their pixels stay as stored and every other pixel is 0. Without
  `keep` the array holds every listed value as stored.
- `pictures` is the glob of the pictures the masks were drawn on. Open fails unless masks and pictures have the
  same keys. When a mask is read, the header of its picture is read too, and a mask of another height or width
  raises: each would be centred by itself, and the files do not say how one lies on the other.

`voxel_size_nm` is None: the files of one array need not share a pixel size. `access` is `plane`: any region of a
plane costs inflating and decoding its file, which `read` then cuts to the region asked for; the last image
decoded is kept.

## How the params are chosen

None needs `harness describe`; each is chosen from this snippet's own errors.

- `glob`: bind without it, and the error lists the zip's file counts by folder and extension. Anchor the pattern
  at the folder and give the suffix that tells the pictures from the masks (`set/Rep*/*--img.tif`).
- `key`: only where a picture and its mask have different names. A regular expression over the whole base name
  whose groups hold what the two share (`(.+)--(?:img|msk)\.\w+`). Planes are ordered by key, digit runs as
  numbers. A name it does not match raises with the base names the glob matches; two files of one key raise.
- `canvas`: bind once without it. Open reads every header (29 bytes of a PNG, the first 64 KiB of a TIFF, the
  whole member only where its tags are not there) and `harness smoke` reports the shape: its y and x are the
  canvas. Give a raw and its labels the same one.
- `values`: bind the masks once with `values: []`. Open decodes every mask and fails with the list: each value,
  the number of files and pixels that hold it and, for a value only some files hold, the first of those files.
- `keep`: from that list. A value all files hold on a small share of their pixels is the labelled class; a value
  that fills most of a few files and is absent from the others is those files' background, as 0 is in the rest.
  Look at one such file before deciding.
- `pictures`: the raw array's `glob`, for every mask array that has pictures in the same zips.
- `alpha: ignore`: only after the error has said how much of a picture is not opaque and you have decided that
  the stored colours there are data.

## Known limits

- One image per file: no multi-page TIFF, no palette, no floats, no 16-bit colour.
- Images are centred. A set whose masks are of another size than their pictures, or lie elsewhere than in the
  middle, is not read by this snippet; with `pictures` it raises instead of pairing them apart.
- `values` is checked for the files that are read: a file with an unlisted value raises when a crop reaches it,
  not at open. `values: []` reads them all.
- With `canvas` given, only the first file's header is read at open; a larger image raises when it is read.
- `pictures` chooses among the members of the array's own zips.
- Whether a mask outlines its object well is the dataset's matter. In the tested record the mask of one seedling
  (the rightmost of `Rep1/col-0_15min--Stained--rep_1`) lies 30 to 40 pixels beside its stem while the other
  seedlings of the same file are outlined tightly; the reader places the file as it is.

## Tested on

`zenodo-18351890-rrquant-hypocotyl-stereo-masks`: 54 RGB TIFF pictures (2064..3664 x 1692..11556) and their 54
grey PNG masks in `FigS1_data.zip`, canvas [3664, 11556], `values` [0, 77, 255], `keep` [255].
