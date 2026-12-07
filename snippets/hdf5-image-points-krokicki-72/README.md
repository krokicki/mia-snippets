# hdf5-image-points-krokicki-72

Reads the **2-D image datasets** of one HDF5 file, and, as a label, the **(N, 2) points tables** stored beside
them, marked on the grid of the image each belongs to. Written for the Foundry *atom-locating benchmark*
`wei_atom.h5` (233,921,879 bytes, one plain URL, Range honoured, every dataset contiguous and uncompressed):

```
raw/0000 .. raw/0298        the images: 256 float64, 43 uint16; 15 shapes from 200x180 to 1024x1024
coords/0000 .. coords/0298  (N, 2) float64, one row per atom column: x, y in pixels of raw/NNNN; 27 to 3767 rows
imgs/0000 .. imgs/0298      uint8, raw/NNNN stretched to 0..255 for display
metadata/table              a pandas (PyTables) frame, one row per image: key, pixelsize_pm, Type, ...
```

A points table holds positions, not pixels: it says where an atom column's centre is, not which pixels it
covers. `hdf5-zip-member` returns it as stored (`[647, 2]`), which is no label.

## Urls

One: the HDF5 file, a plain URL. Nothing else is read.

## The array

- **Raw form** (no `points`). `key` names one image dataset, read as `yx`, or is a pattern that stands for
  several, stacked as `zyx` in name order (`yx` when one is left). Rows are y, columns x. Values and dtype are
  the dataset's (in native byte order); nothing is cast or scaled. z is not a spatial axis: every plane is an
  image of its own.
- **Label form** (`points` given). The same shape as the raw form of the same `key`, `shape`, `dtype` and
  `pixel_size_pm`, so plane k of both is the same image. `uint16` (`uint32` from 65,536 points in one image).
  0 is background; the point of row `k` of the image's table holds `k + 1`, its 1-based row number. Ids restart
  in every image. Background means "no marked centre here": every pixel of an atom column but one is background.
- **Voxel size.** `metadata/table` is a pandas frame stored by PyTables: a compound dataset whose fields
  (`values_block_0`, `values_block_1`) each hold several columns, the column names of field `F` being a pickled
  list in the attribute `F_kind`. PyTables pickles with protocol 0, which is text with one `V<name>` line per
  item; the snippet reads those lines and **unpickles nothing**. The image named `NNNN` (the last component of
  its path, for `raw/NNNN` and `imgs/NNNN` alike) takes the `pixelsize_pm` of the row whose `key` is `NNNN`:
  picometres per pixel, reported as nm (÷ 1000) for y and x. `None` when the file has no such table, the
  table lacks either column, there is no row for the image, or the value is not a positive number. That
  the unit is pm per pixel was checked: the median nearest-neighbour distance of the points times `pixelsize_pm`
  is 261 to 285 pm on the SrTiO3 [001] images (Sr to Ti-O column: 276 pm) and 176 to 185 pm on the WS2 [0001]
  images (W to S2 column: 182 pm), at pixel sizes from 10 to 50 pm (every twelfth image was sampled).
- **Access.** `plane` for contiguous datasets and for every label; `chunk` when an image dataset is chunked.
  A single `key` is opened with `io.open` and h5py's file-object driver: the headers on the way to the dataset,
  the table and the rows asked for are fetched in `io`'s 1 MiB blocks (7.4 MB to open `raw/0000` and its label
  and read one patch of each). A server without Range has the file staged whole (`NeedsFetch`).
  **A pattern stages the whole file** with `io.fetch`, once: the shape and dtype of a dataset are in its object
  header, h5py's writers put each header beside its data, and so the headers of `raw/*` lie all through the
  234 MB; reading them by range would fetch nearly every block anyway. The harness's `fetch` and `stage` stage
  every binding URL whole in any case, and a single `key` then reads from that copy.
- `read` returns the region it is asked for: a hyperslab of the dataset, or the points of that box painted.
  Nothing is kept between reads but the points' pixels, read at open (2 MB for all 299 tables).

