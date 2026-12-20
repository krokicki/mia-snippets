# jpeg-png-colour-class-masks-zip-stem-canvas-i1360

Pictures of differing height and width and their colour-coded class masks, members of one zip, where only some
pictures have a mask and a mask is found by its picture's file name without the extension:

```
<outer zip>::Coal macerals/dataset.zip
└── dataset/
    ├── JPEGImages/<stem>.jpg|.png             704 pictures, 300x640 to 765x792
    └── SegmentationClassAug/<stem>.jpg|.png   312 masks, one colour per class, extension unrelated to the picture's
```

One snippet reads both arrays of such a binding:

| form | params | array |
|---|---|---|
| pictures (raw) | `glob`, `only_with`, `count`, `canvas`, maybe `leave_out`, `orientation`, `alpha` | `zcyx` uint8, c = R, G, B |
| class masks (label) | the same `glob`, `count`, `canvas`, `leave_out`, `orientation`; `masks`, `colours`, maybe `background` | `zyx` uint8 class ids |

Each url names one zip: a plain URL, or `<outer zip url>::<inner zip member>` (the member name may hold spaces).
A zip that can be read by range is; a deflated member of an outer zip is staged whole with `io.fetch`, once for
the job. `read` inflates the files it needs through `zipfile`, which checks their CRC. `access` is `plane`: one
file per z plane, decoded whole for any region of it, and kept for the next patch of the same plane.

It reads like `png-colour-class-masks-zip-canvas-i439` (canvas with centre placement, `colours` to ids from 1,
`background`, an unlisted colour raises) and differs in what follows.

## Which pictures are planes

The planes are the **pictures** `glob` chooses, sorted by member name as strings, that have a mask, less those
`leave_out` names. A picture without a mask is no plane in either array, never a plane of zeros.

- The label form finds a picture's mask with `masks`: the mask's name from the picture's folder, with `{stem}`
  for the picture's file name without its extension and, at the end, `.*` for whatever one extension the mask
  has: `../SegmentationClassAug/{stem}.*`. A picture with two such files raises at open.
- The picture form takes the same pattern as `only_with` and keeps the same pictures in the same order. Without
  `only_with` it is every picture the glob chooses.
- `count` is the number of planes, in both arrays. Open raises when the zip gives another number, so a zip that
  changed, or a pattern that misses masks, is noticed.

## What a file is

A picture or a mask is a PNG or a JPEG by its **first bytes**, never by its name. In the set this was written
for, 66 PNG pictures and 219 PNG masks are named `.jpg`, and 3 JPEG pictures `.png`.

A mask's colours are matched exactly. A mask that is a lossy JPEG holds thousands of colours and raises; it is
never rounded to the nearest class. The label form reads the first bytes of every mask at open and decodes the
first JPEG among them, so that such masks raise at open with all their names, not one crop at a time. (A JPEG
mask that holds the listed colours alone, one plain colour for instance, is read.)

## Orientation

A JPEG may carry an EXIF orientation: its pixels are stored turned or mirrored, and a viewer shows them turned
back. Whether the masks were drawn on the picture as shown or as stored is the dataset's affair, so a JPEG
picture with an orientation other than 1 raises at read until `orientation` says `exif` (as a viewer shows it;
orientations 5 to 8 swap height and width) or `stored`. The label form uses it for the size a mask must have.

