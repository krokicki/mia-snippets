# png-zip-canvas-masks-name-box-json-i1372

Pictures of differing height and width in one large zip, their binary masks, and the one box per picture that a
JSON member of the zip gives by picture file name: the same planes in three forms, on one canvas.

Written for "Synthetic unfixed streptococci microscopy images with binary segmentation masks and bounding boxes"
(Zenodo 20608625): ten zips of 2.36 GB, each

```
ptNN/bboxes_ptN.json        one object {"000001.png": [238, 96, 320, 207], ...}, 10,000 keys   (N without padding)
ptNN/images/NNNNNN.png      10,000 RGB pictures of 10 sizes, 331 to 517 pixels on a side, about 230 kB each
ptNN/masks/NNNNNN.png       10,000 masks, 8-bit grey, 0 and 255, about 1 kB each
```

Every member is deflated. In the zip the JSON comes first, then the pictures (2.34 GB), then the masks, which lie
together in the last 11 MB before the directory.

## What it returns

One picture per z plane, the members `glob` matches in member name order (sorted as strings):

- `array: pictures`: `zcyx` uint8, c being R, G, B. A grey PNG is given as R = G = B.
- `array: masks`: `zyx` uint8, plane k holding the mask of picture k, 1 where the file is not 0.
- `array: boxes`: `zyx` uint8, plane k holding the box of picture k filled with 1, 0 outside.

All three have the shape `(pictures, [3,] canvas height, canvas width)`. `access` is `plane`, `voxel_size_nm` is
None (no file states a pixel size).

**Pairing.** The mask of a picture is the member `masks` names when `{stem}` is the picture's file name without
its extension: with `pt01/masks/{stem}.png`, the mask of `pt01/images/000001.png` is `pt01/masks/000001.png`. The
box of a picture is the JSON's value under the picture's file name with its extension (`000001.png`). Every
picture of the arrays has a mask, and for `boxes` a key: one that has none raises at open with the names, and is
never a plane of zeros, which would say the picture shows nothing. Masks and keys of pictures the glob does not
choose are not read. Two chosen pictures with one stem raise.

**A box** is `[x1, y1, x2, y2]` in pixels of its picture, 0-based, the far corner exclusive: it covers the columns
x1 to x2 - 1 and the rows y1 to y2 - 1. This is measured, not assumed: in all 100,000 pictures of the ten zips
the box is exactly the extent of the mask's foreground, `[min x, min y, max x + 1, max y + 1]`. So the box plane
is 1 on the upright rectangle around what the mask plane marks, a filled rectangle and not an outline of the
object. A value that is not four whole numbers, none negative, with x1 < x2 and y1 < y2, raises at open, as do a
key that appears twice and a document that is not one object; a box that reaches beyond its picture raises when
its plane is read. Nothing is clipped.

**A mask** is an 8-bit grey PNG that holds 0 and at most one other value (0 and 255 in all 100,000 here); it is 1
where the file is not 0. More values raise, with them. A mask that is 0 everywhere is a plane of zeros, as the
file says (none here). It must have its picture's height and width, which every read of a mask plane checks
against the picture's header.

**Every plane is a canvas.** The pictures differ in size and an array has one shape, so a picture sits unchanged
in the centre of its plane, at row `(height - h) // 2` and column `(width - w) // 2`, and the rest is 0. Its mask
and its box are moved by the same offset. Nothing is cropped or resampled; a picture larger than the canvas
raises when read.

**Files.** Pictures are 8-bit PNGs of colour type RGB or grey, masks 8-bit grey; any other PNG (16-bit, palette,
alpha, a transparent colour) raises, saying what it is.

## Params

The raw and its labels take the same params except `array`.

- `array`: `pictures` (raw), `masks` or `boxes` (labels). Without it the error names the three.
- `glob`: fnmatch pattern over the zip's member names for the pictures (`*` also crosses `/`). Without it, or
  when it matches nothing, the error lists the zip's folders, each with its file counts by extension and one file
  name. A glob that also takes mask files raises.
- `masks`: the member name of a picture's mask from the zip's root, with `{stem}` once in the file name and no
  wildcard. Chosen by comparing the file names the `glob` error shows for the pictures' and the masks' folders.
  When a picture's mask is no member, the error names the mask it looked for and lists what the pattern's folder
  holds. Every array takes it, the raw too: it says that each picture has a mask, and the canvas is measured from
  the masks.
- `boxes`: the member name of the JSON, e.g. `pt01/bboxes_pt1.json`. Needed by `array: boxes`; without it, or when
  it is no member, the error lists the zip's `.json` members. The other arrays do not read it (given there, it
  must be a member).
- `canvas`: `[height, width]`. Leave it out once: open then measures the sizes and raises with each size, the
  number of files that have it, and the canvas that holds them all.

No param needs `harness describe`.

## How the canvas is measured

From the masks, not from the pictures. A PNG's size is in its first 24 bytes, and a mask has its picture's size,
so the header of every mask gives the size of every picture. The masks here are about 1 kB each and lie together:
the snippet asks `io` for the blocks of the zip in which the masks start (`io.read_many`, adjacent blocks in one
request) and inflates the first 64 bytes of each. For a zip of 10,000 pictures here that is 11 to 12 MB of masks
in two requests, 13 to 14 MB with the zip's directory, and took 44 s to 5 minutes per zip under Zenodo's rate
limit; the pictures' headers are spread over 2.34 GB, a block each, which did not finish in 20 minutes.

What this rests on is checked where it is used: every read of a mask plane compares the mask's size with its
picture's header, and a picture larger than the canvas raises when it is read. A wrong canvas is an error, never a
shifted plane.

## Requests

The url is the zip, whose server must answer range requests. Open asks `io` for the zip's member names (its
directory, 2.2 MB here, which `io` keeps in the dataset cache) and, for `boxes`, fetches the JSON (106 kB, one
request, kept there too). With
`canvas` given it reads nothing else. A plane fetches the members it needs with `io.fetch`, one request each for
exactly the member's bytes, inflated and checked against the directory's CRC by `io`: the picture (about 230 kB)
for a `pictures` plane; the picture, for its header, and the mask (about 1 kB) for a `masks` plane; the picture
for a `boxes` plane. A picture that the raw has read costs its labels nothing. No read takes the zip.

## Limits

- One zip holds the pictures, the masks and the JSON. A record of several zips is bound as one raw and its labels
  per zip.
- One box per picture, an object keyed by picture file name. COCO files, a JSON per picture and several boxes per
  picture are other snippets' (`png-coco-boxes-zip-canvas-glob-i411`, `png-zip-json-boxes-krokicki-281`).
- Every picture has a mask of its size; a picture set with partial pairing is
  `png-zip-canvas-stem-paired-masks-i947`'s.
- The canvas is measured from the masks' headers. Where masks are large or lie between the pictures in the zip,
  measuring costs as much as reading the pictures' headers would.
- The fill around a picture is 0 in all three arrays and cannot be told from data by its value (37% of a plane
  here, 36% to 37% in each of the ten zips).
- A picture is fetched and decoded whole for any region of its plane; the last plane built is kept.