## Where a point goes

| pixel index | from | |
|---|---|---|
| column `x` | `floor(table[k, 0] + 0.5)` | column 0 is x |
| row `y` | `floor(table[k, 1] + 0.5)` | column 1 is y, counted from the first stored row; no flip |

The file does not say this (its datasets have no attributes); it was measured on all 299 pairs:

- **x is the column and y the row, unmirrored.** The raw, as z-scores, averaged over the marked pixels:
  1.84 on `raw/0144` read this way, against −0.01 with x and y swapped, 0.03 with y mirrored and −0.04 with x
  mirrored; 2.20 against 0.07 and 0.25 (mirrored) on the 1024x600 `raw/0255`, where a swap does not even fit.
  With the raw smoothed over 5x5 pixels, the marked pixels are brighter read this way than under any of the
  other three readings on all but 13 images: the ten of the first defect below, two whose lattice is as bright
  one way as the other (`raw/0078`, a square lattice, and `raw/0187`, sampled at 50 pm), and `raw/0218` (the
  second defect below).
- **Whole numbers are pixel centres.** The intensity-weighted centroid of the 7x7 window around each point,
  with pixel `i` centred at `i`, lies a median (−0.03, −0.01) pixels (y, x) from the point over the 299 images,
  and within 0.15 pixels on 243 of them. Were pixel `i` to cover `[i, i + 1)` the offset would be 0.5. So a
  point marks the pixel whose centre is nearest, `floor(v + 0.5)`, not `floor(v)`. Two runs of images sit up
  to half a pixel off (`0023`..`0035`, `0112`..`0122`); that is those images' data, not another convention.
- No point of the file falls outside its image under this rule. 47 of the 123,254 points share a pixel with an
  earlier point of the same image; the pixel holds the lower id, so that image's label has one id fewer.

## Params, and how each is chosen

None needs `harness describe`: every choice is listed by the error the snippet raises at open.

- `key` (required). The HDF5 path of one image dataset (`raw/0000`), or the same with an `fnmatch` pattern as
  its **last** component (`raw/*`, `raw/00[0-4]?`), which stands for the members of that group whose names
  match, sorted by name. Every dataset it names must be a 2-D integer or float dataset. A path that does not
  exist raises with the member names of the last group reached (`the file's root has no member 'x'; it holds:
  coords, imgs, metadata, raw`), a pattern that matches nothing likewise, and a group raises with its members.
- `shape` (`[height, width]`), `dtype` (numpy name), `pixel_size_pm` (number, as the table gives it). Optional
  selectors: of the datasets `key` names, keep those of this shape, dtype and pixel size. An array has one
  shape, one dtype and one voxel size, so the datasets left must be of **one kind**. When they are not, open
  fails and lists the kinds, most frequent first, e.g. for `key: raw/*` alone:

  ```
  params.key 'raw/*' selects 299 image datasets of 73 kinds, and one array has one shape, dtype and pixel size.
  Set params.shape, params.dtype and params.pixel_size_pm to one of them (one binding entry per kind), or name
  one dataset in params.key: 108 x shape [256, 256] dtype float64 pixel_size_pm 15 (first raw/0037); 47 x shape
  [256, 256] dtype float64 pixel_size_pm 19 (first raw/0048); ... 1 x shape [1024, 600] dtype uint16
  pixel_size_pm 2.7 (first raw/0255); ...
  ```

  A binding has one raw entry per kind it wants, with the three values copied from that list, and gives only
  the selectors it needs (a file whose images differ only in shape needs only `shape`). Selectors that match
  nothing raise with the same list. Pixel size is part of the kind because it is the stack's voxel size:
  the 256x256 float64 images here range from 3.8 to 60 pm per pixel.
