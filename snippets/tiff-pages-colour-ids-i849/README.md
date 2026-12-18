# tiff-pages-colour-ids-i849

Reads a label volume that was saved as a picture stack: one multi-page TIFF of 8-bit **RGB or RGBA** pages in
which every object is painted in one flat colour on a black or transparent background. Every page is one z
plane. The array is **one integer id per voxel** (`zyx`, `uint32`; `yx` for a file of one page) and never the
colour samples: there is no `c` axis.

Why it exists: the instance maps of `platelet-em-sbfsem-organelles`
(`labels-instance/{train,eval}-{cell,organelle}.tif`) are such stacks. `tiff-pages-staged-i383` returns them as
stored, `(z, 800, 800, 4)` uint8; the snippets that turn colours into ids read PNGs, single-page tiles or
precomputed layers.

- **URL.** Exactly one: a plain file or a zip member `<zip url>::<member>`. No glob.
- **File.** Every page photometric RGB, `uint8`, 3 samples (RGB) or 4 (RGB and one extra sample, read as
  alpha), all pages of one size. Strips or tiles, any compression tifffile decodes, samples together or in
  separate planes. Anything else raises at open and says what the pages are: a page of one sample per pixel
  (grey or palette, which holds ids already), 16-bit colours, five samples, pages that differ, an ImageJ
  hyperstack with channels or frames, an OME-TIFF with several images or time points, a tifffile shape with
  several axes before a page's own (`[2, 3, y, x, 3]`), an Orientation tag other than top-left.
- **z is the page count**, in file order, whatever a description states.
- **Colour to id.** `id = R * 65536 + G * 256 + B`. Black is 0, the background; every other colour is its own
  id, 1 to 16777215. The mapping is fixed, so a colour is the same id on every page and in every read, and
  the colour can be had back from the id. Colours are compared exactly.
- **Alpha (the fourth sample)** is checked on every pixel a read decodes and returns. A pixel must be
  - opaque, alpha 255: its colour is an object, or background if it is black; or
  - transparent and black, alpha 0 with colour `0 0 0`: background.

  Any other pixel raises, with the alpha values found and their pixel counts: a half-transparent pixel
  (a blended colour is no object's colour) and a transparent pixel that has a colour (the snippet does not
  decide whether it is background). So the background is black, opaque or transparent, and nothing else.
  The check covers what was read: with `same_colour: merge` the pixels of the region asked for, otherwise
  the whole file.
- **A colour is not always one object**: see `same_colour` below. This is the one thing to choose.
- **Access** `file`: the file is staged whole with `io.fetch` in `open_array` (a multi-page TIFF has no table
  of its pages; these files are 0.3 to 1.2 MB) and read from the local copy. `open_array` parses the IFDs and
  decodes no pixels.
- **Voxel size.** OME `PhysicalSize{X,Y,Z}` or a real ImageJ header's `unit`, `X/YResolution` and `spacing`;
  otherwise `None` (the platelet files: resolution 1/1 with no unit).

## `same_colour`: what the pieces of one colour are

A **piece** is the voxels of one colour that are joined through their faces in z, y and x (6 neighbours),
over the whole volume. Two objects that touch stay apart because their colours differ.

When every colour is one piece, a colour is an object and nothing has to be chosen. When a colour has
several pieces the file does not say whether they are several objects or one, and the param decides:

- **`split`**: every piece is an object with an id of its own, `1..n` in the order of the pieces' first
  voxels (z, then y, then x). For a file painted with fewer colours than it has objects, where a colour comes
  back for another object elsewhere. A piece runs through the planes it is joined in, so an object keeps its
  id through z. The colour is no longer in the id.
- **`merge`**: all pieces of one colour are one object with the colour's id. For objects drawn in parts (cut
  by the edge of the volume, or thinner than a section). Only this mode reads by region: of each page, only
  the strips that hold the rows asked for are decoded.
- **left out**: the snippet finds the pieces at the first read. If every colour is one piece the array is the
  colour ids, as with `merge`. Otherwise the read raises.

**How to choose it:** bind without the param and run `harness smoke`. If it passes, leave it out. If it
raises, the error is what the choice is made by. It gives how many of the file's colours have several
pieces, the number of pieces in all, and for the first four such colours each piece's voxel count and
bounding box:

