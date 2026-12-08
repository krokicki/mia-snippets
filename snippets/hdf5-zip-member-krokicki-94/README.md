# hdf5-zip-member-krokicki-94

Reads one dataset of one HDF5 file with `h5py`, from a zip member (`<zip url>::<member>`) or a plain URL
(https, public `s3://`). Exactly one URL per array; the dataset is chosen by the required `key` param, so a
file holding both `/raw` and `/label` is bound twice, once per key. A MATLAB v7.3 MAT-file is an HDF5 file
and is read the same way; a Microscopy Image Browser (MIB) `.model` is one, with the label volume at
`mibModel`.

Supersedes `hdf5-zip-member`. A dataset stored in `yx`, `zyx` or `czyx` order and bound without `axes` reads
exactly as before. Three things differ.

## What hdf5-zip-member read wrong

1. **Blocks came back in storage order.** With `axes: zxy`, `read({"z": k, "y": rows, "x": cols})` returned
   an (x, y) block. The crop job takes a block as (y, x), and a 256 × 256 box is square, so nothing failed:
   every label crop was the right region, transposed. This snippet presents every array with its axes in
   `czyx` order (`axes`, `shape`) and returns blocks in that order, whatever the file stores. `axes` still
   names the storage order.
2. **A MATLAB variable was taken as `zyx`.** MATLAB writes its arrays to HDF5 with the dimensions reversed,
   so a (row, column, slice) volume is stored (slice, column, row). A dataset carrying the `MATLAB_class`
   attribute now defaults to `xy` (rank 2) and `zxy` (rank 3). Where the label has other sides than its raw,
   the old default was caught by the shape check; on a square image it was a silent transpose.
3. **No way to say an axis runs the other way.** `flip` does (below).

On `figshare-31894429-anaeramoeba-symbiosome-fib-sem` both 1 and 3 applied: the whole-cell mask was read
transposed inside each crop and upside down in the volume, so its outline followed nothing in the image.

## What it reads

- **Access.** A stored zip member or a plain file on a server that honours Range is opened with `io.open`
  and handed to h5py's file-object driver: only the superblock, the object headers h5py walks and the chunks
  under the requested region are fetched, through `io`'s 1 MiB block cache. The array reports
  `access: chunk` for a chunked dataset and `access: plane` for a contiguous one. A deflated member (or a
  server without Range / Content-Length) raises `NeedsFetch`; the snippet then stages the whole file with
  `io.fetch` (`access: file`) and opens the local path.
- **Axes.** Storage order by rank: 2 → `yx`, 3 → `zyx`, 4 → `czyx`; for a MATLAB variable 2 → `xy`,
  3 → `zxy`. Any other rank, or another storage order, needs `params.axes`. The array's own `axes` and
  `shape` are those letters sorted into `czyx` order: `mibModel`, stored `[1725, 1676, 1070]`, is `zyx`
  `[1725, 1070, 1676]`.
- **Reads.** The region is turned into one h5py hyperslab in storage order (a flipped axis mirrored, a
  backward slice read forward), then reversed and transposed in memory. Nothing outside the region's
  chunks is decoded. Slices of either direction and any step are read.
- **Voxel size.** The `element_size_um` attribute (ImageJ HDF5 plugin / ilastik convention: µm per spatial
  dimension, in storage order), read from the dataset's attributes, else from the file root. Converted to nm.
  `None` when absent, when its length does not match the spatial axes, when a value is not positive, or when
  the binding sets `ignore_element_size_um`. A MIB model carries none (see the limits).
- **dtype** is the dataset's own; nothing is cast. A dataset that is not an array of numbers (MATLAB cell
  references, text, a compound) is refused.

## Params

- `key` (required): HDF5 path of the dataset, e.g. `raw`, `/label`, `mibModel`. An empty key, or one that
  is not a dataset of the file, raises an error that lists the file's numeric datasets with dtype and stored
  shape, for example

  ```
  no dataset '?' in the file; datasets (dtype, stored shape): BoundingBox (float64 [6, 1]),
  mibModel (uint8 [1725, 1676, 1070]), modelMaterialColors (float64 [3, 96]), modelType (float64 [1, 1]),
  modelVariable (uint16 [8, 1])
  ```

  Choose the one whose shape is the raw's (in some order). MATLAB's `#refs#` group, where it keeps the
  contents of cells, is left out of the list. The loader refuses a binding without `key` before the file
  is opened, so to see the list bind any key, e.g. `key: "?"`.
- `axes` (optional): one `czyx` letter per dataset dimension, in **storage** order, `y` and `x` among them.
  Use it only when the default by rank is wrong (a `zcyx` file; a MATLAB array whose third dimension is a
  channel: `cxy`), and give the reason in the binding's `reasons`. The stored shape in the error above, set
  against the raw's shape, says which dimension is which when the sides differ. A value that does not fit
  the dataset's rank is refused with the stored shape.
