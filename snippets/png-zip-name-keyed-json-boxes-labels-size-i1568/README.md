# png-zip-name-keyed-json-boxes-labels-size-i1568

The boxes that **one JSON member** of a zip gives for every picture of the zip, painted as a label on the planes
of the pictures: `zyx`, uint16, 0 where no box is. A label only. The raw is bound to
`jpeg-png-zip-sizes-glob-i565` with the same url, `glob`, `size` and `staged`, and this snippet chooses its
planes by the same rule, so plane k of the label is plane k of that raw.

## The file

One JSON object keyed by picture file name, extension included. Each value holds the picture's boxes and the
class of each, two lists of one length (the target dict of a torchvision detection set, one per picture):

```json
{"img17_55808x49152.png": {"boxes": [[360, 348, 388, 367], [442, 134, 465, 167]], "labels": [2, 2]},
 "img24_60928x67072.png": {"boxes": [], "labels": []}}
```

- A **box** is four numbers in pixels of its own picture, the near corner first, then the far corner.
- A **label** is a whole number from 1 to 65535. 0 is where no box is.
- Every picture of the array must be a key. A picture with an empty `boxes` list is a plane of 0. Keys of
  pictures the array does not hold are not read.

What raises at open, naming the picture: a picture that is no key, a key that appears twice, `boxes` and
`labels` of different lengths, a box that is not four numbers, a label that is not such a whole number.

## The planes

The members that `glob` matches, sorted by member name as strings, and of them the pictures of exactly `size`
[height, width]; all of them where they share one size. That is how `jpeg-png-zip-sizes-glob-i565` chooses with
`size`. The size of a picture is read from its header (a PNG's IHDR, a JPEG's frame header, told apart by the
first bytes); no picture is decoded. One array holds the pictures of one size, so a set with two sizes is two
raws and two labels.

## How a box is painted

- **Order of the four numbers** (`order`). The file does not say which are x and which y. `xyxy` reads
  `[x0, y0, x1, y1]`, `yxyx` reads `[y0, x0, y1, x1]`; x counts columns and y rows from the top left pixel.
- **The far corner is exclusive.** A box is the columns `[x0, x1)` and the rows `[y0, y1)`: pixel (row y,
  column x) is the square `[x, x + 1) x [y, y + 1)` and a box covers the pixels whose centre lies within its
  corners. For whole numbers that is columns x0 to x1 - 1 and rows y0 to y1 - 1. So a box may end at the
  picture's width or height. This is the one reading in which every box of the tested file lies within its
  picture: there 23 boxes of the 512 x 512 tiles end at 512 and 193 boxes of the 500 x 500 tiles at 500, which
  as the last pixel of a box would lie one pixel past the picture.
- **Nothing is clipped.** A box that reaches past its picture (a negative corner, a far corner beyond the width
  or height) or covers no pixel (a far corner not beyond the near one) makes open fail. The error lists those
  boxes with their picture and says what the other order would give. Every box of the array's pictures is
  checked at open, not when its plane is read.
- **Value** (`ids`). `semantic`: the box's `labels` value. `instance`: the box's 1-based number in its picture's
  `boxes` list, so ids start again in every picture.
- **Overlap.** Boxes are painted largest first by area, so the smaller of two overlapping boxes is on top; of
  two of equal area the later one in the file is on top. A box hidden entirely by smaller ones leaves no pixel.
- **One class** (`label`). Only the boxes of that `labels` value are painted, with the values `ids` gives them.
  With `instance` a box keeps its number among all boxes of its picture, so the arrays of two classes share no
  id on a plane.

## Params and how each is chosen

No param needs `harness describe`'s format parsers: left out or wrong, each raises an error that lists what the
file offers.

| param | chosen from |
| --- | --- |
| `glob` | The raw's glob. Left out or matching nothing, the error lists the zip's folders as patterns with the number of files of each extension, e.g. `'cell_recognition/*.json' (1), 'cell_recognition/*.png' (423)`. It matches pictures only. |
| `boxes` | The member name of the JSON. Left out or no member, the error lists the zip's `.json` members. |
| `size` | The raw's `size`. Left out where the pictures differ, or naming a size no picture has, the error lists every size with its number of pictures and the first of them. |
| `order` | The record, where it says. Left out, the error says for each reading how many boxes of the array's pictures lie within their picture and how many end at its width or height exactly. A reading in which boxes reach past their picture is not the file's. Where the pictures are square both readings fit and the values cannot tell; the pixels can (see below). |
| `ids` | `semantic` for class ids, `instance` for one id per box. Left out, the error lists the `labels` values with their numbers of boxes and the most boxes in one picture. |
| `label` | One value of `labels`, for one array per class. A value no box has lists the values. |
| `staged` | The raw's `staged`. `true` takes the zip whole with one `io.fetch`; the default reads it by range, one request and one 1 MiB block per matched picture for its header. |

### Choosing `order` where the values cannot tell

On square pictures every box fits in both readings. The wrong reading mirrors each box across the picture's
diagonal, so it lies off its object. Bind one reading and look at the label over the raw (`harness crop`, then
`harness preview`): the boxes frame the objects, or they do not.

For the tested dataset the record states no order. Measured on all 423 pictures, the pixels inside the boxes
are darker than their picture as a whole by 58 grey levels (512 x 512 tiles) and 56 (500 x 500 tiles) read as
`xyxy`, by 2 and 4 read as `yxyx`; `xyxy` is the darker reading in 422 of the 423 pictures. The boxes mark cell
nuclei, which haematoxylin stains dark, so the file is `xyxy`. That is also what the `boxes` of a torchvision
detection target are.

## What open and read cost

`open_array` reads the zip's directory, the header of every matched picture and the JSON, and checks every box
of the array's pictures. With `staged: true` that is the whole zip once (202 MB for the tested dataset, which
the raw of the same job stages anyway). `read` touches no file: a plane is painted from the boxes held since
open. `access` is `plane`, as the raw's.

## Known limits

- One url, one zip, one JSON for all pictures. A JSON per picture is `png-zip-json-boxes-krokicki-281` or
  `jpeg-png-zip-instances-json-boxes-i1551`; one box per picture keyed by name is
  `png-zip-canvas-masks-name-box-json-i1372`.
- No canvas: the array holds pictures of one size and pairs with a raw bound with `size`, or with neither
  `size` nor `canvas` where all pictures share one size.
- A key is a file name, so one array holds one folder: two matched pictures of one name in different folders
  raise.
- Boxes that reach past their picture are refused, not clipped. A file with such boxes needs a snippet that
  says what it does with them.
- Whether a box edge inside the picture was meant as inclusive cannot be read from the file. This snippet reads
  every far corner as exclusive, which differs from the other reading by one pixel column and row per box.
- A box is a rectangle around a cell, not its outline: the label says where cells of a class are, not which
  pixels belong to them. Crowded cells give overlapping boxes, of which the smaller is on top.
- The JSON states no pixel size; `voxel_size_nm` is None.

## Tested on

`zenodo-6104336-ccrcc-lymphocyte-cell-boxes` (`examples/`): 329 tiles of 512 x 512 with 21,076 boxes and 94
tiles of 500 x 500 with 5,386 boxes, labels 1 (cells other than lymphocytes, 2,903 boxes) and 2 (lymphocytes,
23,559 boxes), at most 230 boxes in one picture.
