# bmp-png-tiff-zip-canvas-mixed-samples-i944

Images of differing height and width in one folder of a zip that mix, along one numbering, file formats (BMP,
PNG, TIFF), grey and RGB, and sample types: one image per z plane on a canvas, as one array of one stated sample
type. It also reads their label masks, so one snippet binds a raw and its labels.

## What it reads

Each url names one zip (a plain URL, or a zip nested in another: `<outer zip>::<inner zip>`, also as a glob over
inner zips). `glob` chooses its members; every match is one z plane. A file is a BMP, a PNG or a TIFF by its first
bytes, whatever its name says:

| the file | what it gives |
|---|---|
| BMP, uncompressed, 24 bits a pixel (rows bottom-up or top-down) | RGB uint8 |
| PNG of colour type 2, 8 or 16 bits a sample | RGB |
| TIFF of one page, YXS or SYX of 3 samples, photometric RGB | RGB |
| PNG of colour type 0, 8 or 16 bits | grey |
| TIFF of one page, YX, photometric MINISBLACK, integer or float samples | grey |

Any other file raises and says what it holds: a palette, alpha, a BMP of another depth or compressed, a TIFF of
several pages. A TIFF is read by its first page's tags; an OME-XML or ImageJ description is not followed.

**Grey and colour in one array (`rgb`).** No glob tells the grey files of such a set from the colour ones, so one
array holds both. With `rgb: true` the array is `zcyx`, c = R, G, B: a colour file gives its three samples, and a
grey file its one sample in each of the three, as a display shows a grey image. The three planes of a grey image
are therefore equal; nothing is converted. Without `rgb` the array is `zyx` and every file must be grey: that is
the form of a label array. A colour file then raises and names the param.

**One sample type (`dtype`).** The array has the sample type the binding states: uint8, uint16, uint32, float32
or float64. Nothing is rescaled, rounded or clipped. A file whose sample type the dtype holds (uint8 in uint16)
is read as it is. A file of any other type (int32 or float64 samples in a uint16 array) is checked when it is
read: every value it stores must be one the dtype holds unchanged, a whole number from 0 to the type's largest
for an unsigned type, and otherwise the read raises with the file's sample type, the range of its values and the
choices that hold them. Without `dtype` the array takes the first file's sample type.

Values of files of different sample types stay on their own scales: an 8-bit image fills 0..255 of a uint16 array
and a 16-bit image up to 0..65535. Whoever needs one scale normalises per image.

**The canvas.** An array has one shape, so every plane is `canvas` = [height, width]. An image of h x w sits
unchanged at row `(height - h) // 2` and column `(width - w) // 2` and the rest of the plane is 0. Nothing is
cropped or resampled. Grey and colour arrays place alike, so a picture and a mask of the same size, bound with
the same canvas, lie on each other pixel for pixel.

**Pairing (`key`, `pictures`).** Planes are ordered by a key taken from each member's name, digit runs comparing
as numbers. `pictures` on a mask array is the glob of the pictures the masks were drawn on: open fails unless
masks and pictures have the same keys, and when a mask is read the header of its picture is read too, a mask of
another height or width raising, since each would be centred by itself.

**What open reads.** With `canvas`: the zip's directory and the first file's header; any other file that does not
fit the params raises when it is read. Without `canvas`: every file's header (29 bytes of a PNG, 54 of a BMP, the
first 64 KiB of a TIFF, the whole member where the tags follow the pixels). Open then measures the canvas, and it
fails with the list of the files by format, kind and sample type where a file is colour and `rgb` is absent, or
the files are of several sample types and `dtype` is absent. No pixel is decoded at open.

`voxel_size_nm` is None: the files of one array need not share a pixel size. `access` is `plane`: any region of a
plane costs inflating and decoding its file, which `read` then cuts to the region asked for; the last image
decoded is kept, so the channels and patches of one image cost one decoding.

## How the params are chosen

None needs `harness describe`; each is chosen from this snippet's own errors.

- `glob`: bind without it, and the error lists the zip's file counts by folder and extension. Anchor the pattern
  at the folder (`Training-labeled/images/cell_*`).
- `key`: where a picture and its mask have different names, a regular expression over the whole base name whose
  groups hold what the two share (`cell_(\d+)(?:_label)?\.\w+`). A name it does not match raises with the base
  names the glob matches; two files of one key raise.
- `rgb`, `dtype`: bind the raw once with `glob` (and `key`) alone. Open reads every header and its error lists
  the files, e.g. `139 BMP colour uint8; 368 PNG colour uint8; 2 PNG grey uint8; 10 TIFF colour uint8; 23 TIFF
  grey float64; 18 TIFF grey int32; 320 TIFF grey uint16; 120 TIFF grey uint8`. Any colour file: `rgb: true`.
  Several sample types: a `dtype` that holds them all. float64 holds every listed type whatever the values; an
  integer type is the better statement of integer data, and holds float or wider integer files only where their
  values are whole numbers in its range, which a header does not say: a read of such a file shows it, by passing
  or by an error that gives the file's range. For a label array leave `rgb` out and give an integer `dtype`
  where the first file's type is not the one wanted.
- `canvas`: bind once without it and `harness smoke` reports the shape: its y and x are the canvas. Give a raw
  and its labels the same one. On a zip read by range every header costs a block of a megabyte, so where the
  masks are small files of their pictures' sizes, measure the masks (bind the label's glob as the only array)
  and give both arrays that canvas; `pictures` then checks the sizes agree, file by file, as they are read.
- `pictures`: the raw array's `glob`, on every mask array that has pictures in the same zips.

## Known limits

- One image per file: no multi-page TIFF, no palette, no alpha, no BMP but uncompressed 24-bit.
- A grey image in an `rgb` array is three equal planes. A set of grey files alone is better bound without `rgb`.
- With `canvas` given, the files after the first are checked when they are read: a colour file in a grey array,
  an image larger than the canvas or a value the dtype does not hold raises when a crop reaches it, not at open.
  Bind once without `canvas` to have every header checked; values are only ever checked by reading.
- One image larger than the others sets the canvas for all of them: most of most planes is then fill.
- Images are centred. A set whose masks are of another size than their pictures is not read by this snippet;
  with `pictures` it raises instead of pairing them apart.
- `pictures` chooses among the members of the array's own zips.

## Tested on

`zenodo-10719375-neurips22-multimodality-cellseg`, `Training-labeled.zip`: 1000 images `cell_00001`..`cell_01000`
(139 BMP; 370 PNG, 2 of them grey; 491 TIFF: 10 RGB with LZW, grey uint8, uint16 (3 big-endian ImageJ files, 14
OME-TIFF whose tags follow the pixels), int32 and float64; 200x200 to 4096x4096) as `zcyx` uint16
[1000, 3, 4096, 4096], and their 1000 uint16 deflate label TIFFs as `zyx` uint16 with `pictures`. Every plane of
both arrays was compared with an independent decoding of its file (imagecodecs' BMP and PNG decoders, tifffile):
the image's values unchanged at the centre, 0 around it, every label of its image's size.