- `flip` (optional): letters of the dataset's axes whose index is reversed, e.g. `y`: index `i` then reads
  stored index `n - 1 - i`. For a label whose rows (or columns, or planes) run opposite to the paired raw's
  as that raw's snippet returns them. A letter the dataset does not have is refused with its axes.

  The file cannot say this, since it depends on how the raw is read, so it is set on evidence, given in
  `reasons`:
  - **A MIB model over an MRC volume read by `mrc-http-3` (or another reader that returns rows in stored
    order): `flip: y`.** An MRC file's first stored row is the bottom of the picture (the MRC/IMOD origin
    is bottom-left), and the model's row 0 is the top of the picture as MIB showed it, which is the MRC's
    last stored row. Measured on the example dataset only; z and x were not reversed there.
  - Otherwise by looking: read one whole plane of the raw and of the label where the label has an outline
    that a visible structure should explain (a cell edge, a membrane), and see which direction puts the
    outline on it. A plane far from the middle of z tells a reversed z from a true one, which the middle
    plane cannot. Neither `harness smoke` nor `harness describe --binding` shows a reversed axis: shapes,
    ids and component counts are the same either way.
- `ignore_element_size_um` (optional, bool): `true` reports `voxel_size_nm: None` even though the file has
  the attribute. For files whose attribute is known to be wrong (e.g. a placeholder `[1, 1, 1]`), with the
  reason in the binding.

## MIB model files

A `.model` saved by MIB in its MATLAB format starts with `MATLAB 7.3 MAT-file` and holds:

| dataset | what |
|---|---|
| `mibModel` | the label volume, uint8 (`modelType` 63) or wider; MATLAB height × width × depth, stored `[depth, width, height]`; id 0 is background, id *k* the *k*-th material |
| `modelMaterialNames` | a cell of the material names, one reference per material into `#refs#` (UTF-16 code units) |
| `modelMaterialColors`, `modelType`, `modelVariable` | colours, the id capacity, and the name `mibModel` |
| `BoundingBox` | `[xmin, xmax, ymin, ymax, zmin, zmax]` of the volume in the image's units |

Bind it with `key: mibModel` and no `axes`. A model with one material is `binary`; with several its ids are
the materials in the order of `modelMaterialNames`, which the record's class list should match.

## Known limits

- One dataset per array; groups, soft/external links to other files and virtual datasets are not resolved
  beyond what h5py does by default (external links need a file h5py cannot reach through `io`).
- The MATLAB default is for image arrays as MATLAB holds them, rows first. A rank 3 MATLAB array whose last
  dimension is a channel or time, and any of rank 4 or more, needs `axes`.
- `flip` is the binding's claim; the snippet cannot check it against the raw.
- No voxel size for a MIB model: `BoundingBox` gives the extent in the image's units without naming the
  unit. (Here `(max - min) / (n - 1)` is 8.43, 8.43 and 8.0 nm if the unit is µm, the raw MRC's voxel size.)
  No other voxel-size conventions (`resolution`, `pixelResolution`, OME-NGFF-in-HDF5) are read either.
- Material names are not exposed through the array; the class list comes from the record.
- Over Range, h5py's metadata walk (superblock, object header, B-tree or chunk index) costs one 1 MiB block
  per distinct region it touches; files with metadata scattered through the data can cost several blocks
  to open. Listing the datasets for an error walks every group.

## Example

`examples/figshare-31894429-anaeramoeba-symbiosome-fib-sem.yaml`: two FIB-SEM volumes as MRC files
(`mrc-http-3`) and the whole-cell MIB model of the first, `9235_1_Whole_cell_for_calculation_260129.model`
(31.6 MB, `mibModel` uint8 stored `[1725, 1676, 1070]` in gzip chunks of `[1, 59, 1070]`, ids 0 and 1,
material `whole_cell`), bound with `key: mibModel` and `flip: y` and presented as `zyx`
`[1725, 1070, 1676]`, the raw's shape. The file is read by range: a 256 × 256 crop decodes the five or six
chunks its columns span (one 1 MiB block of the file in the test).

The check behind `flip: y`: whole planes z = 300, 862 and 1400 of the raw with the mask outline drawn over
them. With y reversed the outline runs along the plasma membrane all the way round the cell on each plane;
as stored it crosses the resin above the cell and cuts through the cytoplasm. Reversing z as well, or
instead, fits neither z = 300 nor z = 1400. In crops made by `harness crop` (seed 1), the crop at z = 1180,
y = 189, x = 1002 shows the label edge on the cell's edge against the resin, where the superseded reader
drew two closed outlines unrelated to the image.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
