# vtp-cell-meshes-tiff-grid-krokicki-115

A label only. Fills the **closed triangle surfaces of segmented cells**, kept in one **VTK XML PolyData file
(`.vtp`)**, as a `zyx` instance label on the grid of the **TIFF stack** the cells were segmented in. Written for
the gastsim dataset (Zenodo 19795530, one 17.2 GB zip), where an embryo is

```
gastsim/microscopy/hmr/09/230517-RJ004-TL2_PLC.tif        ImageJ hyperstack TZYX 16 x 30 x 475 x 289 uint8
gastsim/segmentations/hmr/09/selected_embryo_t01.vtp      the cells of one time point: 35 MB of ascii XML
```

and a mesh file is

```
<VTKFile type="PolyData" version="0.1" byte_order="BigEndian" header_type="UInt32" compressor="vtkZLibDataCompressor">
  <PolyData>
    <FieldData> runID, repID, res_t, condition, z_orientation, timestamp, img_raw_file </FieldData>
    <Piece NumberOfPoints="27599" ... NumberOfPolys="55038">
      <PointData> 17 arrays </PointData>
      <CellData>  <DataArray type="Int64" Name="parentIndex" format="ascii" RangeMin="0" RangeMax="39"> ... 30 more
      <Points>    <DataArray type="Float64" Name="xyz" NumberOfComponents="3" format="ascii"> 2.39288e-05 4.03283e-05 ...
      <Polys>     connectivity, offsets
```

The header names a compressor, but every array of the files read is `format="ascii"`. Each cell is its own
closed surface (no point is shared between two cells), and `parentIndex` says which cell a triangle belongs to.

## Urls

Told apart by what they hold, so in any order; plain urls or zip members, no globs:

- **exactly one TIFF**, the stack the label pairs with (TIFF magic in its first 4 bytes). It is read for its z, y
  and x sizes and its ImageJ calibration, never a pixel. Time and channel axes are passed over: the grid is the
  same for every frame.
- **exactly one `.vtp`** (starts with `<?xml` or `<VTKFile`).

The error of a wrong set says how each url was read.

## The mapping

```
column, row, page (continuous) = (x, y, z) of a point in metres * 1e9 / voxel size in nm (x, y, z)
voxel (page k, row j, column i) = id + 1 of the cell whose surface encloses (i + 0.5, j + 0.5, k + 0.5), else 0
```

Coordinates are metres from the corner of the first voxel; x is the column, y the row, z the page; no axis is
mirrored and nothing is added. The file states none of this (no unit, no origin, no image size; the field
`z_orientation` = `RtoL` describes the embryo, not an axis to mirror), so it was measured on the tested embryo
(below). No param changes it. Each open checks what it can: a mesh with **less than half of its extent on the
grid** on some axis is refused, which is what other units, another image or a wrong voxel size give. A mesh
that passes the edge of the grid a little is cut there (in the tested file 173 of 27,599 points lie up to
0.39 um past the last page).

The fill is exact for voxel centres: page `k` cuts every triangle at `z = k + 0.5` into a line segment, the
segments of one cell close into outlines, and a pixel centre is inside when an odd number of outline crossings
lie to its left on its row. Where two cells claim one voxel (surfaces in contact overlap slightly) the lower id
keeps it.

**Which frame.** The label needs no time index. Which frame of the TIFF a mesh belongs to is the binding's
choice of raw (`tiff-zip-member-timepoint`, `t`): in `hmr/09`, `selected_embryo_tNN.vtp` is frame `t = NN - 1`
(measured for t01 and t08, below). Not every frame has a mesh (hmr/09: t01-t04, t06, t08-t10, t12, t14, t15).
Other folders were not measured: `crm/<NN>/selected_embryo_R<NN>_tNN.vtp` sits beside
`Sample_RawMemb<NN>_t<a>-<b>.tif` (33 meshes, t01 to t33, for the 33 frames the record gives crm/04, whose
runID is `crm0417` for t01 with a = 17, so t01 is presumably frame 0 there too); `segmentations/7cell/` has no microscopy folder and cannot be bound.

## The array

- **Axes** `zyx`, shape `(Z, Y, X)` of the TIFF. `uint16` (`uint32` past 65,535). Access `plane`: everything is
  read at open and a plane costs no bytes. `read` fills only the planes and the window it is asked for.
- **Values.** 0 for background, otherwise `id_array`'s value + 1.
- **Voxel size**: the TIFF's ImageJ calibration (`unit`, `XResolution`, `YResolution`, `spacing`), the same
  values `tiff-zip-member-timepoint` reports for the raw, or `voxel_size_nm`.

## Params, and how each is chosen

Neither needs `harness describe`.

