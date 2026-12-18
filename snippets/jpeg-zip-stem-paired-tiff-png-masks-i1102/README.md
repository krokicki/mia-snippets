# jpeg-zip-stem-paired-tiff-png-masks-i1102

Colour JPEG pictures in one zip and their TIFF or PNG masks in another, paired by file name where the masks' zip
holds more files than there are pictures.

Written for `mendeley-dr7ydy9xbk-ufsc-ocpap-oral-cytology`: 6803 pictures in `images.zip` under `train/`, `val/`
and `test/`, and 8913 masks lying flat in `binary_masks.zip` as `<stem>.tiff` or `<stem>.png`. A mask belongs to
the picture of the same stem, whatever folder the picture is in, and 2110 masks have no picture. They lie between
the others in name order, so no glob leaves them out, and a reader that takes every mask gives 8913 planes against
6803.

## What it reads

Each url names a zip (a plain URL, or a zip nested in another: `<outer zip>::<inner zip>`, also as a glob over
inner zips). `glob` chooses its members. One snippet binds both arrays:

| the binding | the array |
|---|---|
| `glob` alone: the pictures | `zcyx` uint8, c = R, G, B; one plane per match, ordered by stem |
| `glob` with `pictures` (and `pictures_urls`): the masks | `zyx` uint8, the values as stored; plane k is the mask of picture k |

The **stem** of a file is its base name without folders and without the extension: `x` for `train/x.jpg` and for
`x.tiff`. Stems are compared as strings.

**Pictures.** 8 bit JPEGs with three components. The planes are in stem order across every folder the glob
reaches, so `train/a.jpg`, `test/b.jpg`, `val/c.jpg` are planes 0, 1, 2. Two matches of one stem raise.

**Masks.** One grey plane of 8 unsigned bits: a PNG of colour type 0, or a TIFF of one page (axes YX, uint8,
MINISBLACK, any compression tifffile reads). A file is a PNG or a TIFF by its first bytes, whatever its name says.
The snippet lists the pictures as the raw array does (`pictures` in the zips of `pictures_urls`, of which it reads
the directory only), and for each takes the file of `glob` with the same stem:

- a mask whose stem no picture has is left out, however many there are;
- a picture without a mask raises at open, with the number of such pictures, the first of them and some names of
  the mask files;
- two files of `glob` with the stem of one picture raise.

So the masks array has the pictures' planes in the pictures' order, by construction and not by the order of two
sorted lists.

**One size.** The first file's header gives the array's height and width: the frame header of the first picture,
the IHDR or the tags of the first mask. A file of another size, a grey JPEG, a 16 bit or colour mask raises when it
is read and says what the file is. Nothing is put on a canvas, cropped or resampled.

**Values.** `values` lists every value the masks store. A mask that holds another raises when it is read, with its
values and their pixel counts.

`voxel_size_nm` is None: a JPEG's density is a print size and the files of an array need not share one. `access`
is `plane`: any region of a plane costs inflating and decoding its file, which `read` then cuts to the region asked
for; the last file decoded is kept. Open reads the zips' directories and one header (the first 64 KiB of the first
file, the whole of it only where the header is not there) and decodes nothing. A member is read in one piece, its
local header and data together.

## How the params are chosen

None needs `harness describe`; each is chosen from this snippet's own errors.

- `glob`: bind without it, and the error lists each zip's file counts by folder and extension with a first name
  of each folder. For the pictures, the folders that hold them (`*/*.jpg`, or `test/*.jpg` for one split). For the
  masks, a pattern that reaches every mask (`*` for a zip that holds nothing else): files that are no picture's
  mask do no harm.
- `pictures`: for the masks array, the raw array's `glob`, unchanged.
- `pictures_urls`: for the masks array, the raw array's urls, unchanged. Leave it out where pictures and masks
  are members of one zip.
- `values`: bind the masks once with `values: []`. Open decodes every mask that has a picture and fails with the
  list: each value, the number of files and pixels that hold it and, for a value only some files hold, the first
  of those files. Then list them all.

To bind one split, give the raw and the masks the same narrower pattern (`glob: test/*.jpg` and
`pictures: test/*.jpg`).

## Known limits

- One height and width for all files of an array. Pictures of differing sizes need a reader with a canvas.
- Colour JPEGs only for the pictures, 8 bit grey for the masks; no palette PNG, no multi-page TIFF.
- A mask and its picture must have the same stem. A suffix (`x_mask.png` beside `x.jpg`) is not taken off; the
  error for pictures without a mask quotes the masks' names, which shows it.
- Leaving out a mask without a picture is silent: that is what the snippet is for. The count is the difference
  between the files `glob` matches and the array's planes.
- `values` is checked for the masks that are read: a file with an unlisted value raises when a crop reaches it,
  not at open. `values: []` reads them all (about a minute for 6803 masks of 1200x1600).
- A file's size is checked when it is read, not at open; only the first file's header is read at open.
- The whole member is inflated for any region (zipfile then checks its CRC), also where an uncompressed TIFF
  would let the rows after the region go unread.

## Tested on

`mendeley-dr7ydy9xbk-ufsc-ocpap-oral-cytology`: raw (6803, 3, 1200, 1600) from `images.zip`, glob `*/*.jpg`;
label (6803, 1200, 1600) from `binary_masks.zip`, glob `*`, values [0, 1]. Of the 8913 masks, 6803 are kept (3234
TIFF, 3569 PNG) and 2110 left out (2102 TIFF, 8 PNG, all of them empty). Every kept mask read through the snippet
equals a separate decoding of the downloaded zip, and so does every eighth picture. All 6803 pictures are baseline
JPEGs of 1200x1600 with three components; all masks are 1200x1600, 6770 hold 0 and 1 and 33 hold 0 only.

`multiclass_masks.zip` of the same deposit has the same member names and reads with the same params (without
`values`, or with the eight values 0 to 7 its files store). It is not bound: the record names seven classes
without their ids.