A PNG is read as stored whatever its `eXIf` chunk says: programs that turn a JPEG (OpenCV's `imread`, for one)
leave a PNG as it is. In the set this was written for, 18 PNG pictures with a mask state orientation 6 or 8 and
all 18 masks fit the stored picture.

A mask must have the height and width of its picture as it is read. `read` checks it for every label plane on
the picture's header and raises on a difference, naming the picture to leave out.

## The planes and the label values

Every plane is `canvas` [height, width]. A picture sits unchanged in the centre of its plane, at row
`(height - h) // 2` and column `(width - w) // 2`, its mask at the same place, and the rest is 0 in both arrays.
Nothing is cropped or resampled; a file larger than the canvas raises at read.

A mask pixel becomes the position of its colour in `colours`, counted from 1. Id 0 is what no class covers: the
plane around a mask, and the pixels of the one colour `background` names. Any other colour raises at read with
the colours and their pixel counts. Masks are 8-bit RGB (an alpha sample must be 255 everywhere); palette and
grey PNGs raise.

A picture is an 8-bit PNG (grey, grey with alpha, RGB, RGB with alpha) or a JPEG; grey is given as R = G = B. A
PNG's alpha is left out when it is 255 on every pixel and raises otherwise, until `alpha: ignore`.

## Params and how each is chosen

None needs `harness describe`: every missing or unfitting param raises an error that lists what the zip offers.
Leave them out in this order and read the error each time.

- `glob`: the pictures, an fnmatch pattern over the member names (`*` also crosses `/`), the same in both
  arrays. Without it, or when nothing matches, the error lists the zip's folders with the number of files of
  each extension. Anchor it at the pictures' folder; a glob that also matches masks raises.
- `masks` (label) and `only_with` (raw): the same pattern, from the folder listing. Write `{stem}.*` where the
  masks' extensions vary.
- `count`: leave it out once. The error says how many pictures the glob chooses, how many have a mask and
  under which extensions, how many have none, and how many files of the masks' folder are no chosen picture's
  mask. That last number is 0 when the pattern is right: `{stem}.jpg` on the set this was written for leaves 85
  `.png` masks there.
- `colours` (label): the class colours in id order, the first is id 1. Without it open decodes the first mask
  and raises with its colours and their pixel counts, and names the zip's text files that may say which colour
  is which class. The meaning of each id comes from the dataset's description; say so in the reasons.
- `background` (label, optional): the one colour of pixels of no class, read as 0.
- `canvas`: leave it out once. Open then reads the header of every picture of the array, and of its mask where
  the array knows one, and raises with: the range of sizes and the canvas that holds them all, with the share
  that would be fill (under each `orientation` while that is undecided); the JPEG pictures that carry an EXIF
  orientation and the PNG pictures that state one; how many masks are PNG and how many JPEG files, with the
  names of the JPEG ones; and, under each orientation, how many masks have their picture's size, with every pair
  that does not.
- `orientation`: `exif` or `stored`, from that report: the reading under which the masks have their pictures'
  sizes. Sizes cannot tell a half turn or a mirror from the stored picture; where only such tags occur, compare
  a picture with its mask.
- `leave_out`: the pictures the report shows cannot be read, by file name without folder and extension: masks
  that are lossy JPEGs, pairs whose sizes differ under the chosen orientation. The same list in both arrays;
  lower `count` by its length. A name that is no picture of the array raises.
- `alpha` (raw, optional): `ignore`, only after reading the error a picture with non-opaque pixels raises.

## Tested on

`mendeley-ds6vk7m3m7-coal-macerals` (issue #1360): 704 pictures (481 JPEG, 223 PNG files), 312 with a mask. Eight
masks are lossy JPEGs and four have a size that fits their picture under neither orientation; those 12 are
left out, and the 300 remaining planes of both arrays were all read. With `orientation: exif`: the mask of
`DZT_dj_020` gives id 1 on 171,945 px and id 2 on 3,673 px, that of `QZT_dj_042` id 3 only (11,906 px); no label
plane holds an unlisted colour; each of the 21 turned JPEG pictures equals its stored pixels turned a quarter
(11 clockwise, 10 counter-clockwise).

## Limits

- The canvas adds pixels the files do not hold (0 in raw and label): 42% of the tested arrays.
- A picture has at most one mask, in its own zip, named from its stem. Two pictures that differ in the extension
  only would share a mask and raise.
- At most 255 classes (uint8 ids). Lossy or smoothed masks are not read; `leave_out` drops them.
- The label form's open reads the first bytes of every mask (and decodes the first JPEG mask). Where the zip is
  read by range that is one request per block of the zip the masks lie in.
- A label plane costs its mask and the header of its picture.
- Orientations 2, 3, 4, 5 and 7 and a PNG with an `eXIf` orientation are covered by synthetic tests; the tested
  set's planes have 6 and 8 on JPEGs. A JPEG mask is read as stored: its own orientation is not looked at.
- Voxel size is None: the files state none.