- `points` (optional; makes the array a label). The group that holds one points dataset per image under the
  image's own name: with `points: coords`, image `raw/0000` is marked with `coords/0000`. It may also name the
  one points dataset (`coords/0000`) when `key` names one image. Give the label the same `key`, `shape`, `dtype`
  and `pixel_size_pm` as the raw it pairs with. A path that does not exist, or a group without a dataset for
  one of the images, raises with the names that are there.
- `radius` (optional, pixels, default 0; only with `points`). 0: a point is its one pixel. `r > 0`: every pixel
  whose distance to a point's pixel is `<= r` holds that point's id, a disc `2r + 1` pixels across cut at the
  image's edge; a pixel in reach of several points takes the nearest, the lower id of two equally near. The
  table gives positions and **no size**, so a disc is the binding's choice of a mark that can be seen or
  trained on, not the atom column's extent; a person chooses it, or the record does, not the file. Atom columns
  here are about 5 to 55 pixels apart, depending on the image. A value that is not a whole number `>= 0` raises.

## Refused, at open

- more or fewer than one URL; a missing `key`; a pattern in any path component but the last;
- a dataset named by `key` that is not a 2-D integer or float dataset (the error gives its shape and dtype);
- datasets of more than one kind, or none, after the selectors (above);
- a points dataset that is not an (N, 2) numeric dataset, or has a row that is not two finite numbers;
- a point whose pixel is outside its image: the points are not in pixels of that image (the wrong group was
  paired). The error names the table, the image, its size and the first such row;
- `radius` without `points`.

An image without points (an empty `(0, 2)` table) is an all-background plane, not an error.

## Known limits, and two defects of the tested file

- **`raw/0145` .. `raw/0154` are not the images their points mark.** The ten datasets are byte-for-byte copies
  of `raw/0144`, while `coords/0145..0154` (146 points, identical in all ten) and `imgs/0145..0154` (a series of
  one field at decreasing resolution, `resolution_pm` 93.5 to 295) are another field of view: the raw's mean
  z-score at the points is −0.13 (1.84 for `raw/0144` with its own points) and the raw does not correlate with
  `imgs/NNNN` (0.00; 1.00 for the neighbouring images). The snippet reads what the file holds, so a binding
  must leave these ten raws out; the example does. Their images exist only as the 8-bit `imgs/NNNN`, which a
  binding can read with `key: imgs/014[5-9]` and `key: imgs/015[0-4]` if a person decides they serve.
- **`coords/0218` is about 4 pixels off.** Its points lie about 4 pixels below and to the right of the atom
  columns of `raw/0218`: the raw's z-score at the points is −0.29 where the file puts them and 2.28 with every
  point moved by −4 rows and −4 columns. The snippet marks them where the file puts them.
- A structure test cannot tell a points table from a small image: `key: coords/0000` opens as a 647x2 image.
  The pairing by name is the binding's statement, checked only by the points lying inside the image.
- One file per array, and the points in the same file as the images. Pixel size only from a pandas table at
  `metadata/table` with the columns `key` and `pixelsize_pm`; no other voxel-size convention is read. Images
  with a channel axis (3-D datasets) are refused.
- Only positive slice steps in `read`.
- Zip members and `s3://` URLs go through the same `io` calls but were not tested; `containers` lists `http`.

## Example

`examples/mdf-e73h-3w6n-stem-atom-locating-benchmark.yaml` binds six kinds of `raw/*`, 206 of the 299 images,
each with its label (`points: coords`): 11 x 512x512 float64 at 15.77 pm, and 256x256 float64 at 15 pm (108),
19 pm (47), 15.46 pm (18), 15.77 pm (14) and 21.76 pm (8). `harness smoke` opens the twelve arrays for
233,921,879 bytes (the file, once) and reads a patch of `raw/0000` and its 647 points; `harness crop --n 8`
made 8 crops with 171 to 186 marked pixels each. The label dtype warning is expected (the record gives the
points table's float64). The example's `snippets_commit` is the commit before this snippet's own (a binding
cannot name the commit that adds it); a binding written by the worker names a commit that contains it.
