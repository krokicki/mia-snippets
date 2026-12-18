# tiff-palette-stored-values-glob-i902

Palette TIFF files that hold one plane each, one file per z plane, read as the indices they store and chosen by
value. The colormap is never applied.

## What it reads

Each url is a file, or a glob over the members of a zip (`<zip url>::<folder>/*.tif`) or over an HTTP directory
(`<dir url>/::*.tif`), which `io.expand` resolves. Every file is one z plane; the planes are in the order of the
urls, a glob's files sorted by name. The array is `zyx`, of the files' own type (uint8 or uint16).

A file must be a palette TIFF: photometric PALETTE with a ColorMap, one page of one unsigned sample of 8 or 16 bits
per pixel, its series `YX` (axes of length 1 before YX are dropped). Uncompressed, strip- or tile-compressed,
either byte order. Anything else raises and says what the file holds: a grey plane (MINISBLACK), an RGB picture, a
file of several pages.

**Stored values, not displayed ones.** A palette file stores an index per pixel, and its colormap says how a viewer
shows each index. Where the indices are classes the colormap is only their look, and it can turn them round. The
files of `zenodo-3899529-mouse-kidney-microct-vessels-tubules` were written by ImageJ with an inverting grey LUT:
a stored 0 is shown white (grey 255), a stored 51 as grey 204, a stored 204 as grey 51 and a stored 255 black. A
reader that applied the colormap, or one that took the indices for intensities, would swap background with one
class and two classes with each other. This snippet returns what is stored, and the binding says which stored
values it takes:

- `values` lists every value the files store, 0 included. A region that holds another value raises when it is
  read, with every value of its file, their pixel counts and displayed colours.
- `keep` names the stored values of the labelled class. Their pixels stay as stored and every other pixel is 0.
  One multi-class file set is bound as one binary array per class this way. Without `keep` the array holds every
  listed value as stored.
- `count` pins the number of planes.

**The files of one array agree.** The first file's header gives the shape, the type, the colormap and the pixel
size. Every file read later is checked against it and raises where it differs in height, width, type, colormap or
calibration: `values` and `keep` name stored values for every file, and under another colormap a stored value need
not be the same class.

`voxel_size_nm` holds `y` and `x` where the files carry an ImageJ calibration (XResolution and YResolution in
pixels per ImageJ `unit`: nm, um, micron, µm, mm, cm), else it is None. z is the file index, which no file gives a
length. `access` is `plane`.

`open_array` lists the files and reads the first file's header; no pixel is decoded (but without `values`, below).
`read` reads, of each file it needs, the header and the rows of the region: by range where the pixels are stored
raw in one run, else the strips or tiles the region meets. A deflated zip member is staged whole by `io.fetch`,
as the zip format makes it; the last file read stays open.

## How the params are chosen

None needs `harness describe`; each is chosen from this snippet's own errors.

- `values`: bind once without it. Open decodes five files spread evenly through the stack (first, last and three
  between) and fails with their stored values. For each value the error gives the files and pixels that hold it,
  how many of those pixels lie on the border of their plane, and the grey or colour the colormap shows it in; it
  then says which way the colormap runs (rising, inverting, colours). `values` is that list. The other files are
  checked when they are read.
- `keep`: from the same list and from what the dataset says its values mean. Where the colormap is inverting, a
  number in a description may be a stored value or a displayed grey, and the listing shows both. Background is the
  value that fills the plane borders and the empty end planes: in the tested record that is stored 0 (shown as
  grey 255), so its description's "0: Background" names stored values. Where the LUT swaps two classes among
  themselves (51 and 204 here) the counts cannot tell them apart; compare with the raw (see the example's
  `reasons`).
- `count`: the number of files in a complete listing of the record.

## Known limits

- One plane per file. A multi-page or ImageJ hyperstack palette file is not read.
- Planes are in name order as `io.expand` sorts them, so numbers in the names must be zero-padded
  (`_0009` before `_0010`). Bind the raw with a snippet that orders its files the same way.
- `values` is checked on the pixels that are read, not on whole files at open: a file with an unlisted value
  raises when a region that holds one is read. The listing of an open without `values` covers five files.
- `keep` cannot hold 0: a kept pixel stays as stored and 0 is what every other pixel becomes, so a class stored
  as 0 cannot be kept.
- Palettes of 1, 2 or 4 bits are not read.
- A file whose colormap, size or ImageJ calibration differs from the first file's raises when it is read; such a
  set is one array per kind of file.

## Tested on

`zenodo-3899529-mouse-kidney-microct-vessels-tubules`: 3,301 deflated members of
`Segmentation_Blood_Tubules_Tissue.zip`, each a big-endian ImageJ 1.52n palette TIFF of 2028 x 1716 uint8,
uncompressed in one strip, with an inverting grey colormap and a calibration of 3300.0033 nm in y and x. Bound as
three binary arrays of shape [3301, 2028, 1716]: `keep` [255] blood vessels, [204] tissue, [51] tubules, with
`values` [0, 51, 204, 255]. All 3,301 files were read whole through the snippet once: every one agrees with the
first in size, colormap and calibration and stores only these four values.
