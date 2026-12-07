# mat5-outline-struct-tiff-grid-krokicki-38

Reads **hand-drawn cell outlines kept as a MATLAB struct array** in a v5 MAT-file and fills them onto the pixel
grid of the images they were drawn on, as instance ids. It exists for the ground truth of O'Brien et al. 2017
(fission yeast phase images, Kent Data Repository item 24): each image folder holds one
`GroundTruthStructure.mat` with one variable

```
frame          struct 1 x N, one entry per image of the folder
  .cell        struct 1 x n, one entry per cell of that image
    .spcv      double 2 x K, the points the cell's closed outline was drawn through
```

The MAT-file is parsed in the snippet with `numpy`, `struct` and `zlib` (`scipy` is not on the allowlist):
the 128-byte header, then one element per variable, `miMATRIX` or a zlib-compressed `miCOMPRESSED`, struct
arrays read through element by element. That is what MATLAB's `save` writes with `-v6` and `-v7`. A `-v7.3`
file is HDF5 and is refused.

- **URLs.** One MAT-file (a name ending in `.mat`) and the images of its frames, as a glob over a zip's members
  (`<zip url>::<glob>`) or an HTTP directory, or listed one by one; plain URLs and zip members both work. The
  images are TIFFs. They give two things only: how many there are, which must be `frame`'s length, and the y
  and x size of the first, which is every plane's shape. No image pixel is used. A deflated member is staged
  whole with `io.fetch` (the raw's reader stages the same file, so it is fetched once).
- **Which image a frame belongs to.** Frame k is the k-th image in the order of the urls, each glob sorted by
  name, which is the order `image-tiles-glob` stacks the same glob in. So give this snippet the raw entry's glob
  and plane z of the label is the annotation of plane z of the raw. Sorted by name means `Phase1, Phase10,
  Phase11, ..., Phase2, ...`, not numeric order; that is how these files were written (see below).
- **Axes and values.** `zyx`, one plane per frame (`yx` for one image), `uint16`. A pixel holds i, the 1-based
  position of the cell in `frame(k).cell`, where cell i's outline encloses the pixel's centre (even-odd rule),
  and 0 elsewhere. Where two outlines overlap, the later cell is kept. A frame without cells (`cell` empty) is
  an empty plane; a cell without points keeps its number and fills nothing.
- **Coordinates.** Row 1 of `spcv` is x (column), row 2 is y (row), in MATLAB's 1-based pixel coordinates: the
  centre of pixel `[r, c]` is at x = c + 1, y = r + 1. An outline reaching past the image is clipped; one lying
  wholly outside it raises at open, since that means the wrong images were named.
- **`curve`** (the only param, optional). What closed curve the points stand for:
  - `spline` (default): the curve MATLAB's `cscvn` draws through the points, a parametric cubic spline whose
    parameter runs with the square root of the chord length. It is periodic when the last point repeats the
    first, natural otherwise (the ends are then joined by a straight line), and has a corner where a point is
    given twice in a row. The field's name is that of `getcurve`'s output, `[xy, spcv] = getcurve`, which is
    `cscvn(xy)`; nothing in the dataset documents the curve, so this was checked against the images (below).
  - `polygon`: straight lines between the points. It cuts the rounded cell ends short.

  Choose `polygon` only when the points are known to be a polygon's vertices; the difference is a few percent of
  a cell's area when the points are close together and more when they are few.
- **Errors name what the file offers.** A file without a variable `frame` raises with the names, classes and
  dimensions of the variables it holds; a `frame` or `cell` that is not a struct with the expected field raises
  with its class, dimensions and field names; an `spcv` that is not a real 2 x K array raises with its class and
  dimensions; a `frame` whose length is not the number of images raises with both numbers.
- **Open.** `open_array` reads the MAT-file whole (the four here are 19 to 119 kB) and the first image's header.
  Nothing is filled until `read`.
- **Read.** `read` fills the cells of the frames it is asked for, each cell in its own bounding box, and returns
  the region. The last frame filled is kept, so further patches of a plane cost nothing.
- **Access:** `plane`. **Voxel size:** `None`; the MAT-file has no calibration.

## Known limits

- The variable and field names are fixed: `frame`, `cell`, `spcv`. Outlines kept under other names need
  another snippet.
- Little-endian files only (endian indicator `IM`).
- The spline is the snippet's own implementation of what `cscvn` documents, not MATLAB's code. It was checked
  against an independent implementation and on a circle (12 points on a radius of 30 px: at most 0.006 px off),
  not against MATLAB output. Two of the 1,492 cells here have a point given twice; they are drawn with a corner.
- Instance ids number the cells of one frame; the same id in two planes is not the same cell.
- Overlapping outlines lose pixels to the later cell, so an id can have more than one connected component where
  a neighbour's outline crosses it (one id of 49 on the 20 planes `harness describe --binding` measured).
- The images must all have the first one's size; that is the raw reader's check, not repeated here.
- Only the count and first header of the images are looked at: this snippet cannot tell whether the urls name
  the right images in the right order beyond that. The example's `reasons` say how the order was checked.

## Example

`examples/kent-24-fission-yeast-phase-segmentation.yaml`: four folders of single-page `uint16` TIFFs in one
zip (every member deflated), read by `image-tiles-glob-krokicki-9`, each with its `GroundTruthStructure.mat`
(`MATLAB 5.0 MAT-file, Platform: PCWIN64`, one compressed variable):

| folder | images | shape (y, x) | cells | cells per frame | points per cell |
| --- | --- | --- | --- | --- | --- |
| `100x_oil_QuantEMa` | 70 | 512 x 512 | 242 | 1 to 9 | 9 to 26 |
| `100x_oil_QuantEMb` | 49 | 512 x 512 | 160 | 1 to 9 | 11 to 33 |
| `100x_oil_Zyla` | 200 | 1024 x 1024 | 887 | 1 to 23 | 10 to 32 |
| `60x_air_Zyla` | 100 | 2048 x 2048 | 203 | 1 to 6 | 7 to 19 |

No frame is without cells, every `spcv` is a `double` 2 x K array, and every outline ends on its first point.
The coordinates are multiples of a screen pixel (512/765 px in the QuantEM folders), i.e. clicked points.
Neither the record nor the dataset's readme says which image a frame belongs to, which row is x, or what curve
the points stand for, so each was measured on the images (all 119 QuantEM images, 13 of `100x_oil_Zyla`, 8 of
`60x_air_Zyla`). The score of an outline on an image is the image's gradient magnitude along the outline, in
units of the image's mean gradient: about 1 for an outline that has nothing to do with the image.

- **Frame order.** Every frame of `100x_oil_QuantEMa` was scored on every image of its folder. The frame's best
  image is the one at its position in sorted name order for 69 of 70 frames (frame 2 is `Phase10.TIF`, frame 12
  is `Phase2.TIF`); frame 64 scores 10.0 on its sorted position, `Phase67.TIF`, 11.4 on `Phase19.TIF`, a second
  image of the same cells, and at most 3.4 elsewhere. `100x_oil_QuantEMb` holds `Phase2` to `Phase50` (there is
  no `Phase1`), and all 49 frames score best on the image at their sorted position (frame 1 is `Phase10.TIF`).
  In the Zyla folders the names are zero-padded and each sampled image was scored against every frame: all 21
  score best with the frame of their position (1.9 to 11.0, against a median of 0.9 to 1.0 over all frames).
- **x and y.** With row 1 as x the mean best score is 14.8 (`QuantEMa`) and 19.7 (`QuantEMb`); with the rows
  swapped it is 4.9 and 5.0 and the best image follows no order.
- **Curve.** Mean score along the `cscvn` spline, the polygon, and a quadratic B-spline that takes the points
  as control points: 2.71, 2.68, 2.65 on `QuantEMa`; 3.29, 3.09, 2.95 on `QuantEMb`; 0.57, 0.51, 0.48 on
  `100x_oil_Zyla`. The spline scores higher than the polygon in 55%, 81% and 81% of the cells. On the 8 images
  of `60x_air_Zyla` (transmitted light, where the points lie on the inner side of a dark band and not on a
  gradient) the three score 0.71, 0.73, 0.76, which decides nothing; drawn on the image, the spline follows the
  rounded cell ends that the other two cut off. The spline's cells are larger than the polygon's by a median
  3.8%, 3.3%, 4.2% and 11.3% in the four folders.
- **Through the snippet, all 419 planes.** Every cell of every frame is present in its plane (1,492 ids, none
  missing). With `curve: polygon` the planes equal an independent fill of the same points pixel for pixel. Region
  reads equal the same region of whole-plane reads. Outlines overlap on 783, 1,377, 1,707 and 363 pixels in the
  four folders, kept by the later cell. In the QuantEM folders the labelled pixels are darker than their image's
  mean by 0.30 and 1.13 standard deviations on average, and the ring 2 to 4 px outside the labels (the phase
  halo) brighter by 1.06 and 3.09.
- `harness smoke`, `crop --n 4`, `verify` and `preview` pass apart from `verify`'s "crop.json has no licence"
  (the issue's record block carries none); in the preview and overlays looked at, the outlines lie on the cells.

The MAT parsing was also tested on files written for the purpose (compressed and not, values stored as narrower
integer types, small data elements, char, cell and numeric variables ahead of `frame`, empty frames and cells,
and each refusal above); those tests are not part of the snippet directory. The example binding's
`snippets_commit` is the commit before this snippet's own (a binding can't name the commit that adds it); a
binding written by the worker names a commit that contains the snippet.
