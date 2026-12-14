# png-zip-csv-bbox-windows-krokicki-497

Reads square windows of microscope frames, one per row of a CSV table, from the PNG members of a zip, as a z
stack (`zyx`) in the order of the rows' file names. Two forms, chosen by `files`:

| `files` | the zip's PNGs | a plane |
| --- | --- | --- |
| `crops` | the windows, already cut by the deposit (8 or 16-bit grey) | the file as stored |
| `frames` | 1-bit grey masks of the whole frame, `h` x `w` pixels | the row's window of the mask, 0/1 `uint8` |

It exists for a deposit that publishes its full-resolution images only as crops around the object of each frame
(`images_labeled_cropped_0.2.zip`), and the masks of the same frames uncropped (`images_labeled_masks.zip`, 3040,
2400 or 1992 pixels square). A crop and its mask share a file name and nothing else: not the size, not the
origin. The table (`data_labeled.csv`) holds what places one on the other: per file name the frame's size and the
box of the object. With `files: crops` for the raw and `files: frames` for its label, a label plane is the part
of the mask that its crop shows, pixel on pixel.

## The window

The table has one row per frame, with these columns (others are ignored; a table without them raises, listing
its columns):

- `location_in_bucket`: the file name, the same in both zips;
- `h`, `w`: the frame's height and width in pixels;
- `xmin`, `xmax`, `ymin`, `ymax`: the object's box, as fractions of `w` and of `h`.

The window of a row is square, centred on the box:

```
half = floor(fraction * min(h, w))
cy   = floor((ymin + ymax) / 2 * h)         cx = floor((xmin + xmax) / 2 * w)
rows   cy - half ... cy + half - 1           columns cx - half ... cx + half - 1
```

so it is `2 * half` pixels high and wide. **A window that leaves the frame keeps its size and is 0 outside the
frame**, in the label as in the deposit's crops. The record gave the rule as `frame[cy-s:cy+s, cx-s:cx+s]` with
`s = 0.2 x min(h, w)` and did not say how it rounds or what happens at the frame's edge (the deposit's crop script
was out of reach of the job that wrote this). Both were measured on the files, see "Tested on".

## Params and how to choose them

- **URLs.** Two, in this order: the zip of the PNGs and the CSV table. The zip url names the zip itself (no `::`):
  the folder goes in `folder`. Anything else raises, saying so.
- **`files`** (needed): `crops` or `frames`, what the PNGs of this zip are (table above). Left out, the error says
  the two choices. On the wrong zip it raises naming the file's kind: `crops` on 1-bit masks at open, `frames` on
  8-bit images when a plane is read.