- `id_array` (required): the name of the CellData array (or PointData array, where no CellData array has the
  name; its three points per triangle must agree) that numbers the cell of each triangle. Leave it out and the
  error lists every whole-number array of the file with its number of values, their range and whether each
  value's triangles form a closed surface, e.g. `parentIndex (CellData): 40 values 0..39, each a closed surface;
  contactid (CellData): 40 values 0..39, 40 of them not closed surfaces; ...`. Choose the array with one closed
  surface per value and as many values as the file has cells: `parentIndex` in these files. (`reject` and
  `filter_analyse` also pass as "closed" because they hold one value for the whole file; `lineageid0..4` are
  digits of a lineage code that several cells share, 9 or 37 values for the 40 cells; the crm files also have
  `parentIndexCanonical`, 13 values 3..569 for 13 cells.) A binding without `id_array` reaches the snippet
  (`snippet.yaml` does not mark it required) so that this list is shown. An array that is missing, not whole numbers, negative, or whose values are not closed surfaces is
  refused with the same list.
- `voxel_size_nm` (optional): `[z, y, x]` in nm, for a TIFF that does not state its voxel size, which the error
  of such a TIFF says together with what the TIFF has (the crm stacks are uncalibrated). The value comes from
  the dataset's own description, not from a file this snippet reads. Given for a calibrated TIFF it replaces
  the TIFF's values.

## The .vtp reader

- One `<Piece>`; `<Points>` (three components) and `<Polys>` `connectivity` and `offsets`, triangles only.
- Arrays as `format="ascii"`, `"binary"` (inline base64) or `"appended"` (`<AppendedData encoding="raw">` or
  `"base64"`), uncompressed or `vtkZLibDataCompressor` (any number of blocks), `byte_order` LittleEndian or
  BigEndian, `header_type` UInt32 or UInt64. Only ascii occurs in the files read; the others are tested on
  synthetic files only.
- Only the arrays needed are decoded: the points, the polygons and `id_array` (0.4 s for the 35 MB file).
  String arrays (`cellName`) cannot be ids.

## Refused, at open

- urls that are not one TIFF and one .vtp; unknown params.
- A TIFF without a z axis, or with an axis that is not t, c, z, y or x; a TIFF without calibration when
  `voxel_size_nm` is not set; a `voxel_size_nm` that is not three positive numbers.
- XML that is not a `<VTKFile type="PolyData">`, several pieces, polygons that are not triangles (the error
  gives their sizes), a file whose surfaces are strips, point numbers outside the points, another compressor
  (LZ4, LZMA: named), an array that cannot be decoded (named).
- `id_array` as above; a mesh mostly off the grid as above.

## Known limits

- **Measured on one embryo** (hmr/09, t01 and t08). The crm, wt and other hmr folders were not read against
  their images; one crm mesh (crm/04 t01) was parsed: same ascii layout, 13 cells, x 4.5..39.5, y 7.0..57.5,
  z 7.6..26.1 um, for an uncalibrated 114 x 256 x 184 stack whose voxel size the binding has to state.
- **Ids are per file.** `parentIndex` numbers the cells of one file (40 at t01, 64 at t08); the same cell need
  not keep its number between time points. The cell names (`cellName`) are strings and are not read.
- The deflated zip members are fetched whole: 20 MB for the TIFF (the raw's, from the cache in the same job),
  about 10 MB per mesh file (35 to 43 MB inflated, held in memory while it is parsed).
- One mesh file per array, one piece, triangles only; no smoothing, no anti-aliasing: a voxel is in or out by
  its centre.
- A cell is cut at the grid's edge, so its filled volume there is less than the mesh's.

## Tested on

`examples/zenodo-19795530-celegans-gastrulation-meshes.yaml`: hmr/09, the PLC (membrane) file at `t = 0` and
`t = 7` as raws, with the labels of `selected_embryo_t01.vtp` and `selected_embryo_t08.vtp`, `id_array:
parentIndex`.

The score below is the mean of the PLC image on the label's in-plane outlines minus its mean inside the cells,
over the whole volume (grey levels, uint8; the membranes are the bright part of this channel).

- **The mapping** (t01, frame 0):

  | read as | score |
  |---|---|
  | the mapping above | **1.04** |
  | x mirrored / y mirrored / z mirrored | -0.14 / -0.04 / 0.03 |
  | two or three axes mirrored | -0.15 to -0.05 |
  | one page down / up | 0.87 / 0.91 |
  | half a page down / up | 0.99 / 1.01 |
  | three pages down / up | 0.35 / 0.48 |
  | three pixels aside in x | 0.74 / 0.97 |
  | three pixels aside in y | 0.79 / 0.92 |

  In x and y the score is flat within a pixel (1.01 to 1.07 from -0.5 to +1 pixel; a pixel is 0.13 um), so the
  half-pixel origin is not resolved in the plane; in z the corner origin scores above half a page either way.
- **The frame.** t01 on frames 0 to 3: **1.04**, 0.50, 0.38, 0.31, then falling to -0.21 at frame 15. t08 on
  frames 6, 7, 8: 0.30, **1.17**, 0.52, and under 0.16 on every other frame.
- **The fill** (t01): 40 ids on 28 of the 30 pages, 1,748,737 voxels (42% of the volume). For the 34 cells that
  lie inside the grid, filled volume / mesh volume is 0.982 to 1.004 (median 0.992); in total 22,779 of
  22,956 um3. `harness describe --binding`: on page 3 each of the 14 ids is one 4-connected component, on
  page 9 24 of 25 and on page 15 29 of 31 (a cell that is not convex can meet a page twice).
- **Harness.** `smoke` ok from an empty cache, 40,105,782 bytes fetched, shapes `[30, 475, 289]` for both raws
  and both labels; the two warnings are the label dtype, which the record gives as `unknown`. `crop --n 4`
  (seed 1) made 4 crops without errors, the overlay's outlines on the membranes; `verify` reports only
  `crop.json has no licence`: the Record block of the issue has no licence field.
- **Synthetic files** (54 tests, not part of this directory since a snippet PR adds nothing outside it): a box
  and an oblique octahedron filled against a point-in-solid test of every voxel centre, from ascii, inline
  base64 and appended raw / base64 files, each uncompressed and zlib in several blocks, both byte orders, UInt32
  and UInt64 headers, header and data encoded as one base64 stream or two; Float32 points; ids from PointData;
  urls in either order and files that must be fetched whole; any region (ints, negative ints, slices, steps,
  reversed, empty, out of range) and every window of a plane against the same part of the whole array; faces
  exactly on voxel centres; a mesh cut by the grid's edge; the lower id in a shared voxel; uint32 ids;
  `voxel_size_nm`; and every error named above.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
