# tiff-png-zip-canvas-foreground-values-i1299

Pictures of differing height and width in a zip, TIFF or PNG, one per z plane on a canvas; and their masks as
binary masks whose foreground the binding names by the values the files store, 0 among them.

Why it exists: in `kaggle-sanghyeonaustinpark-mpset-microplastics` the 19 clam masks are grey PNGs that draw the
microplastic particles as 0 on a ground of 255, and their pictures are RGB TIFFs of 960x1280 to 5994x5907, so
they share a canvas. `tiff-png-zip-canvas-mask-values-i721` reads both but returns the masks as stored: a binary
label then takes the white ground for particles, its `keep` cannot name 0, and the canvas it fills with 0 around a
smaller mask reads as particles too. `png-zip-dark-threshold-masks-glob-i1114` turns dark masks round, but only
for PNG pictures of one size. This snippet is the canvas reader of i721 with the labelled class named by value and
made binary before the mask is placed. It also reads the dataset's other masks, palette TIFFs behind an inverting
LUT, so one snippet binds every array of the record.

## What it reads

Each url names one zip (a plain URL, or a zip nested in another: `<outer zip>::<inner zip>`, also as a glob over
inner zips). `glob` chooses its members; every match is one z plane, and a pattern without wildcards is an array
of one image at its own size. A file is a PNG or a TIFF by its first bytes, whatever its name says. The first
file, in key order, says what the array is:

| the files | the array |
|---|---|
| RGB pictures, 8 bits a sample, 3 or 4 samples a pixel (PNG colour types 2 and 6; a TIFF of one page, YXS or SYX, photometric RGB) | `zcyx` uint8, c = R, G, B |
| grey images of 8 or 16 unsigned bits (PNG colour type 0; a TIFF of one page, YX, MINISBLACK), mixed freely | `zyx` uint16, values unchanged |
| files of one sample a pixel bound with `values` and `foreground`: masks. Grey files as above, or palette TIFFs (one page, YX, 8 or 16 unsigned bits, photometric PALETTE) | `zyx` uint8: 255 on the foreground, 0 elsewhere |

A file of the other kind than the first, a palette PNG, a grey PNG with alpha or a transparent colour, a TIFF of
several pages or of floats raises, at open for the first file and when it is read for the others, and says what
the file holds. A palette TIFF bound without `values` raises too: its indices are classes, not intensities.

**The canvas.** An array has one shape, so every plane is `canvas` = [height, width]. An image of h x w sits at
row `(height - h) // 2` and column `(width - w) // 2` and the rest of the plane is 0. Nothing is cropped or
resampled. All three forms place alike, so a picture and a mask of the same size, bound with the same canvas, lie
on each other pixel for pixel.

**Masks.** A mask file says nothing about which of its values is the object, and a binary label takes every
nonzero pixel for foreground. So a mask array states both:

- `values` lists every value the files store. A file that holds another raises when it is read, with its values
  and their pixel counts.
- `foreground` names the values of the labelled class, 0 too. The array is 255 where a file stores one of them
  and 0 on every other pixel. The mask is made binary first and placed second, so the plane around a smaller
  image is background whatever value the file writes its background as.
- A palette TIFF is read as the indices it stores. Its colormap is how a viewer shows them and is never applied:
  ImageJ's inverting grey LUT shows a stored 255 black and a stored 0 white, and `foreground` names stored values.
- `pictures` is the glob of the pictures the masks were drawn on. Open fails unless masks and pictures have the
  same keys. When a mask is read, the header of its picture is read too, and a mask of another height or width
  raises: each would be centred by itself, and the files do not say how one lies on the other.

**Alpha.** A picture's fourth sample is never returned. It is left out where it is 255 on every pixel; a picture
with other values raises when it is read, with how many pixels and where, until the binding says `alpha: ignore`.

`voxel_size_nm` is None: the files of one array need not share a pixel size, and here they do not (below).
`access` is `plane`: any region of a plane costs inflating and decoding its file, which `read` then cuts to the
region asked for; the last image decoded is kept. The zip is read by range and never staged whole.

## How the params are chosen

