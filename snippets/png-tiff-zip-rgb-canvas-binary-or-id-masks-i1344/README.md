# png-tiff-zip-rgb-canvas-binary-or-id-masks-i1344

Pictures of differing height and width that mix file kinds in one folder of a zip (grey, RGB, RGB with alpha and
palette; 8 and 16 bits a sample; PNG, and TIFF whatever the name says), chosen by glob, and the PNG mask of each:
one picture per z plane on a canvas, read as the pictures or as their masks, so one snippet binds a raw and its
label.

## What it reads

Each url names one zip (a plain URL, or a zip nested in another, `<outer zip>::<inner zip>`, also as a glob over
inner zips). `glob` chooses the pictures among its members; `masks: [old, new]` gives each picture's mask, the
member whose name is the picture's with `old` replaced by `new`. Planes are ordered by the picture's member name,
digit runs comparing as numbers. `array` says which of the two the array holds.

**Pictures (`array: pictures`).** A file is a PNG or a TIFF by its first bytes, never by its name.

| the file | what it gives |
|---|---|
| PNG, grey, 8 or 16 bits (also 1, 2, 4 bits, scaled to 0..255 as PNG defines them) | one value a pixel |
| PNG, RGB, 8 or 16 bits | R, G, B |
| PNG, palette, 1 to 8 bits | the R, G, B its palette gives each pixel |
| PNG, grey or RGB with alpha (or a tRNS chunk), opaque on every pixel | as without the alpha |
| TIFF of one page, unsigned 8 or 16 bits, grey (MINISBLACK) or RGB, with opaque alpha or without; 8 bit palette | the same |

Any other file raises when it is read and says what it holds: a picture with a pixel that is not opaque, a TIFF
of several pages, a JPEG. A TIFF is read by its first page's tags; an ImageJ or OME description is not followed.

- `rgb: true`: the array is `zcyx`, c = R, G, B. A colour or palette file gives its three samples and a grey file
  its one sample in each of the three, so the three planes of a grey picture are equal. Without `rgb` the array
  is `zyx` and every file must hold one value a pixel (grey, or R = G = B on every pixel); a colour picture then
  raises when it is read and names the param.
- `dtype`: `uint8` (default) or `uint16`. Nothing is rescaled, rounded or clipped. A uint16 array holds 16 bit
  and 8 bit pictures, each with the values its file stores: an 8 bit picture lies within 0..255 of it, a 16 bit
  one within 0..65535, and whoever needs one scale normalises per picture. In a uint8 array a 16 bit picture
  raises when it is read, with its range, and names the param.

**Masks (`array: masks`).** `zyx` uint8. A mask is a PNG (by its first bytes) of one value a pixel: its grey
sample, or its R, G and B where they are equal on every pixel. A mask whose R, G and B differ raises when it is
read and lists its colours: colour-coded masks are another snippet's. `values` says how the value is read:

- `binary`: 255 where the value is at least `threshold` (128 unless given), 0 elsewhere. For masks that hold 0 and
  one other value, or black and white with values between them at smoothed edges. A 1 bit mask reads as 0 and
  255. The alpha of a mask is not read: the pixel is what its colour samples say. (The masks this was written
  for hold an alpha that says nothing: 255, noise beside 255, or the value once more.) A mask with nonzero values
  none of which reaches the threshold raises instead of reading as empty: that is a mask of ids, or one stored as
  0 and 1, which `threshold: 1` reads.
- `ids`: the values as stored, an id per object (instance) or per class (semantic). 8 bit masks only: a mask of
  fewer bits makes open fail, and one with alpha is read only where it is opaque on every pixel.

**The canvas.** An array has one shape, so every plane is `canvas` = [height, width]. A file of h x w sits
unchanged at row `(height - h) // 2` and column `(width - w) // 2`; the rest of the plane is `fill` (0 unless
given; always 0 in a mask). Nothing is cropped or resampled. A picture and its mask are of one size, so on the
same canvas they lie on each other pixel for pixel.

**What open reads.** The zip's directory and the first 64 bytes of every mask, read in runs (the masks of a
folder lie together in the zip, so a folder is a request or two); no picture and no pixel. A picture's size is
its mask's: a picture of another size raises when it is read. `read` inflates and decodes the file of each plane
it is asked for and cuts it to the region; the last file decoded is kept, so the channels and patches of one
plane cost one decoding. `access` is `plane`. `voxel_size_nm` is None: the files of one array need not share a
pixel size.

