# jpeg-png-zip-mat5-cell-click-points-i1677

Reads the photographs of a zip and the clicks that players of a crowdsourcing game made on them, as the
TuberSpot deposit stores them (zenodo 6407153, `Tuberspot_data.zip`):

```
dataset/images/<group>/<stem>.png|jpg     the photographs (PNG RGBA or JPEG RGB, two sizes)
dataset/clicks/<group>/<stem>.mat         one MATLAB v5 MAT-file per photograph
```

- **Raw** (no `tables`, no `points`): the images that `images` matches, one per z plane in member name order,
  R, G, B as the c axis: `zcyx`, uint8. A file is a PNG or a JPEG by its first bytes, never by its name. 8-bit
  RGB and RGBA PNGs and 8-bit three-component JPEGs are read; anything else raises, naming the file.
- **Label** (`tables` and `points`): the same planes, `zyx`, uint16: 0, and at the pixel of each kept click the
  number of its row in its .mat file.

`access` is `plane`: a plane is one deflated file, decoded whole. The url is the zip itself; the patterns for
the files inside it are params. No glob urls.

## The click tables

Each .mat holds one variable (`clicks_analisis`), a cell array of about 117 x 1 cells, one cell per gameplay.
A cell is empty or a real table of n rows and 3 columns: x, y and a code. The snippet parses the MAT-file
itself (compressed and plain elements, cell arrays of numeric arrays stored in any of MATLAB's narrowed types)
and refuses a variable that is not a cell array, or a cell that is neither empty nor n x 3, with what it found.

The deposit documents neither the code nor the coordinates (no README in the zip, nothing in the Zenodo
description), so the binding states both and its reasons say why.

### ids

A click's id is the number of its row in its file, counting the rows of all cells in file order from 1. It is
the same whatever `codes` keeps. Of two kept clicks in one pixel the earlier row is painted. A file of more than
65535 rows raises.

**These are raw clicks of many players, not objects.** About 115 gameplays clicked each image, so a bacillus
carries a cloud of some dozens of single pixels, each with its own id, a few pixels apart. The deposit holds no
consensus or expert positions; the paper derives them by clustering the clicks of a quorum of players.
`segmentation_type: instance` is the nearest type to numbered points.

### `codes`: which rows are marked

Leave `codes` out (or name a value the files do not hold) and the error lists every value of column 3 over the
array's tables, with the number of its rows, of the files it is in, and of its rows that only repeat the x, y
of the row after them. What follows was measured on the 24 tables of zenodo 6407153 (28765 rows); it is an
observation, not documentation. A gameplay uses one of three sets of codes:

| code | rows | what was measured |
|---|---|---|
| 77 | 13677 | clicks the game accepted: 99% lie within 40 px of four other code 77 clicks, and the stain of a bacillus peaks at them (Origin, below) |
| -77 | 7763 | clicks the game rejected, in the same gameplays as 77: 15% lie within 40 px of such a cluster, no stain peak |
| 88 | 6575 | every click of gameplays that hold no other code (no verdict): 87% lie within such clusters |
| 1, 2, 5, 10 | 574 | clicks at the clusters (99%) in gameplays of a third kind; the value belongs to the object clicked (the same object has the same value in every gameplay) |
| 1000, 10000 | 86 | the other clicks of those gameplays, away from the clusters (as -77) |
| -100, -200, -500, -1000 | 90 | not clicks of their own: 88 of the 90 repeat the x, y of the row after them (a 1, 2, 5 or 10) |

The tested binding keeps `[77, 88, 1, 2, 5, 10]`: the clicks a game accepted and those of the games that gave
no verdict. To mark every click of every player, add -77, 1000 and 10000.

### `origin`: where x and y are counted from

`bottom-left`: x to the right from the image's left edge, y **upwards from its bottom edge**; a click is in row
`floor(height - y)`, column `floor(x)`. `top-left`: y downwards from the top edge, row `floor(y)`.

The coordinates fit the image either way, so the files cannot tell, and the snippet has no default. For zenodo
6407153 it is `bottom-left`, measured on all 24 images: the mean of (red minus green), the colour of a
Ziehl-Neelsen stained bacillus against the blue counterstain, was taken at every offset up to 40 px from the code
77 clicks. With `bottom-left` it peaks within 3 px of the clicks in 17 images and within 10 px in 22, PNG and
JPEG alike (the other two have few clicks on a faint object); with `top-left` it peaks within 10 px in none.
Crops around the clicks of four images show the stained rod at the click with `bottom-left` and none with
`top-left`. The pair that `pairs` names (Im_81.mat on Suly_81.jpg) peaks within 3 px. Whether a coordinate is a pixel corner or a pixel centre (half a pixel) cannot
be told from clicks this imprecise; the corner is taken.

### `outside`

A kept click outside its image raises, with their number and the first of each table, so that a wrong origin,
pairing or size is not painted silently. In zenodo 6407153 nine rows (eight of code -77, one of code 88, never
more than two per image) have y between 3756 and 4111 on images 2448 high. `outside: drop` leaves such rows out;
the tested binding drops one click (Im_77.mat, cell 17, row 1).

## Pairing images and tables

An image takes the table whose folder has the same name as the image's folder and whose file name without
extension equals the image's (`images/+10/Im_49.png` and `clicks/+10/Im_49.mat`). An image of the array without
a table raises, listing those images and the tables no image takes; `pairs` then names them. In zenodo 6407153
that is one pair, `dataset/images/+10/Suly_81.jpg` with `dataset/clicks/+10/Im_81.mat`.

A raw and a label with the same `images` and `size` hold the same images in the same order.

## Params

| param | for | how it is chosen |
|---|---|---|
| `images` | raw, label | the folder pattern of the images; without it the error lists the zip's folders and their file counts |
| `size` | raw, label | `[height, width]`; without it, where sizes differ, the error lists each size, its number of images and its first image. One raw and one label per size |
| `tables` | label | the folder pattern of the .mat files, from the same listing |
| `points` | label | the variable; `tables` without it (or a wrong name) lists the variables of a .mat with their classes and what their cells are |
| `pairs` | label | from the error that lists images without a table and tables without an image |
| `codes` | label | from the error that lists the values of column 3 (above) |
| `origin` | label | `bottom-left` or `top-left` (above); not decidable from the tables alone |
| `outside` | label | `drop`, after the error has shown that the clicks outside are few |

None of them needs `harness describe`.

## What is read

`open_array` reads the zip's directory and the header of every image `images` matches (the first bytes of each
member, through the 1 MiB blocks the harness caches); a label also reads the tables of its images, 2 to 57 KB
each. `read` inflates and decodes the image of each plane it is asked for (1 to 2.6 MB) and returns the region;
a label's `read` costs no bytes. The last plane is kept, so the boxes and channels of one plane cost one
decoding.

## Limits and quirks

- A PNG's alpha sample is dropped and the stored R, G, B are given. In zenodo 6407153 alpha is 255 everywhere
  except in `dataset/images/fakes/Im_28_f.png`, whose four leftmost columns are stored transparent black
  (alpha 0, R = G = B = 0); they read as black, like the surround of the microscope's field.
- JPEGs are decoded as stored; EXIF orientation is not applied. The clicks were measured against the stored
  orientation (above).
- Grey, palette and 16-bit PNGs, and grey or CMYK JPEGs, raise.
- One zip per array, read by range (or staged whole where the server gives no ranges).
- Nothing is padded or resampled: images of several sizes are several arrays.

## Voxel size

`voxel_size_nm` is None. The photographs were taken with a smartphone on a microscope eyepiece; neither the
image headers nor the tables nor the record state a pixel size or a magnification.
