# png-zip-staged-glob-mask-grid-krokicki-280

Reads greyscale PNG members of a zip as a z stack, one file per plane, in two forms chosen by the params:

| params | files | array |
| --- | --- | --- |
| `glob` | grey PNGs of one size (1, 2, 4, 8 or 16-bit) | `zyx`, the stored values, the files' own height and width |
| `glob` and `grid` | 1-bit grey masks of any sizes | `zyx` `uint8` 0/1, every plane `grid[0]` x `grid[1]` |

It exists for a deposit that publishes its images scaled down to one size and the masks of the same frames at the
size they were acquired: 256 x 256 images, and masks of 3040, 2400 or 1992 pixels square, depending on the
microscope. No image is on the masks' grids and the masks have no common shape, so a reader that returns each
file as stored can pair nothing. The second form puts every mask on the grid of the image it belongs to. The
first form is `png-zip-staged-glob-krokicki-20` without its `size` param.

- **URLs.** Each url is a zip, with no `::`: the pattern for the members goes in `params.glob`. A url with `::`
  raises with that explanation. The zip is staged whole with `io.fetch(<zip url>)` and its members are read from
  the local file with `zipfile`: one request per zip instead of one per member (a glob over a Zenodo zip takes
  thousands of ranged requests against its rate limit just to read the PNG headers). Several urls are several
  zips with the same layout, concatenated in binding order; a zip named twice raises.
- **`glob`** (required) picks the PNGs inside each zip: an `fnmatch` pattern over member names (`*` also crosses
  `/`). Every match is one z plane, sorted by name as strings within a zip. **How to choose it:** `harness list
  <zip url>` gives the member names where the server answers ranges. Otherwise bind any pattern: one that matches
  nothing raises an error listing what the zip holds, its file names with every whole-word number replaced by `#`
  and the number of files of each pattern, or, where that does not group them (more than 40 patterns: names that
  carry a plate and a well, `P0002`, `F01`), one line per folder and extension as a glob
  (`images_labeled_masks/*.png  (2359; first: ...)`). A match that is not a PNG (`images_labeled_masks/.DS_Store`
  under `images_labeled_masks/*`) raises, naming it. A zip with no match raises, also when another zip of the
  array has one.
- **`grid: [height, width]`** (optional) is the pixel grid the planes are returned on: **the `y` and `x` of the raw
  array the masks pair with**. `harness smoke` states both shapes when they differ (`label 0 zyx [..., 3040, 3040]
  does not match raw 0 zyx [2359, 256, 256] outside c`), and without `grid` files of differing size raise an error
  that lists each size and bit depth with its number of files and says to set `grid`. It asserts that every
  matched mask covers the same field of view as its image, only sampled finer: the file's frame is laid over the
  grid edge to edge. Whether that is true is for the binding to establish (here: the record says the 256 px image
  is the acquisition frame scaled down, the label table gives each image's acquisition size, which is its mask's
  size, and the outlines were checked against the images, below).
  - **The rule.** Grid pixel `(i, j)` of a mask of `H` x `W` pixels stands for the rectangle of mask rows
    `[i * H / grid[0], (i + 1) * H / grid[0])` and columns `[j * W / grid[1], (j + 1) * W / grid[1])`, which is
    11.875 x 11.875 mask pixels for 3040 on 256 (9.375 for 2400, 7.78125 for 1992). It is **1 where the mask
    covers at least half of that rectangle's area**, and 0 otherwise. A mask pixel that the rectangle's edge cuts
    counts by the part inside. The areas are computed in integers, so the rule is exact, and a tie (exactly half)
    is 1. For a whole factor this is the majority of each block.
  - **What it changes.** The mask's outline moves by less than one grid pixel; a part of the mask thinner than a
    grid pixel, or a hole smaller than half of one, can vanish. A mask whose size is the grid's is returned as
    stored. Values are never interpolated: the result is 0 or 1.
  - **What it refuses**, at open, with the list of sizes: a matched file that is not 1-bit grey (an image's
    intensities would have to be averaged, which this snippet does not do, and the labels of an 8-bit id image
    would need another rule), a file smaller than the grid in height or width (nothing is enlarged), and a file
    whose aspect ratio is not the grid's (the width that the grid's ratio gives the file's height must be the
    file's width to less than a pixel).
- **Files.** Greyscale PNG (colour type 0), stored or deflated in the zip. RGB, RGBA, grey + alpha and palette
  PNGs raise at open, naming the file. Without `grid` all files of one array must have one size and one bit depth
  (1, 2, 4, 8 or 16); the error lists them. A grey PNG with a `tRNS` chunk raises at `read` (the decoder returns
  it with an alpha sample).
- **Values.** As stored. A 1-, 2- or 4-bit PNG gives its stored sample values (a 1-bit mask is 0/1), not the
  0..255 that libpng and most viewers stretch them to.
- **Axes.** `zyx`, and `z` is there for one file too. The z axis is a stack of separate images in name order,
  not depth.
- **dtype.** `uint8`, or `uint16` for 16-bit files.
- **Pairing.** A raw array and a label array pair plane by plane when their globs match the same file names in
  the same order (`images_labeled_256/<name>.png` and `images_labeled_masks/<name>.png`). The snippet opens one
  array and cannot compare it with another; the harness checks that the shapes agree, not the names.
- **Access.** `plane`: a PNG is inflated and decoded whole whatever the region asked for, and with `grid` the
  whole plane is reduced (a 3040 x 3040 mask takes about 9 MiB decoded). The last plane returned is kept (on the
  grid, 64 KiB at 256 x 256), so the crops of one plane cost one decode. `open_array` stages every zip of the
  array (its whole size counts against the job's byte cap once; later arrays and jobs with the same dataset cache
  hit the cache) and reads the first 33 bytes (the IHDR chunk) of every matched member: no pixels. `zipfile`
  checks each member's CRC when `read` inflates it.