None needs `harness describe`; each is chosen from this snippet's own errors.

- `glob`: bind without it, and the error lists the zip's file counts by folder and extension (`'clam/clam/clam_fl/':
  19 .tiff; 'clam/clam/clam_mask/': 19 .png; ...`). Anchor the pattern at the folder.
- `key`: only where a picture and its mask have different stems. By default the key is the base name without its
  extension, so `001.tiff` pairs with `001.png`. Otherwise a regular expression over the whole base name whose
  groups hold what the two share (`(.+)--(?:img|msk)\.\w+`), the same on both arrays. Planes are ordered by key,
  digit runs as numbers. A name it does not match raises with the base names the glob matches; two files of one
  key raise.
- `canvas`: bind once without it and `harness smoke` reports the shape: its y and x are the canvas. Give a raw
  and its labels the same one. Measuring costs a header per file: 29 bytes of a PNG, the first 64 KiB of a TIFF,
  and the whole member of a TIFF whose tags follow its pixels. Where the masks are PNGs of their pictures' sizes,
  measure on the mask array, with `pictures`.
- `values` and `foreground`: bind the masks once with `values: []`. Open decodes every mask and fails with the
  list: each value, the number of files and pixels that hold it, how many of them lie on the image borders, the
  first files of a value only some files hold and, for palette files, the grey or colour the colormap shows it
  in. `values` is every value listed. `foreground` is the labelled class: the value on the borders and on most
  pixels is usually the background, whichever number it is; the dataset's description, or one picture beside its
  mask, decides. An open with `values` and no `foreground` gives the same list.
- `pictures`: the raw array's `glob`, for every mask array that has pictures in the same zips.
- `alpha: ignore`: only after the error has said how much of a picture is not opaque and you have decided that
  the stored colours there are data.

## Known limits

- One image per file: no multi-page TIFF, no palette PNG, no floats, no 16-bit colour, no MINISWHITE TIFF.
- A mask array is binary. Several classes are several arrays, each with its own `foreground`.
- `foreground` names exact values. Masks with smoothed edges (many greys between the two sides) need every grey
  listed, or a reader that parts them at a threshold.
- Images are centred. A set whose masks are of another size than their pictures, or lie elsewhere than in the
  middle, is not read by this snippet; with `pictures` it raises instead of pairing them apart.
- `values` is checked for the files that are read: a file with an unlisted value raises when a crop reaches it,
  not at open. `values: []` reads them all.
- With `canvas` given, only the first file's header is read at open; a larger image raises when it is read.
- A canvas much larger than its smallest image is mostly fill on that plane (here the seven 960x1280 clam
  pictures on 5994x6493); the harness's content filter passes such crops by.
- `pictures` chooses among the members of the array's own zips.
- No voxel size is reported. In the tested record most pictures carry 96 dpi (a screen default, written by
  Microsoft ICE, by Photoshop and by ImageJ with the unit inch) or no resolution at all, which is no pixel size.
  A few files carry an ImageJ calibration in µm: the clam pictures 016 (14.45 µm a pixel) and 018 (15.25), and
  the five spiked masks (RR1 15.78, RR2 to RR5 16.19). They differ from file to file, and the record states none.

## Tested on

`kaggle-sanghyeonaustinpark-mpset-microplastics`, one Kaggle bundle zip of 2.25 GB read by range, every member
deflated:

- 19 clam pictures (RGB TIFF, raw strips or LZW, 9 of them with their tags after the pixels) as `zcyx`
  [19, 3, 5994, 6493] and their 19 grey PNG masks as `zyx` [19, 5994, 6493], `values` [0, 255], `foreground` [0];
- 5 spiked pictures (RGB TIFF, LZW) and their 5 palette TIFF masks, one array each, `values` [0, 255],
  `foreground` [255].

Every plane of both label arrays and every spiked picture, and every fourth clam picture whole with a crop of
each of the others, were compared with the files decoded apart from the snippet: the pictures equal, the labels
255 exactly where the file stores the foreground value, 0 around every smaller image. The labels hold 23545
foreground pixels over the clam masks and 24091 over the spiked ones, the counts of stored 0 and stored 255.
