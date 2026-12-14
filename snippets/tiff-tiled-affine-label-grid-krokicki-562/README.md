# tiff-tiled-affine-label-grid-krokicki-562

A **label only**: a tiled TIFF / OME-TIFF of ids that lies on **its own pixel grid**, presented on the grid of
the image it annotates through the **3x3 affine matrix** a small text file gives. It exists for deposits that
register several modalities to one segmentation and publish the registration as matrices instead of resampled
files: the example's cell mask (54418 x 51120, 0.2125 um pixels) is rotated by 90 degrees and scaled by 1.18
against its H&E image and by 180 degrees and 2.38 against its PhenoCycler image.

- **urls.** Three files, told apart by their first bytes, in any order:
  - the **mask** TIFF: one 2D page of integer ids, stored in tiles (level 0 of series 0; BigTIFF or classic,
    any compression tifffile decodes). `mask` says which of the two TIFFs it is;
  - the **grid image**: the TIFF of the raw this label pairs with. Only its header is read. Its height and
    width (level 0 of series 0, as `tiff-tiled-http` presents the raw) are the array's shape, and its OME
    `PhysicalSizeX/Y` the voxel size;
  - the **matrix**: a text file of three rows of three numbers, separated by commas, semicolons, tabs or
    spaces. The last row must be `0, 0, 1` (an affine; two rows are taken as one with that row left out).
- **Array.** `yx`, the grid image's height and width, the mask's dtype in native byte order.
- **What a pixel holds.** Grid pixel (row `y`, column `x`) holds the id of the mask pixel nearest to
  `M (x, y, 1)`, where `M` takes a grid pixel to a mask pixel in `(x, y) = (column, row)` order. Pixel indices
  are the coordinates: pixel `k` is the point `k`, and a point is rounded half up to its pixel. The value is
  always one mask pixel's (nearest neighbour), so ids are never mixed or interpolated. A grid pixel whose point
  falls outside the mask is 0. Where the mask is finer than the grid (both examples), mask pixels between the
  sampled ones are skipped; a cell smaller than a grid pixel can be missed.
- **What a read costs.** The mask pixels of the requested box are computed, and only the tiles they lie in are
  fetched by range and decoded (a tile left out of the file, byte count 0, reads as 0). A box is worked through
  in blocks of 1024 x 1024 grid pixels; decoded tiles are kept (up to 128 MiB) for the next block and read.
  `access` is `chunk`. A server without Range has the files staged whole (`access` `file`).
- **Voxel size.** The grid image's (the array is on its grid), from its OME-XML, with the unit the file names
  (the example writes `cm`); `None` when the grid image is not OME or does not state it. The mask's own OME
  pixel size is not used: it describes the mask's grid, and the example's (1.0 um) is a placeholder.
- **Retries.** Steps that make requests are tried again on the HTTP client's transport errors and 429/5xx.

## Params

- `mask` (must be set): which TIFF url holds the ids, as the url or a part of it that only that url contains,
  e.g. `mask-cutout.ome.tif`. Without it, or with a value that fits both TIFF urls or neither, `open_array`
  raises and lists both TIFFs with their axes, shape and dtype; the integer 2D one is the mask.
- `maps` (default `grid-to-mask`): the direction the file's matrix is written in. `mask-to-grid` has its
  inverse used.
- `order` (default `xy`): whether the file's matrix multiplies `(x, y, 1)` or (`yx`) `(row, column, 1)`.

How `maps` and `order` are chosen: nothing in a matrix file states either, so they are settled on the pixels.
The scale gives the direction when the pixel sizes are known (a matrix that scales by 1.18 goes from 0.25 um
pixels to 0.2125 um pixels). A reading that puts no pixel of the grid inside the mask is refused at open, with
the share of the grid that each of the four readings puts inside; a share above 0 proves nothing, and the
proof is the outlines lying on their objects in `harness preview`'s overlays. None of this needs
`harness describe`.

## Known limits

- One 2D mask page of integer ids; no channels, no z, no float masks, no stripped pages.
- An affine only (last row 0, 0, 1). No projective matrices, no chained transforms, no displacement fields.
- The matrix is applied as the deposit gives it. A registration error in it is in the labels.
- A read of the whole plane decodes every tile it maps to and returns billions of pixels; callers ask for boxes.
- The mask's pyramid levels are not used: a strongly reducing matrix samples level 0 sparsely and still
  fetches every tile it touches.
- Zip members were not tested.

## Example

`examples/zenodo-15757766-phenocycler-he-cell-masks-cutout.yaml` (Zenodo 15757766): raws
`he-cutout.ome.tif` (`cyx` 3 x 41590 x 44853 uint8, 0.25 um) and `if-cutout.ome.tif` (39 x 22553 x 21139
uint8, 0.5065 um), both read by `tiff-tiled-http`; the label is `mask-cutout.ome.tif` (54418 x 51120 uint32
instance ids, 512 x 512 LZW tiles), once on the H&E grid through `he-matrix.csv` and once on the PhenoCycler
grid through `if-matrix.csv`.

Neither the direction nor the coordinate order of the matrices is documented. Both were settled on the data,
through this snippet, for both images:

| reading | H&E: labels on tissue (IoU, whole image at 1/32) | H&E: 1024 px crops in tissue | mIF: labels on DAPI > 10 (IoU, 1/16) | mIF: 1024 px crops, corr(label > 0, DAPI) |
|---|---|---|---|---|
| `grid-to-mask`, `xy` (default) | 0.39 | 498 to 805 cells, corr with haematoxylin 0.39 to 0.51 | 0.47 | 0.26 to 0.54 |
| `grid-to-mask`, `yx` | 0.00 | no label | 0.20 | -0.04 to 0.03 |
| `mask-to-grid`, `xy` | 0.00 | no label | 0.00 | no label |
| `mask-to-grid`, `yx` | 0.00 | no label | 0.00 | no label |

In overlays of the default reading the outlines enclose the H&E nuclei, the DAPI nuclei and the membrane
channels of the PhenoCycler image; with `yx` the outlines on the PhenoCycler image are a cell pattern that
ignores the nuclei (a 180 degree matrix is almost its own transpose, so the labels still land on tissue). The
scales agree with the default too: 0.25 / 1.1766 and 0.5065 / 2.3837 are both 0.2125 um, the Xenium pixel.

A small residual remains in the deposit's own registration: the correlation of the labels with the nuclear
signal is highest with the labels moved by about (4, -1) pixels (y, x) on the H&E grid and (1, -3) on the
PhenoCycler grid, 1 to 1.5 um, the same direction on the mask for both images. It raises the correlation by
0.004 to 0.036 and is a fraction of a nucleus; the snippet applies the matrices as given and does not correct it.

`harness smoke` on the binding fetched 8.6 MB. Opening one label costs 3 to 4.3 MB (the two headers and the
mask's tile offsets), and a 256 x 256 read on the H&E grid 3 MB (the 1 MiB blocks of its one to four tiles).
A `harness crop --n 6` made 3 crops in 53 s and 59 MB: tissue covers under 2 % of either image, so most
draws are rejected as empty.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
