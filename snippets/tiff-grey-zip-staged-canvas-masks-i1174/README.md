# tiff-grey-zip-staged-canvas-masks-i1174

Single-page grey TIFFs of differing height and width in a zip that is staged whole, one image per z plane on a
canvas; and masks among them, checked against the images they were drawn on.

## Why the zip is staged whole

An array has one shape, so a set of images of differing size needs the largest height and width before anything
is read. In `EMViR_dataset.zip` every member is deflated, and each TIFF keeps its tags after its pixels, so the
size of one image costs its whole member: one request per file. Against Zenodo's rate limit the canvas snippets
that read members one by one measured 69 of 157 images in 20 minutes.

This snippet asks for the zip itself, `io.fetch(<zip url>)`, once. Every member is then read from the staged
file. The job's byte cap has to hold the zip (4.02 GB here): a zip larger than the cap raises `BudgetExceeded`
before anything is asked for. For a zip whose images can be measured by range (stored members, or tags in a
TIFF's first bytes), a snippet that reads members is cheaper.

## What it reads

Each url names one zip, a plain URL (no `::`). `glob` chooses its members; every match is one z plane. Each file
is a TIFF of one page, one sample a pixel, 8 or 16 unsigned bits, photometric MINISBLACK, of any compression
tifffile decodes (LZW with a horizontal predictor in the tested set), in strips or tiles.

| | |
|---|---|
| `axes` | `zyx`; z is there for one image too |
| `shape` | (files, canvas height, canvas width) |
| `dtype` | uint8 when every file is of 8 bits, uint16 when some are of 16; values unchanged. With `values`: uint8 when every listed value is at most 255, else uint16 |
| `voxel_size_nm` | None: the files of one array need not share a pixel size |
| `access` | `plane`: any region of a plane costs inflating its member |

**Order.** Planes are ordered by base name (the member name after its last `/`) without its extension, digit runs
comparing as numbers (`a_9_0` before `a_10_0`). Two arrays whose files have the same base names are in the same
order, which is how a mask folder pairs with its image folder plane for plane.

**The canvas** is the largest height and the largest width among the files `glob` chooses. Open reads them from
every file's tags: each member is inflated from the staged zip (zipfile checks its CRC) and no pixel is decoded.
An image of h x w sits unchanged at row `(height - h) // 2` and column `(width - w) // 2` and the rest of the
plane is 0. Nothing is cropped or resampled.

**Masks and their images.** `pictures` on a mask array is the `glob` of the images. Open then fails unless both
patterns choose the same base names (it names the masks without an image and the images without a mask) and
every mask is of its image's height and width (it names the pairs that differ, with both sizes). The two canvases
are then the same and a mask lies on its image pixel for pixel.

**Mask values.** `values` lists every value the masks store. When rows of a file are read and hold another value,
`read` raises with the values and their pixel counts. `values: []` makes open decode every mask and fail with
the list.

**Reading.** `read` inflates the member of each plane the region touches (a plane whose image lies outside the
region costs nothing) and decodes the strips that hold the rows asked for, not the page: the tested files have 2
to 8 rows a strip. A tiled page is decoded whole. The last member inflated is kept.

A file that is not such a TIFF (RGB, several pages, floats, not a TIFF at all) fails open: the error counts them
and says what the first five are.

## How the params are chosen

None needs `harness describe`; each is chosen from this snippet's own errors.

- `glob`: bind without it. The error lists the zip's file counts by folder and extension, read from the zip's
  directory (one read of its tail) before anything is staged. Anchor the pattern at one folder
  (`EMViR_data_set/val_images/*.tif`): a pattern over two folders that hold the same base names raises with
  both names.
- `pictures`: on every mask array, the `glob` of the raw array it pairs with.
- `values`: bind the masks once with `values: []` and take the list from the error: each value, the number of
  files and pixels that hold it and, for a value only some files hold, the first of those files.

## Known limits

- The whole zip is fetched whatever the glob chooses, and every open inflates the members its patterns choose to
  read their tags (within one process a member is inflated once for that, whichever array asks first).
- One grey image per file: no RGB, no palette expansion (a ColorMap beside MINISBLACK is not applied), no
  multi-page TIFF, no floats, no 1-bit masks.
- One canvas holds every file of an array, so a set whose sizes differ widely is mostly fill: in the tested
  train split the images are 324 to 7471 pixels a side and cover 9.2% of their planes (val 26.6%, test 18.7%).
  The fill is 0 in the raw and in the masks; what is cropped from a plane is the harness's choice.
- Images are centred. A set whose masks are of another size than their images is not read; with `pictures` it
  raises at open instead of pairing them apart. Without `pictures` nothing ties a mask to its image but the
  order of the names.
- `values` is checked on the rows that are read: a file with an unlisted value raises when a crop reaches it,
  not at open. `values: []` reads them all.
- `pictures` chooses among the members of the array's own zips. A url is a plain zip, not a zip nested in
  another.
- The file's class (here the virus family, the prefix of the file name) is not read.

## Tested on

`zenodo-13949331-emvir-respiratory-viruses-em`: `EMViR_dataset.zip` (4,018,443,074 bytes, 2,168 members, all but
one deflated), staged whole in 23 minutes through Zenodo's rate limit. Every file is a single-page grey uint8
TIFF, LZW with a horizontal predictor, square, in strips of 1 to 25 rows, its tags after its pixels.

| split | files | shape of raw and label |
|---|---|---|
| train | 762 + 762 | [762, 7471, 7471] |
| val | 157 + 157 | [157, 4137, 4137] |
| test | 165 + 165 | [165, 5158, 5158] |

With the zip staged, `harness smoke` opens the six arrays in 24 s (the val pair alone in 9 s). The names and
sizes of all 1,084 pairs agree. The masks are not binary as the record has it from one sample: each stores 0
and one class id that follows the virus family of its file name (1 adeno, 2 corona, 3 orthomyxo, 4 paramyxo),
which `values: []` listed and `values: [0, 1, 2, 3, 4]` now states.