- **Voxel size.** `None`. A `pHYs` chunk is a print density more often than a pixel size, and is not read; and a
  mask on a grid has the grid's pixel size, not its file's.

## Tested on

`zenodo-15374443-liver-spheroid-brightfield-atp` (Zenodo record 15374443), both zips staged whole:

- `images_labeled_256.zip`, 86,681,497 bytes: 2,359 PNGs in `images_labeled_256/`, all 256 x 256, 8-bit grey
  (1,632 deflated, 727 stored). Raw: `zyx` `[2359, 256, 256]` `uint8`.
- `images_labeled_masks.zip`, 8,728,459 bytes: 2,359 PNGs in `images_labeled_masks/` and a `.DS_Store`, all
  deflated; all 1-bit grey, in three sizes that follow the microscope in the file name: 3040 x 3040 (1,734:
  `echo_rebel` 1,022 and `echo_revolve_v0` 712), 2400 x 2400 (380, `thorlabs`) and 1992 x 1992 (245,
  `cytation_v0`). Label with `grid: [256, 256]`: `zyx` `[2359, 256, 256]` `uint8`, values 0/1.

The two folders hold the same 2,359 file names, so the sorted stacks pair plane for plane. `data_labeled.csv` has
one row per name, and its `h`, `w` are the size of that name's mask in all 2,359 rows: the masks are on the grid
the frame was acquired on.

Checked there, through the harness loader:

- **Every label plane equals an independent reduction.** All 2,359 planes read through the snippet equal
  `2 * (Wy @ mask @ Wx.T) >= H * W`, where `Wy` and `Wx` are the tables of overlap lengths between grid pixels
  and mask pixels written out by loops (a different computation from the snippet's sums of rows), on a mask
  decoded separately: with pypng, which returns stored values, for the three files below and every 40th file
  (all three sizes), and with a separate libpng decode for the rest. This includes, in this order, a 3040 x 3040
  mask (`A_ms11_echo_rebel_P0002_D01_2022-07-07_F01.png`), a 2400 x 2400 one
  (`A_ms40_thorlabs_P0932_D07_2023-07-19_A05.png`) and a 1992 x 1992 one
  (`A_ms15_cytation_v0_P0001_D01_2022-09-15_E07.png`), each read whole, as a `y`/`x` box and as a z slice. Every
  raw plane equals its pypng decode.
- **The masks lie on the spheroids of the 256 px images.** For every plane, the image's gradient magnitude was
  averaged along the outline of the mask as read, and of the same mask shifted by 1 to 8 pixels, flipped,
  transposed, turned or zoomed about the centre by 5 and 10%. The unshifted mask scores highest on average for
  `echo_rebel` (33.8, against 30.3 for the best one-pixel shift, 21.9 for the best zoom and at most 8.0 for a flip
  or transpose), `thorlabs` (31.6 / 28.9 / 22.8 / 6.6) and `cytation_v0` (25.7 / 23.6 / 17.3 / 9.9). The image is
  darker inside the mask than outside in 2,358 of 2,359 planes (mean grey 51 to 70 inside, 103 to 133 outside).
  So the whole frame is scaled onto the 256 px image, without a crop, flip or border, for all three mask sizes.
- **`echo_revolve_v0` is right to within one pixel, not finer.** There the mask shifted by one pixel up (25.3) or
  right (24.9) scores slightly above the mask as read (24.3; flips at most 5.0, zooms at most 18.1). These masks
  have the size of the `echo_rebel` ones (3040) and go through the same arithmetic, which centres there, so the
  difference is in the deposit's files and is below what a 256 px grid resolves. Nothing is shifted to
  compensate.
- Small made-up cases: a grid of the mask's size returns it unchanged; whole factors give the block majority
  with a tie as 1; non-square masks and grids equal a brute-force count on the mask enlarged `grid[0]` x `grid[1]`
  times.
- `harness smoke`, `crop` (8 crops; each is one whole 256 x 256 plane), `verify`, `preview` and `describe
  --binding` ran on the example binding; the overlays show the outline on the spheroid, and every label plane
  `describe` measured holds one id in one connected component. `verify` passes all 8 crops once the record names
  a licence (the record block of the issue has none, and `crop.json has no licence` is then its only error).
  `harness stage` was not run. Opening the label array takes 0.6 s on the staged zip (2,359 headers), a plane 25
  to 60 ms.

## Known limits

- **The label is a reduced copy of the published mask**, one grid pixel for every 61 to 141 mask pixels. The full-resolution mask is
  not read by this form, because the deposit holds no full-resolution image of the whole frame to pair it with
  (`images_labeled_cropped_0.2.zip` holds crops of it around each spheroid; pairing those needs the box of each
  crop from `data_labeled.csv`, which this snippet does not read).
- `grid` only reduces, and only 1-bit masks. It does not enlarge, pad, crop or shift, and it does not read label
  images of more than two values.
- The snippet trusts the binding that a mask and its image show the same field of view; the PNGs do not say.
- The job's byte cap must admit each zip whole, even for one small member. The unlabelled sets of this deposit
  (1.8 and 9.0 GB) were not read with it.
- z order is the string order of member names within each zip.
- One array has one bit depth, and without `grid` one size. Greyscale only: no RGB, alpha or palette PNGs, no
  channels axis.
- A mask is held decoded while it is reduced (one byte per pixel, plus the sums along one axis as 64-bit
  integers: `grid[0]` x width).
