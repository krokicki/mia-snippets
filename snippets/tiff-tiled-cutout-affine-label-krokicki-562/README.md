# tiff-tiled-cutout-affine-label-krokicki-562

A **cutout kept on the canvas of the slide it was cut from**: a tiled TIFF / OME-TIFF with the size of a whole
slide, whose image is one small block of tiles; every tile around the block is blank padding. The snippet reads
the block, and nothing of the padding. It reads two things, told apart by the number of urls:

- **the image** (one url): the cutout of a tiled image, with the file's axes;
- **a label on the image's grid** (three urls): a mask of ids that lies on **its own pixel grid**, put on the
  image's cutout through the **3x3 affine matrix** a small text file gives. It exists for deposits that register
  several modalities to one segmentation and publish the registration as matrices instead of resampled files:
  the example's cell mask (54418 x 51120, 0.2125 um pixels) is rotated by 90 degrees and scaled by 1.18 against
  its H&E image and by 180 degrees and 2.38 against its PhenoCycler image.

Both are on the same grid, so they pair.

## The cutout

Level 0 of series 0. The cutout is the smallest block of whole tiles (cut at the image's edge) that holds every
tile of the **first page** with data. It is found at open from the first page's tile table and one tile:

- a tile the file leaves out (byte count 0) is blank;
- a writer that pads a canvas stores each blank tile as the same bytes, the fewest a tile compresses to. The
  smallest tile of the page is fetched and decoded (876 bytes in the example); when it holds a single value,
  every tile with its byte count is blank. When it does not, the page has no padding of this kind;
- uncompressed tiles all have one size, which says nothing: only tiles left out are blank.

A file with no blank tiles around its image is read whole, as `tiff-tiled-http` reads it. Array pixel
`(y, x)` is canvas pixel `(y + first row, x + first column)`; the example's first rows and columns are in its
binding's reasons and below.

The other pages (channels) are taken to share the cutout. Each is checked against it when it is first read,
from its own tile table: a page with a tile that is neither left out nor of the blank size outside the cutout
raises, naming the tile, so no data is dropped unseen.

Why the cutout and not the canvas: 98 % of the example's canvas is padding. A crop drawn on it is empty 24
times out of 25, the crop job's 160 draws gave 5 to 7 of 16 crops, and a staged pyramid would be padding too.
What a file's padding is and where its image lies is the file's layout, which the reader knows (SPEC §0); the
harness draws crops on the array it is given.

## The image (one url)

- **Array.** The series with its size-1 axes dropped, y and x those of the cutout; channels stored as pages,
  or an RGB sample axis (`YXS`, `SYX`), are the leading `c` of `cyx`. The file's dtype in native byte order.
- **Read.** Only the tiles that overlap the requested box are fetched by range and decoded, with tifffile's
  per-page decoder (every compression and predictor it knows).
- **Params.** None; a param set on it raises.

## The label (three urls)

- **urls.** Three files, told apart by their first bytes, in any order:
  - the **mask** TIFF: one 2D page of integer ids, stored in tiles (level 0 of series 0). `mask` says which of
    the two TIFFs it is. It is read on its whole canvas, not on a cutout of its own;
  - the **image**: the TIFF of the raw this label pairs with. Its header, the first page's tile table and one
    blank tile are read, for the cutout and the voxel size;
  - the **matrix**: a text file of three rows of three numbers, separated by commas, semicolons, tabs or
    spaces. The last row must be `0, 0, 1` (an affine; two rows are taken as one with that row left out).
- **Array.** `yx`, the image's cutout, the mask's dtype in native byte order.
- **What a pixel holds.** Pixel (row `y`, column `x`) holds the id of the mask pixel nearest to `M (X, Y, 1)`,
  where `(X, Y) = (x + first column, y + first row)` is the pixel's index on the image's **whole canvas**, the
  frame the deposit wrote its matrix in, and `M` takes it to a mask pixel in `(x, y) = (column, row)` order.
  Pixel indices are the coordinates: pixel `k` is the point `k`, and a point is rounded half up to its pixel.
  The value is always one mask pixel's (nearest neighbour), so ids are never mixed or interpolated. A pixel
  whose point falls outside the mask is 0. Where the mask is finer than the image (both examples), mask pixels
  between the sampled ones are skipped; a cell smaller than an image pixel can be missed.
- **What a read costs.** The mask pixels of the requested box are computed, and only the tiles they lie in are
  fetched by range and decoded (a tile left out of the file reads as 0). A box is worked through in blocks of
  1024 x 1024 pixels; decoded tiles are kept (up to 128 MiB) for the next block and read.

### Params (label only)

- `mask` (must be set): which TIFF url holds the ids, as the url or a part of it that only that url contains,
  e.g. `mask-cutout.ome.tif`. Without it, or with a value that fits both TIFF urls or neither, `open_array`
  raises and lists both TIFFs with their axes, shape and dtype; the integer 2D one is the mask.
- `maps` (default `image-to-mask`): the direction the file's matrix is written in. `mask-to-image` has its
  inverse used.
- `order` (default `xy`): whether the file's matrix multiplies `(x, y, 1)` or (`yx`) `(row, column, 1)`.

How `maps` and `order` are chosen: nothing in a matrix file states either, so they are settled on the pixels.
The scale gives the direction when the pixel sizes are known (a matrix that scales by 1.18 goes from 0.25 um
pixels to 0.2125 um pixels). A reading that puts no pixel of the cutout inside the mask is refused at open,
with the share of the cutout that each of the four readings puts inside; a share above 0 proves nothing (the
example's `mask-to-image` opens, and is empty where the image has tissue), and the proof is the outlines lying
on their objects in `harness preview`'s overlays. None of this needs `harness describe`.

## Both

- **Voxel size.** The image's, from its OME-XML `PhysicalSizeX/Y`, with the unit the file names (the example
  writes `cm`); `None` when the image is not OME or does not state it. The mask's own OME pixel size is not
  used: it describes the mask's grid, and the example's (1.0 um) is a placeholder.
- **Access.** `chunk`; a server without Range has the files staged whole (`file`).
- **Retries.** Steps that make requests are tried again on the HTTP client's transport errors and 429/5xx.

## Known limits

- The cutout is the first page's. A file whose pages have data in different places raises at the first read
  of a page that leaves the cutout; it is for `tiff-tiled-http`, on the whole canvas.
- Blank tiles are told by their byte count, after one of them was decoded. A tile outside the block with data
  that happens to compress to exactly the blank tile's size would be left out; inside the block nothing is
  judged, every tile is read as stored.
- Padding of a value other than the writer's fill (white around a brightfield image, say) is not a single
  value in the partial tiles at the image's right and bottom edge. Those tiles count as data and the cutout
  then reaches those edges: more is kept, nothing is lost. The example pads with 0.
- The cutout is of whole tiles: blank pixels inside the block's tiles stay (the example's block has empty
  corners, and a crop there is rejected by the harness's content filter as before).
- Crop boxes are in the cutout's frame. Canvas coordinates are the box plus the cutout's first row and column.
- Tiled pages only, no tiles with depth. The mask is one 2D page of integer ids: no channels, no z, no float
  masks.
- An affine only (last row 0, 0, 1). No projective matrices, no chained transforms, no displacement fields.
  The matrix is applied as the deposit gives it; a registration error in it is in the labels.
- The mask's pyramid levels are not used: a strongly reducing matrix samples level 0 sparsely and still
  fetches every tile it touches.
- Zip members were not tested.

## Example

`examples/zenodo-15757766-phenocycler-he-cell-masks-cutout.yaml` (Zenodo 15757766), all 512 x 512 LZW tiles:

| file | canvas | tiles with data, first page | cutout (rows, columns on the canvas) | array |
|---|---|---|---|---|
| `he-cutout.ome.tif` | 3 x 41590 x 44853 uint8, 0.25 um | 143 of 7216, one block of 11 x 13 | 31744 to 37376, 32768 to 39424 | `cyx` 3 x 5632 x 6656 |
| `if-cutout.ome.tif` | 39 x 22553 x 21139 uint8, 0.5065 um | 49 of 1890, one block of 7 x 7 | 15872 to 19456, 2048 to 5632 | `cyx` 39 x 3584 x 3584 |

The label is `mask-cutout.ome.tif` (54418 x 51120 uint32 instance ids), once on the H&E cutout through
`he-matrix.csv` (`yx` 5632 x 6656) and once on the PhenoCycler cutout through `if-matrix.csv` (3584 x 3584).

Checked against the readers of the whole canvas, on six boxes of each image (corners of the cutout and
random places, random channels): the image's pixels equal `tiff-tiled-http`'s at the box moved by the cutout's
first row and column, and the label's equal those of the same sampling on the whole canvas. All 3 and all 39
pages keep to the cutout, and the 256 pixels of canvas around each block read 0 in the first and last channel.

Neither the direction nor the coordinate order of the matrices is documented. Both were settled on the data,
on the whole canvas of both images (the cutout changes no pixel):

| reading | H&E: labels on tissue (IoU, whole image at 1/32) | H&E: 1024 px crops in tissue | mIF: labels on DAPI > 10 (IoU, 1/16) | mIF: 1024 px crops, corr(label > 0, DAPI) |
|---|---|---|---|---|
| `image-to-mask`, `xy` (default) | 0.39 | 498 to 805 cells, corr with haematoxylin 0.39 to 0.51 | 0.47 | 0.26 to 0.54 |
| `image-to-mask`, `yx` | 0.00 | no label | 0.20 | -0.04 to 0.03 |
| `mask-to-image`, `xy` | 0.00 | no label | 0.00 | no label |
| `mask-to-image`, `yx` | 0.00 | no label | 0.00 | no label |

In overlays of the default reading the outlines enclose the H&E nuclei, the DAPI nuclei and the membrane
channels of the PhenoCycler image; with `yx` the outlines on the PhenoCycler image are a cell pattern that
ignores the nuclei (a 180 degree matrix is almost its own transpose, so the labels still land on tissue). The
scales agree with the default too: 0.25 / 1.1766 and 0.5065 / 2.3837 are both 0.2125 um, the Xenium pixel.

A small residual remains in the deposit's own registration: the correlation of the labels with the nuclear
signal is highest with the labels moved by about (4, -1) pixels (y, x) on the H&E grid and (1, -3) on the
PhenoCycler grid, 1 to 1.5 um, the same direction on the mask for both images. It raises the correlation by
0.004 to 0.036 and is a fraction of a nucleus; the snippet applies the matrices as given and does not correct it.

`harness smoke` on the binding fetched 9.6 MB (the four arrays' headers and tile tables, and one patch).
`harness crop --n 16` made 16 crops, 15 draws rejected as empty, 55.8 MB; on the whole canvas the same job made
7 with 153 rejected, 134 MB.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
