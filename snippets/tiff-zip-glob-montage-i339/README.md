# tiff-zip-glob-montage-i339

Reads a set of **small grey TIFF stacks, one object per file**, that are members of a zip, and presents the set
as one array: the objects tiled side by side into a montage, z kept as the files' own z. The zip may be a plain
URL or a member of another zip, which is the case it was written for: a dataset published as one zip whose
TIFFs sit in zips inside it (BBBC051: 7 x 32 x 32 nuclei, hundreds to thousands per class zip). The TIFF
snippets take one `::` level and get the inner zip itself; the nested-zip snippets decode JPEG and PNG only.

**This snippet arranges pixels, and adds some the files do not hold.** An object of 7 x 32 x 32 is far smaller
than a crop, and one array per object would be one binding entry per file. So the objects of an array share one
grid, and the tiles after the last object are 0. See *What the montage means*.

- **URLs.** Each URL names one zip that holds TIFFs: a plain `<zip url>`, or `<outer zip url>::<inner zip
  member>` for a zip nested in another. An outer member glob (`<outer zip url>::F59/*.zip`) is expanded with
  `io.expand` and stands for every inner zip it matches. Several URLs are concatenated in binding order, and a
  zip named twice raises. A URL with two `::` raises: the URL is the zip, a file the harness's own `fetch` and
  `stage` can fetch, and the pattern for the TIFFs inside it is `glob`.
- **`glob`** picks the TIFFs inside each zip: an `fnmatch` pattern over member names (`*` also crosses `/`),
  matches sorted by name within a zip, as strings (`object_102_...` before `object_92_...`). Every match is one
  object. Members under `__MACOSX/` (the AppleDouble sidecars of a zip made on macOS, which carry the images'
  names and are not images) are never matched. A zip with no match raises.
- **Files.** Each TIFF is a grey stack as `tifffile` reads it: one sample per pixel, one page per z plane, with
  series axes `ZYX`, or `YX` for a one-page file (also `QYX` and `IYX`, tifffile's letters for the pages of a
  multi-page TIFF without ImageJ or OME metadata; size-1 axes are ignored). Any compression tifffile decodes,
  either byte order. All files of one array have the first file's page count, height, width and dtype; one that
  differs raises when `read` reaches it, naming the file and both layouts. A TIFF with channels, time or colour
  samples, or an ImageJ stack stored behind a single page, raises with its axes.
- **Layout.** With N objects of P pages of h x w and `columns` tiles a row, object k (URL order, then name
  order) is the tile at row `k // columns`, column `k % columns`: its page z is the array's
  `[z, row * h : (row + 1) * h, column * w : (column + 1) * w]`. There are `ceil(N / columns)` rows; the tiles of
  the last row after object N - 1 are 0 on every plane.
- **Axes.** `zyx` `(P, rows * h, columns * w)`; `yx` when the files have one page. One matched file gives the
  file itself, `(P, h, w)`.
- **`columns`** (optional). Tiles per row. The default is the smallest square that holds the objects,
  `ceil(sqrt(N))`: 14 for 193 objects, so 14 rows of 14 with 3 tiles of fill. `columns` of N or more gives one
  row of N tiles and no fill.