```
.../labels-instance/train-organelle.tif: 255 of the file's 255 colours have several pieces (828 pieces in
all, in 50 planes of 800 x 800; ...). Set params.same_colour: 'split' ... 'merge' ... The first 4 of these
colours (R G B; z, y, x from 0, ends included): colour (80 73 0) has 3 pieces: 62 voxels at z 0-0, y 180-189,
x 783-790; 732 voxels at z 0-3, y 181-198, x 332-351; 866 voxels at z 0-1, y 182-207, x 716-741. colour
(84 79 40) has 3 pieces: 7313 voxels at z 19-26, y 558-597, x 120-158; 265 voxels at z 24-26, y 616-627,
x 118-129; 126 voxels at z 34-34, y 20-33, x 92-103. ...
```

Pieces of an object's size that lie far apart, in most colours of the file, are different objects painted
from a table that came round again: `split`. A few colours with a large piece and crumbs next to it are
objects drawn in parts: `merge`. Give the reason in the binding. Any other value of the param raises and
names the two.

## Known limits

- The whole file is fetched in `open_array`, whatever its size, against the job's byte cap.
- Without `merge` the whole volume is decoded and its pieces found at the first read, and kept: 4 bytes per
  voxel kept, about 10 more while the pieces are found (the 50 x 800 x 800 volume: 0.5 s, 128 MB kept). A
  volume too large for that needs `merge`, which holds nothing.
- The ids are as good as the painting. Two objects that touch and have one colour are one id in every mode.
  With `split`, an object whose parts do not share a face (drawn in parts, or shifted by more than its width
  from one section to the next) is several ids; with `merge`, objects that share a colour are one id.
  No piece is dropped by size: a speck of four voxels is an object.
- Faces only: voxels of one colour that meet at an edge or a corner are not joined. There is no param for
  it; on the platelet maps it changes 2 of 828 pieces (below).
- The background is black. A map painted on another colour reads its background as an object.
- Exact colours only: a stack that was smoothed, resampled or stored lossily has blended colours along its
  borders, each an id of its own.
- 8-bit colours only; no palette; one extra sample at most. Pages are z planes: no channel, time, series or
  pyramid-level selection, no `axes` override.
- With `merge` a strip is the smallest unit decoded; a tiled page, a page with separate sample planes and a
  JPEG page are decoded whole.
- `split` ids are per file and depend on the whole file: they say nothing across two files.

## Example

`examples/platelet-em-sbfsem-organelles.yaml`: Guay et al. 2021, SBF-SEM of human platelets, as mirrored at
`huggingface.co/datasets/MedOtter/3D-Platelet-EM`. Raws and semantic labels are read by
`tiff-pages-staged-i383` (three splits); the four instance maps by this snippet, paired with the raws of
`train` (50 x 800 x 800) and `eval` (24 x 800 x 800).

What the four files hold (decoded with tifffile, outside the snippet): written by tifffile with a shape
description (`{"shape": [50, 800, 800, 4]}`), pages `800 x 800 x 4` uint8, photometric RGB, the fourth sample
associated alpha, deflate, 40 strips of 20 rows. Alpha is 0 on exactly the black pixels and 255 on every
other, in all four: the background is transparent black `0 0 0 0`, and there is no other alpha value.

| file | bytes | colours | background | pieces | pieces per colour | piece sizes (voxels) | binding |
|---|---|---|---|---|---|---|---|
| `train-cell.tif` | 1,238,394 | 30 | 36.1 % | 30 | 1 | 10 to 6,054,779 | `{}` |
| `eval-cell.tif` | 516,652 | 17 | 45.2 % | 17 | 1 | 14 to 2,495,342 | `{}` |
| `train-organelle.tif` | 760,777 | 255 | 91.3 % | 828 | 2 (1 colour), 3 (190), 4 (64) | 4 to 57,030, median 1,284 | `same_colour: split` |
| `eval-organelle.tif` | 300,613 | 253 | 93.1 % | 286 | 1 (220 colours), 2 (33) | 57 to 22,401, median 1,914 | `same_colour: split` |

