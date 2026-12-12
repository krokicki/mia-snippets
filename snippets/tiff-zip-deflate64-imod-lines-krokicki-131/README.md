# tiff-zip-deflate64-imod-lines-krokicki-131

A TIFF stack that a zip holds as a **Deflate64** member, and the contours of an **IMOD model** drawn on that
stack as 3D lines. Written for Zenodo record 10652021 (issue #131): three *Leishmania* whole-cell tomograms,
`c0N_wholecell.zip::c0N_wholecell.tif`, with the sub-pellicular microtubules traced in 3dmod (`c0N_spjoin.mod`).

## Raw: `urls` is one `<zip>::<member>`

- **The zip** is opened as a plain url and read by range; it is never staged whole (`c02_wholecell.zip` is
  5,146,365,130 B). The snippet reads the central directory itself (Zip64 included) and the member's local header.
- **The member** must be Deflate64 (zip method 9) or Deflate (method 8). No library on the allowlist inflates
  Deflate64 and Python's `zipfile` refuses it, so `snippet.py` holds an inflater (stored, fixed and dynamic blocks;
  for Deflate64 the 64 KiB window, length code 285 with 16 extra bits and distance codes 30 and 31).
- **The TIFF** is parsed with `tifffile` from the inflated bytes: an uncompressed stack of single-sample planes
  stored one after another, `ZYX` (-> `zyx`) or `YX` (-> `yx`), in the file's dtype (native byte order). That is
  what ImageJ writes, also its form over 4 GB (one IFD and `images=N`), which the tested file is.
  `voxel_size_nm` comes from an ImageJ `unit` with the resolution tags and `spacing`, else `None`.

What a read costs (`access: plane`): a Deflate stream has no index, so plane `k` needs the compressed bytes and
the inflating of everything before it. Within one job that is paid once: the inflater keeps a restart point
every 8 MiB of inflated data (the stream position and the 64 KiB a block may copy from, about 64 KiB each), a
read continues where the last one stopped, and one that goes back restarts at most 8 MiB before what it wants.
The compressed bytes come through `io.open`, so they are counted and cached by the harness; a read fetches up to
32 MiB past what it needs. `open_array` inflates the TIFF header only (the first block of the member).

Measured on `c02_wholecell.tif` (8,589,957,367 B; pure Python): planes 0 to 139, 1.17 GB inflated from 369 MB
of the zip, in 221 s with the download; one read up to plane 481, 4.04 GB inflated from 2.38 GB of the zip, in
859 s with the download (4.7 MB of TIFF per second). A whole pass is about 30 minutes, the last plane costs all
of it, and a job whose byte cap is below the zip's size cannot reach the last planes (`BudgetExceeded` from the
harness).

The first pass that reaches the member's end checks its size and CRC-32 against the zip's; planes read before
that are not checked (a CRC needs the whole member). A damaged stream fails on its Huffman codes long before.

## Label: `urls` hold one IMOD model (plain url) and the raw's `<zip>::<member>`

The model (`IMODV1.2`, read whole at open: a few MB) gives the contours; the TIFF's header gives the grid, so
the label has its raw's shape. Without the `<zip>::<member>` url the grid is the model's own image (its header's
nx, ny, nz). Every contour of the chosen object is drawn as a line through its points, in x, y and z: each
segment is sampled every half voxel of its longest extent and each sample marks the voxel it falls in. A model
x or y in `[i, i+1)` is pixel `i`, and a point drawn on section `k` has z = `k` (IMOD's conventions, as
`imod-model-mask` uses them). Contours of a closed object are closed; nothing is filled (use `imod-model-mask`
for planar contours to fill). Result: uint8, 1 on a line, 0 elsewhere (`access: file`; a read costs no bytes).

## Params (label only; a raw takes none)

- `object`: which object. Leave it out: a model with one object uses it, and for a model with several the
  error lists them (number, name, open/closed/scattered, contours, points, z range).
- `origin` (`'x,y,z'`): needed when the model's image and the stack differ in shape; the error states both
  shapes. It is the model-image index of the stack's first voxel. Neither file states it. Start from the centre
  crop, `(model - stack) / 2` per axis, and check it on the data: with the right origin the raw under the lines
  differs from its surroundings, with a wrong one it does not. For the tested dataset the raw (minus its 33 x 33
  local mean) under the lines of planes 0 to 139 is 1.3 standard deviations dark at the centre crop and falls off
  within a few voxels (the example binding's reasons give the numbers). `harness describe --binding` shows the
  label's planes for a look.
- `y_origin`: `bottom` (default, IMOD's y up) or `top`. Decided by the same measurement: the wrong one gives no
  contrast under the lines at any origin.
- `ids`: `binary` (default) or `contour` (each contour's number, for an instance map of the traces).

Lines outside the stack are left out; a label none of whose lines passes through the stack is refused.

## Limits

- TIFFs that are compressed, tiled or striped out of order, multi-sample (RGB) or with other axes raise, stating
  what the file has. A TIFF whose IFDs lie between its planes would be inflated to its end by `open_array`.
- Zip methods other than 8 and 9, encrypted members and zips split over volumes raise. A stored member is read
  by `tiff-zip-member-krokicki-17`.
- The label is a traced axis one voxel wide, not the traced structure's body; the model's pixel size
  (`MINX` scale) is not reported as a voxel size.
- Models with the flipped-y/z flag, and objects of scattered points, raise.

## Tested on

`zenodo-10652021-leishmania-whole-cell-et-microtubules`, cell c02: the raw opens as zyx 1024 x 1024 x 4096 uint16
and the label on the same grid (437,048 voxels on 988 planes). The inflater was also checked byte for byte on
Deflate zips of a synthetic ImageJ stack (zlib levels 0, 1, 6, 9: stored and dynamic blocks, random plane order).
