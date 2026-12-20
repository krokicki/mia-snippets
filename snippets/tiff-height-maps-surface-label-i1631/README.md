# tiff-height-maps-surface-label-i1631

Reads **height maps** `z = h(y, x)`, one single-plane grey TIFF per surface, and presents them as **one `zyx`
label on the planes of the stack the surfaces were traced in**: voxel `(z, y, x)` is `i` where surface `i` lies
in plane `z` at `(y, x)`, and 0 elsewhere. `uint8`, one voxel thick. The urls are the maps, one per surface, in
the order of the ids: the first url is id 1. Plain urls or zip members (`<zip url>::<member>`), no glob.

Why it exists: the ground truth of Zenodo 6376566 (Zellige; a Drosophila pupa, E-cadherin-GFP) is four files
`Surface1..4_Ground_truth_Height_map.tif`, float32 OME-TIFF of 1200 x 1200 pixels, for a raw stack of
51 x 1200 x 1200. Each pixel holds the z plane of one surface, 0 where that surface is absent. A TIFF reader
gives four float `yx` images, which smoke refuses as a label (`dtype float32 is not an integer type`,
`label 0 yx [1200, 1200] does not match raw 0 zyx [51, 1200, 1200] outside c`), and the heights are not whole
numbers, so they cannot be cast to ids either.

## How a map becomes voxels

- **Ids.** Surface `i` is the `i`-th url, counted from 1. The binding's order of urls is the class order.
- **Depth.** A height map does not say how many z planes its stack has. The array gets them from `grid`, the
  url of that stack (normally the raw the label pairs with), or from `planes`.
- **A height `v` is plane `floor(v + 1/2) - base`.** The nearest plane; a height midway between two planes
  takes the deeper one (the higher index): 27.5 is plane 28, 27.49 plane 27. Not round-half-to-even, which would
  alternate. One plane per pixel and surface: the surface is one voxel thick and is never thickened.
- **`base`** is the height of the first plane: 0 (default), a height is a plane index, `array[z=v]`; 1, planes
  are counted from 1 as ImageJ numbers its slices, `array[z=v-1]`.
- **No surface.** A height of exactly 0, and NaN, give no voxel.
- **Two surfaces on one voxel:** the later url keeps it (the higher id). Nothing is reported.
- **A height that is no plane of the stack raises at the read** that decodes its row, with the range of the
  heights in those rows and the first offender. It is never dropped or clipped: it means `base`, `grid` or
  `planes` is wrong for the file. (An example is under Params.)
- **Voxel size** is `None`. The maps' own calibration is that of a map image (these state 1 um in x, y and z,
  which is not the stack's 183 nm); the raw's reader reports the stack's.

## Params

- `grid` (str): the url (plain, or `<zip url>::<member>`) of the TIFF z stack the surfaces lie in. **How it is
  chosen:** it is the url of the raw the label pairs with, as the binding's `raw` entry gives it. The array
  takes that file's number of z planes, and open raises unless the maps have its y and x sizes. The stack may
  have channels, not time points. Only its header and IFDs are read, the ones its own reader fetches anyway.
- `planes` (int): the number of z planes, for a stack that is not a TIFF `grid` can name. **How it is chosen:**
  the z size smoke reports for the raw. Not together with `grid`.

  One of the two is needed. Without them open raises with what the maps offer:

  ```
  ValueError: tiff-height-maps-surface-label-i1631: the height maps do not say how many z planes their stack
  has: set params.grid to the url of the TIFF stack the surfaces lie in (the raw this label pairs with, as the
  binding's raw entry gives it), or params.planes to its number of z planes (the z size smoke reports for that
  raw) where it is not a TIFF. The maps: <url 1> is yx [1200, 1200] float32; <url 2> is yx [1200, 1200] float32
  ```