- **Cells.** Every colour is one piece, so a colour is a cell and the ids are the colours (30 and 17 ids
  between 42,920 and 14,084,351). 11 to 16 cells per plane, 11 to 15 of them shared by consecutive planes.
- **Organelles.** The maps are painted from a table of 255 colours that comes round again: in `train` every
  colour has 2 to 4 pieces. The pieces of one colour are different organelles: against
  `labels-semantic/train.tif`, 162 of the 255 colours have pieces of different classes (an alpha granule and a
  canalicular vessel piece in 102 colours, a mitochondrion and a vessel piece in 18), and in `eval` 14 of
  the 33 colours with two pieces. So the binding sets
  `split`: 828 and 286 objects. By class of `labels-semantic` the 828 are 35 mitochondria, 169 alpha
  granules, 592 canalicular vessel pieces, 26 dense granules and 4 dense granule cores, and 2 pieces of 77
  and 78 voxels that lie mostly on cell. 825 of the 828 pieces lie inside one cell of `train-cell.tif`, and
  all 286 of `eval`. 52 to 118 ids per plane, 46 to 91 shared by consecutive planes. `merge` would give
  three organelles one id. Joined through edges and corners as well (26 neighbours) the counts would be 826
  and 286. In `train` 46 pieces are smaller than 100 voxels, 5 smaller than 10; they are returned as they are.
- **Same grid as the raws.** The cells' painted voxels are the nonzero voxels of `labels-semantic` to 99.99 %
  (train: 759 of 20,461,572 painted voxels lie on semantic background), and the organelles' painted voxels
  lie in its classes 2 to 6 but for 150 (train) and 164 (eval) voxels.

Tested on that data:

- `harness smoke` on the example binding:

  ```
  {"ok": true, "shapes": {"raw": [[50, 800, 800], [24, 800, 800], [121, 609, 400]],
   "labels": [[50, 800, 800], [24, 800, 800], [121, 609, 400], [50, 800, 800], [50, 800, 800],
              [24, 800, 800], [24, 800, 800]]},
   "warnings": ["label 3: dtype uint32 is not the record's ['uint8']", "label 4: ...", "label 5: ...",
                "label 6: ..."], "errors": [], "bytes_fetched": 0}
  ```

  The four warnings are expected: the arrays hold ids, the record describes the stored samples. The ten
  files were fetched by an earlier smoke in the same workspace (154,698,905 bytes, the issue's draft
  binding over the same URLs), so this run read them from the cache.
- Bound without params, the two organelle maps raise the error quoted above (`eval`: `33 of the file's 253
  colours have several pieces (286 pieces in all ...`); the cell maps open.
- `harness describe --binding --planes 5`: the cell maps have 11 to 15 ids in a plane, the organelle maps 59
  to 102, a median of 1 component per id in every plane, `fraction_nonzero` 0.53 to 0.70 for cells and 0.066
  to 0.091 for organelles. The cells' fraction is within 0.001 of that of `labels-semantic` on the same
  planes.
- Against tifffile's decode of the staged files: with `merge` (and with no param on the cell maps) the array
  equals `R*65536 + G*256 + B` voxel for voxel; with `split` the nonzero voxels are the same, every id holds
  one colour, and the ids are `1..n` without gaps. Patches, single planes and strided, reversed reads equal
  the same index of the whole volume. A 256 x 256 patch with `merge` takes 1 to 2 ms; the first read without
  it 0.25 s (24 planes) to 0.6 s (50 planes).
- `harness crop --n 4`, `harness verify` and `harness preview`: four crops with all three labels; verify's
  only finding is `crop.json has no licence` (the issue's record block carries none). In the overlays the
  cell outlines follow the platelets' membranes and the organelle outlines the granules.

On files written to a local range server (not part of this directory, which holds no tests): RGBA with
associated and with unassociated alpha, RGB, deflate, LZW, uncompressed, a predictor, tiles, separate sample
planes, big-endian, a single page (`yx`), a stored and a deflated zip member, an ImageJ stack with a voxel
size; `split` against a flood fill on painted boxes, on noise of two colours and on a snake through three
planes; whole reads, patches, single voxels, steps, reversed and empty slices in every mode; `merge` decoding
only the strips of the rows read; the alpha error; and each refusal named above.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