## How the params are chosen

Each from this snippet's own errors; none needs `harness describe`.

- `glob`: bind without it and the error lists the zip's folders with their file counts. Anchor it at the folder.
  `*` crosses `/`: `set/*/images/*.png` also matches `set/a/b/images/1.png`.
- `masks`: from the same listing, the piece of the path that differs (`['/images/', '/masks/']`). A picture
  without a mask makes open fail and is named; `unpaired: skip` leaves it out of both arrays.
- `canvas`, `skip_larger`, `skip_fitting`: bind without `canvas` and the error lists every [height, width] with
  its number of pictures, and the smallest canvas that holds them all with its share of fill. Where that share is
  high, bind one array per group of sizes: `canvas: [H, W], skip_larger: true` for the pictures that fit, and
  `canvas: [H2, W2], skip_fitting: [H, W]` for the larger ones. Give a raw and its label the same.
- `values`: bind the label without it. The error gives the masks' kinds by their headers and what 8 of them hold
  (decoded for the message): their values with the share of each, whether R = G = B, and their alpha. `0` and
  `255`, or mostly those: `binary`. `0, 1, 2, ... N`: `ids` (one 4-connected component per id is an instance
  mask; `harness describe --binding` counts them). Colours: not this snippet.
- `threshold`: leave it out for black and white masks; `1` where foreground is any nonzero value.
- `rgb`, `dtype`: the picture headers are not read at open, so these are chosen by reading. Bind the raw without
  them; a read of a colour picture or of a 16 bit one raises and names the param to give. `rgb: true` and
  `dtype: uint16` never raise on the kinds above, so give them for a folder whose pictures are known to be mixed
  and cannot all be read beforehand.
- `count`: the number of planes of a first open, to notice a changed zip.

## Known limits

- A picture's kind is found when it is read, not at open: in an array without `rgb` or with `dtype: uint8`, a
  colour or 16 bit picture raises when a crop reaches it.
- In a uint16 array the 8 bit and the 16 bit pictures stay on their own scales.
- A grey picture in an `rgb` array is three equal planes; a set of grey files alone is better bound without it.
- Masks are PNG only, of at most 8 bits, and of one value a pixel. Pictures: no JPEG, no multi-page TIFF, no
  float or signed samples, no pixel that is not opaque.
- Files are centred: a mask of another size than its picture is not read.
- A whole file is inflated and decoded for any region of its plane (a PNG cannot be read in part).

## Tested on

`zenodo-18978542-2d-organoid-segmentation-detection-benchmark`, `Organoids_segmentation.zip` (7.4 GB, 35,043
members, read by range from Zenodo): MouseOrganoids, OriginalData, OrganoidBasic_v20211206 and Dataset_organoids
as 9 raws and 9 labels; `harness smoke` ok, 110 MB fetched.

Every plane of five folders was read through the snippet, pictures and masks, whole and as random 256 x 256
regions, and compared with an independent decoding of its file (pypng for the PNGs, numpy on the strip bytes for
the TIFF; neither imagecodecs nor tifffile): the file's values unchanged at the centre of the canvas, 0 around
it. MouseOrganoids/testing and validation (8 planes: 5 palette and 3 RGB pictures; 5 masks of 1 bit and 3 RGB
with alpha), OriginalData/testing (28: 20 grey 16 bit PNGs, 4 RGB, 1 RGB with alpha, 2 grey 8 bit, and `C1.png`,
a 16 bit big-endian ImageJ TIFF, read after `ACC1.png` to `ACC6.png`), OriginalData/validation (14) and
OrganoidBasic/testing (12: 11 grey, 1 RGB; masks of ids).

Reads that raise were checked on the same files: a 16 bit picture (`C1.png`, `C2.png`) in a uint8 array names
`dtype`, an RGB picture of true colour (MouseOrganoids `image0016.png`) in an array without `rgb` names `rgb`,
and OrganoidBasic's id masks under `values: binary` raise instead of reading as empty.

Kinds these files do not hold were read from a small zip made for the purpose and compared with the arrays they
were made from: a 16 bit RGB PNG, a grey PNG with alpha, RGB TIFFs (samples together and in separate planes),
id masks stored as grey and as opaque RGB with alpha, a binary mask whose alpha is noise, and the two masks that
raise (ids with a transparent pixel, R, G and B that differ). Not tested on any file: palette PNGs of fewer than
8 bits, PNGs with a tRNS chunk, palette TIFFs.