- `base` (int, 0 or 1, default 0). **How it is chosen:** from what the source says about its heights (a plane
  index, or a slice number from 1), and checked on the data, because a wrong base puts every surface one plane
  off without an error unless a height leaves the stack. The check that needs no other tool: a height of
  `planes` exists only in a 1-based map, and with the wrong base a read then raises. A test, not the example:
  the deposit's `Surface1_Zellige_Height_map.tif` (uint16, heights 10 to 50) read with `planes: 50` and base 0:

  ```
  ValueError: <url>: 33184 heights in rows 0..1199 are not a plane of the stack. With params.base 0 a height v
  is plane floor(v + 1/2) - 0, the stack has the planes 0..49 (params.grid or params.planes), and the heights
  of these rows run from 10 to 50 (0 and NaN, no surface, left out); the first is 50 at y 666, x 1199
  ```

  Where both bases fit, as in the example (heights up to 50 in a stack of 51 planes), it is measured against
  the raw; see the example.

`harness describe` is not needed for any of them.

## What it refuses, at open, with what the file has in the message

- a url that is not a TIFF of one grey plane of numbers (a stack, RGB, several pages): the message gives its
  tifffile axes, shape, dtype and pages;
- maps of different y or x sizes, or of other sizes than `grid`: the message lists each map's size;
- a `grid` without exactly one z, one y and one x axis (a single plane, a time series);
- neither `grid` nor `planes`, or both; a `base` other than 0 or 1; no url, or more than 255.

## Reads

`open_array` reads the header of each map and of `grid`, no pixels. A read decodes, from each map, the strips
that hold the rows asked for, each run of strips in one range read, and keeps the planes of those rows, so a
row is decoded once however many boxes and z planes ask for it. `access` is `chunk` when every map is read by
range and stored in strips of whole rows (the example: LZW, one row a strip); a tiled page, a deflated zip
member or a server without Range is decoded whole on its first read (`file`). A read costs the same rows of
every map whatever its `z`. Maps are held as int32 planes once read: 5.8 MB for each of the example's.

## Known limits

- **A plane of the label is a contour.** In a plane crop a one-voxel surface shows as the thin line where the
  surface crosses that plane, and as a patch only where it runs flat. Many boxes hold none: `harness crop`
  rejected 10 of 15 boxes as unlabelled in the run below. Thickening is left to whoever trains on it.
- **A height midway between two planes is half a plane from either.** Half of the example's heights are x.5.
  The rule takes the deeper plane; the measurement below does not favour either neighbour.
- **A surface in plane 0 of a 0-based map cannot be told from no surface**, since both are a height of 0. The
  example's surfaces start at plane 9.
- **A shared voxel keeps only the later surface**, silently. None occurs in the example.
- Nothing in a map says which stack it belongs to, which way z runs, or its base: these are checked on data.
- Only the first series of each file is read. No interpolation between maps, no resampling: the maps must be
  on the stack's y and x grid.

## Example

`examples/zenodo-6376566-zellige-drosophila-pupa-surface-height-maps.yaml`: Zenodo 6376566. Raw
`Fly_c01_f0001_p013.tif` (ImageJ stack, uint16, read with `tiff-zip-member-box-i733`), label the four
`SurfaceN_Ground_truth_Height_map.tif` with `grid` = the raw: ids 1 abdomen cuticle, 2 abdomen epithelium,
3 wing cuticle, 4 wing epithelium. The maps are big-endian float32 OME-TIFF written by Bio-Formats 5.9.2, LZW,
1200 strips of one row, 232 to 802 kB each.

`harness smoke`, cold cache, from `zenodo.org`, 1 min 42 s (mostly the waits Zenodo asks for):

```
{"ok": true, "shapes": {"raw": [[51, 1200, 1200]], "labels": [[51, 1200, 1200]]},
 "warnings": ["label 0: dtype uint8 is not the record's ['float32']"], "errors": [], "bytes_fetched": 5466667}
```

The warning is expected: the record gives the dtype of the stored heights, and the label is ids.