- **Access.** `file` when every zip was staged whole (a deflated inner zip, or a server ignoring Range, raises
  `NeedsFetch` and is fetched with `io.fetch` at open); `chunk` when a zip is read by range (a plain URL, a
  stored member of an outer zip: its directory at open, each file's bytes when `read` asks). `read` inflates
  and parses only the files whose tiles the region's bounding box touches, and decodes only the pages asked
  for; a tile's page is decoded whole. `open_array` reads every bound zip's directory and the first matched
  file (its header only).
- **dtype.** The files', in native byte order. **Voxel size:** `None`, always. The files this was written for
  carry no calibration (no resolution tags, no `spacing` or `unit` in the ImageJ description), and the snippet
  does not look for one.

## What the montage means

- z is real: plane z of the array is page z of every object, so a z plane or a z run of a tile is the object's
  own. y and x are real inside a tile only. Which tile an object got is the order of the member names; objects
  that are neighbours in the montage are not neighbours in the specimen, and there is a seam at every multiple
  of h and w.
- The harness draws crops anywhere on a plane, not on the tile grid. A 256 x 256 crop of 32 x 32 tiles shows
  about 8 x 8 objects of one z plane, the ones at its edges cut.
- The fill is not data. It is at most `columns - 1` tiles, at the end of the last row, and its 0 cannot be told
  from a real 0 by value; its place follows from N and `columns`, as above. Where the files' own background is
  0 (masked objects) it continues the background; elsewhere it is a black block the files do not have.
- One array is one set of objects: a class, a folder, a donor. Tiles are not labelled, so what distinguishes two
  sets has to be two arrays (two globs or two URLs).

## Choosing params

No tool but this snippet is needed. Bind the zip and leave `glob` out (or give one that matches nothing): the
error from `harness smoke` lists every folder of the zip with its files counted by suffix, e.g.

```
params.glob is missing: ... Images.zip::F59/CD45.1.zip holds: CD45.1/All_3D/ (1 .csv, 193 .tif);
CD45.1/Mask_2D_Maximum/ (1 .csv, 193 .tif); CD45.1/Mask_3D/ (1 .csv, 193 .tif)
```

- `glob`: one folder per array, anchored at the folder (`CD45.1/All_3D/*.tif`). For one array over several
  inner zips whose folders differ by name, a pattern that starts with `*` (`*/All_3D/*.tif`). The inner zips
  themselves are in `harness list <outer zip url>`.
- `columns`: leave it out unless the record or the user of the crops wants a fixed width. Smoke's `shapes`
  shows the result: `rows * h` by `columns * w`.
- Whether the files are what `glob` assumes (grey stacks of one shape) is checked by the snippet: the first
  file at open, the others at `read`, with an error that names the file.

## Known limits

- The montage, above: positions across tiles mean nothing, crops cut objects at their edges, and up to
  `columns - 1` tiles are fill.
- A deflated inner zip is fetched whole at open even when one object is wanted, and so is every zip a binding
  names: its directory is at its end, inside the deflated stream. BBBC051's 34 class zips are 2.8 to 325 MB
  each, 3.26 GB together.
- Files are checked against the first when they are read, not at open, so a set that mixes shapes fails at
  the first crop that touches the odd file.
- Voxel size is never reported, also for files that do carry calibration.
- No channels, no time, no colour: grey z stacks and single planes only. No labels: where a set of masks is a
  set of TIFFs of the same shape it reads as an array, but nothing pairs object k of one glob with object k of
  another except their sorted names, and the counts must be equal (in BBBC051 they are not everywhere: the
  record counts 1222 `All_3D` and 1176 `Mask_3D` objects in F44/CD45.2).
- Object names are not exposed; tile k is the k-th name of the sorted listing.

## Example

`examples/bbbc051-human-kidney-cortex-nuclei-3d.yaml`: BBBC051 (NephNuc), DAPI-stained nuclei of human kidney
cortex cut out of confocal volumes, one 3.1 GB `Images.zip` at data.broadinstitute.org holding 34 deflated
class zips in three donor folders. Bound: the record's sample, `F59/CD45.1.zip` (2.8 MB, fetched whole), glob
`CD45.1/All_3D/*.tif`: 193 big-endian uncompressed ImageJ stacks of 7 x 32 x 32 `uint8`, as `zyx`
`(7, 448, 448)`, 14 x 14 tiles, the last 3 tiles fill. Every tile was compared with its file read directly by
tifffile (also for `Mask_3D`, and for `Mask_2D_Maximum`, which is `yx` `(448, 448)`), and 600 random regions
with the same region of the whole array. The outer glob was run on `Images.zip::F59/CD45.*.zip` with
`*/All_3D/*.tif`: 250 + 193 + 267 objects, `(7, 864, 864)`. The example binding's `snippets_commit` is the commit
before this snippet's own (a binding can't name the commit that adds it); a binding written by the worker names
a commit that contains the snippet.