- **`folder`** (needed): the folder of the zip whose files have the table's names; `''` for the top of the zip.
  **How to choose it:** leave it out, and open fails with every folder of the zip, its number of files and how
  many of the table's file names it holds (`images_labeled_cropped_0.2   (2430 files, 2359 of the table's 2359
  file names; first: ...)`). A folder that lacks the file of a row raises the same list. Files that no row names
  are left out: they have no box.
- **`fraction`** (needed): the half side of the window as a fraction of the frame's shorter side, over 0 and at
  most 0.5. **How to choose it:** from how the deposit made its crops (here the record's alignment notes, and
  the zip's name: `_cropped_0.2`). With `files: crops` a wrong value cannot pass: a file whose height and width
  are not `2 * floor(fraction * min(h, w))` of its row raises when it is read, with both sizes. Give the label
  the raw's value.
- **`size: [height, width]`**: of the table's rows, the array holds those whose window has this size. Frames of
  several sizes give windows of several sizes, and an array has one shape, so such a table binds as one array
  per size, the raw and its label with the same `size`. **How to choose it:** leave it out, and where the
  windows differ open fails and lists each size as the params that bind it (`size: [1216, 1216], count: 1734
  (frames of 3040 x 3040; first: ...)`). Nothing is padded onto a canvas or resampled.
- **`count`**: the number of z planes the array must have, as that list states it. Open fails on another number,
  so a changed table is noticed instead of shifting z.

No param needs `harness describe`: the errors above list what the zip and the table offer.

## What it returns

- **Axes.** `zyx`, and `z` is there for one row too. z is the order of the rows' file names (as strings), not
  depth: a stack of separate images.
- **Pairing.** The planes are the table's rows (of `size`), whatever else the zip holds, so a raw and a label
  bound to the same table with the same `fraction`, `size` and `count` hold the same file names in the same
  order. The snippet opens one array and cannot compare it with another; the harness checks the shapes.
- **dtype and values.** `crops`: the stored samples, `uint8` or `uint16` (the first file's bit depth; a file of
  another kind raises when read). `frames`: `uint8` 0 and 1, the stored values of the 1-bit mask (not the 0/255
  a decoder stretches them to); a file that is not 1-bit grey raises when read, naming its kind, and so does one
  whose height and width are not the `h`, `w` of its row.
- **Outside the frame.** 0. In a crop these are the deposit's own padding pixels, not data; in a label they
  are background.
- **Voxel size.** `None`: neither the table nor the PNGs state one.
- **Access.** `plane`: a PNG is inflated and decoded whole whatever region is asked for (a 3040 x 3040 mask is
  9 MiB decoded, its window is then cut). The last plane is kept, so the crops of one plane cost one decode.
- **Cost.** `open_array` reads the table and the zip's directory, and for `crops` the first file (for the
  dtype): no other image, no header. Each plane read fetches its one member with `io.fetch(<zip>::<member>)`,
  one request, kept in the dataset cache. A zip that is already staged whole is read in place.

## Tested on

`zenodo-15120118-liver-spheroids-atp-viability` (Zenodo record 15120118). `data_labeled.csv` (557,915 bytes)
has 2,359 rows, each file name once; frames of 3040 x 3040 (1,734: `echo_rebel` 1,022, `echo_revolve_v0` 712),
2400 x 2400 (380, `thorlabs`) and 1992 x 1992 (245, `cytation_v0`), so the windows are 1216, 960 and 796 pixels
square: three raws and three labels.

- `images_labeled_cropped_0.2.zip`, 1,556,508,893 bytes, all members deflated: 2,430 PNGs in
  `images_labeled_cropped_0.2/` and 3 macOS resource forks under `__MACOSX/`. The 2,359 that the table names are
  8-bit grey and have exactly their row's window size. The other 71 (`BOS_MS42...`/`BOS_MS44..._brightfield.png`,
  1182 to 1198 pixels square) have no row and no mask, and are left out.
- `images_labeled_masks.zip`, 8,728,459 bytes: 2,359 1-bit grey PNGs in `images_labeled_masks/`, each of its
  row's `h` x `w`, and a `.DS_Store`.

For the checks both zips were staged whole once (the crops' zip took 15 minutes from Zenodo) and every plane of
the six arrays was read through the harness loader and `io`:

- **The window rule, on the crops' own borders.** 246 of the 2,359 windows leave their frame, by up to 219
  rows or columns, on all four sides and for all four microscopes. There the stored crop has a border of zero
  rows or columns, and the border of the rule above was compared with the run of all-zero rows and columns at
  each side of every crop: equal on all four sides in 2,358 crops. In the one other
  (`B_ms11_echo_revolve_v0_P0001_D04_2022-09-04_F05.png`) the window leaves the frame by 145 columns and 153
  are zero: the frame's own last columns are black there (the next ones hold 3, 6, 9). Other readings of the
  record's rule fit fewer of the 246: the centre rounded to the nearest pixel 121, the centre of the box's
  corners floored one by one 188, `floor(c - 0.2 * min(h, w))` as the first row 243 (it differs only for the
  1992 px frames, where `0.2 * min` is 398.4). So a crop is the frame at exactly these rows and columns, and
  the label is the mask at the same ones.
- **Every plane equals an independent read.** Each of the 2,359 crops equals a separate decode of its zip
  member, and each of the 2,359 labels equals the window cut another way (the mask padded by a window's side
  all round, then sliced) from a separately decoded mask: with pypng, which returns stored values, for every
  25th file of each array (96 pairs), and a separate libpng decode for the rest.
- **The labels lie on the spheroids.** The image is darker inside the label than outside in all 2,359 planes
  (mean grey 54 to 70 inside, 107 to 170 outside, per microscope). The image's gradient magnitude was averaged
  along the outline of the label as read and of the label shifted by 1 to 16 pixels up, down, left and right,
  flipped and transposed. Per microscope, as read / best shift / best flip or transpose: `echo_rebel` 7.86 /
  8.15 (2 px up) / 4.38, `echo_revolve_v0` 4.91 / 5.00 (2 px up) / 2.96, `thorlabs` 8.07 / 8.12 (1 px up) / 5.01,
  `cytation_v0` 7.34 / 7.58 (2 px left) / 4.28; at 16 px the score has fallen to 52 to 67% of the score as
  read. Whole planes with the outline drawn on them were looked at for all three sizes, three of them windows
  that leave the frame: the outline follows the spheroid.
- Made-up deposits over the harness's range server (12 tests): windows inside and across every edge of square
  and non-square frames against a pixel-by-pixel lookup; regions, z slices and negative z as numpy; 16-bit
  crops, stored members, a table with a BOM, CRLF and an empty line; and each error of "Params" above.
- `harness smoke` on the example binding with an empty cache: ok, 3,015,560 bytes fetched (the table, both
  directories, the first crop of each size and the mask of plane 0). `harness crop` (12 crops, 6 of them placed
  on the annotation), `preview` and `describe --binding` ran; every label plane `describe` measured holds one
  id. `verify`'s only error is `crop.json has no licence`: the issue's record block names none. `harness stage`
  was not run.

## Known limits

- **The masks sit 1 to 2 pixels off the image's edge, as deposited.** In the scores above the outline does a
  little better (1 to 4%) one or two pixels up for all four microscopes. That is the masks' own placement on
  their frames (they are a network's output), below a thousandth of the frame; the windows are exact, and
  nothing is shifted to compensate.
- **Padding is in the raw.** 246 planes have a border of zeros where the window left the frame. It is the
  deposit's file as stored; the label is 0 there too.
- The table's columns are fixed (`location_in_bucket`, `h`, `w`, `xmin`, `xmax`, `ymin`, `ymax`), and the boxes
  are fractions of the frame. A table with other names or pixel boxes needs another snippet.
- A row whose box centre lies outside its frame, a file name in two rows, and a row without its file in
  `folder` raise at open: every row is one plane.
- `frames` reads 1-bit masks only, `crops` 8 or 16-bit grey only; no RGB, alpha or palette PNGs, no channel
  axis. A grey PNG with a `tRNS` chunk raises when read.
- With `frames` the size of each mask is checked against the table when its plane is read, not at open; and
  the snippet cannot check that the mask shows the frame its crop was cut from. The binding establishes that
  (above).
- z order is the string order of the file names. One request per plane: a job that reads every plane of the
  crops makes 2,359 requests (Zenodo limits them per minute, and the harness waits).
- The unlabelled crops of this deposit (`images_unlabeled_cropped_0.2.zip`, 9.0 GB, `data_unlabeled.csv`) were
  not read with it.