`harness crop --n 4` wrote four crops (planes 33, 33, 43, 43) after rejecting 10 boxes without a label and 1
that overlapped, in 2 min 5 s and 10709547 bytes. `harness verify` reports one error per crop, `crop.json has
no licence`, which is the test record's (the issue's Record block carries none), and nothing else. In the
overlays the label is thin lines, as a one-voxel surface is where it crosses a plane.

Measured on the five files, downloaded once and served to the snippet by the harness's local range server:

- **The array equals the files.** `zyx [51, 1200, 1200]` uint8, equal voxel for voxel to a reference computed
  from `tifffile`'s arrays another way; ids 1..4 have 933528, 882266, 309531 and 93297 voxels, exactly the
  nonzero pixels of each map, on planes 9..50, 20..50, 10..50 and 43..50. 40 random 256 x 256 boxes 1 to 9
  planes deep, int, strided, reversed and empty selections equal the same cut of the whole array.
- **The heights.** 35%, 39%, 79% and 94% of the pixels of Surface1..4 are 0. Of the others, 52 to 68% are not
  whole numbers and 48 to 54% are x.5 (the record's note "integer-valued z indices" does not hold); they run
  from 8.5 to 50.0.
- **`base` 0 is right: the raw is brightest in the labelled plane.** Mean of the raw over the voxels labelled
  from whole-number heights, in the plane above / the labelled plane / the plane below: id 1 108.9 / 111.1 /
  109.6, id 2 112.7 / 115.0 / 113.2, id 3 107.3 / 107.7 / 106.4, id 4 109.0 / 110.8 / 111.2 (background about
  106). With `base` 1 every label would lie in the plane above, which is dimmer for all four surfaces. This
  agrees with the deposit's note that 1 is to be subtracted from the Zellige maps before comparing them with
  the ground truth: Zellige's Surface1 minus the ground truth has a median of +1.0 where both have a surface.
  For id 4 the plane below is as bright as the labelled one: its whole-number heights lie up to half a plane
  above the signal, and with `base` 1 they would lie a plane further off.
- **x.5 heights sit between two equally bright planes.** For the voxels labelled from x.5 heights, the raw's
  mean in the plane above (the other neighbour) / the labelled plane: id 1 110.7 / 110.9, id 2 114.8 / 114.8,
  id 3 108.5 / 106.9, id 4 110.7 / 111.8. Taking the shallower neighbour instead would suit id 3 better and
  id 4 worse.
- **No voxel is shared.** Where two maps both have a surface (1 and 2 on 882260 pixels, 3 and 4 on 93297, 1
  and 3 on 1145) their planes differ by at least one.
- **By eye.** On xz reslices of the raw at y 150, 600 and 1000 the voxels of id 1 run along the thin line of
  the cuticle and those of id 2 through the row of bright junctions below it.

Tested besides, through the real loader and `IO` over the harness's local range server (36 tests, not part of
the PR, which may add one directory), on maps written with `tifffile`: strips of 1, 3, 7, 10 and all rows,
uncompressed, LZW with and without predictor, deflate, tiled (`file`), OME-TIFF, little- and big-endian;
float32, float64, uint8, uint16, int16, int32 maps; the tie and the nearest plane (0.4, 0.5, 1.49, 1.5, 2.5,
3.5001); `base` 1, also on the deposit's `Surface1_Zellige_Height_map.tif` (uint16, 1-based); NaN as no
surface; a shared voxel kept by the later url, in both orders; heights of 6, 5.5, -1 and inf on 6 planes and
0.4 and 7 with `base` 1 refused at the read of their rows while other rows read; a read of 256 rows decoding
256 rows of each map; missing and doubled params, a wrong `base`, `planes` 0, no url; a `grid` of another x
size, of one plane, with time points (refused) and with channels (read); a stack, an RGB image and a map of
another size as a url; stored (`chunk`) and deflated (`file`) zip members.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
