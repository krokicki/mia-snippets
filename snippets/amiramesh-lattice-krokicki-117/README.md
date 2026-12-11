# amiramesh-lattice-krokicki-117

Reads one lattice (a regular 3D or 2D grid of values: an image volume or a label field) of one Amira Mesh
file, `.am`, from a zip member (`<zip url>::<member>`) or a plain URL. Exactly one URL per array. No other
snippet reads Amira Mesh.

Written for `zenodo-21068509-sbf-sem-golgi-nuclei-cell-models`: four SBF-SEM volumes saved by Microscopy
Image Browser (MIB) as `# AmiraMesh BINARY-LITTLE-ENDIAN 2.1`, deflated members of two Zenodo zips, each with
MIB `.model` label files (MATLAB 7.3 HDF5) that `hdf5-zip-member-krokicki-103` reads.

## The format, as this snippet reads it

```
# AmiraMesh BINARY-LITTLE-ENDIAN 2.1          first line: AmiraMesh or Avizo, and the byte order
define Lattice 181 192 327                    nx ny nz; x runs fastest in the data, then y, then z
Parameters {
    im_browser { ... XResolution 316334.3081, ResolutionUnit "Inch", ... }     (MIB's own block)
    BoundingBox -439.617470 -425.164410 34.751870 50.081590 50.903800 76.943930,
    CoordType "uniform"
}
Lattice { byte Data } @1                      type, name and data section of the lattice's values
# Data section follows
@1
<181 * 192 * 327 bytes>
```

- **Header.** Text up to the first line that is a section marker and nothing else (`@1`). It is found by
  scanning, 64 KiB at a time, so a header of any length is read (up to 64 MiB; the header of these files is
  1.7 kB, a `Parameters` block with MIB's file history). `define` lines and data declarations are matched as
  whole lines, so a `BoundingBox` or an `@1` quoted inside a string of the `Parameters` is not taken for one.
- **Byte order.** `BINARY-LITTLE-ENDIAN` is little-endian, `BINARY` (`# AmiraMesh 3D BINARY 2.0`) big-endian;
  arrays are returned in native order. `ASCII` files are refused.
- **Type.** `byte` → uint8, `short` → int16, `ushort` → uint16, `int` → int32, `float` → float32, `double` →
  float64; nothing is cast or rescaled. Any other type is refused with the list.
- **Axes and shape.** `define Lattice nx ny nz` is presented as `zyx`, shape `(nz, ny, nx)`: plane `z` is the
  z-th block of `ny` rows of `nx` values, **in file order, no axis reversed**. `define Lattice nx ny` is `yx`.
  A vector lattice (`float[3] Data`, the components interleaved per voxel) is `czyx`.
- **Encoding.** A declaration without one (`@1`) is raw. `@1(HxZip,<bytes>)` is one zlib stream and
  `@1(HxByteRLE,<bytes>)` Amira's run-length code for label fields (a count byte, then one value repeated
  `count` times, or with the top bit set `count & 127` values as they are). Any other encoding is refused.
- **Several sections.** A file may declare more data than one lattice (`Lattice { byte Labels } @2`, the
  coordinates of a rectilinear grid). The section wanted is reached by stepping over those before it by
  their declared sizes and checking the marker line of each; binary data is never searched for a marker.
- **Reads.** A raw section is read by rows: of each plane the region touches, the bytes from its first row
  to its last, then cut in x. A 256 × 256 patch of a 2000 × 1500 plane costs 384 kB of rows. Slices of
  either direction and any step are read. An encoded section cannot be entered midway: it is read and
  decoded whole on the first `read` and kept in memory.
- **Access.** `chunk` for a raw section in a stored zip member or a plain file on a server that honours
  Range (`io.open`). A deflated member raises `NeedsFetch`: the file is staged with `io.fetch` and read from
  the staged file plane by plane (`access: file`), nothing held in memory. `file` also for an encoded
  section.
- **Voxel size**, nm per axis, from the `BoundingBox` of a lattice with uniform coordinates. The box gives the
  positions of the first and last voxel centres (`x0 x1 y0 y1 z0 z1`), so the spacing of an axis is its
  extent over `n - 1`. An Amira Mesh bounding box has no unit of its own; the unit is, in this order:
  1. `params.unit`;
  2. `Units { Coordinates "<unit>" }` in the `Parameters`, which Amira writes when its unit management is on;
  3. for a file MIB wrote (an `im_browser` block): the one unit of nm, um, mm, cm, m, angstrom in which the
     box's x spacing agrees within 1 % with MIB's own pixel size, `XResolution` pixels per `ResolutionUnit`
     (Inch or Centimeter). BStem01: 25.4 mm / 316334.3081 = 80.295 nm, and the box gives 0.080295 per voxel
     in x, so the box is in um.

  `None` when there is no bounding box, the coordinates are not uniform, an extent is not positive, the file
  names a unit the snippet does not know, or no unit is known.

## Params

Both optional; the dataset this was written for sets neither.

- `data`: the name of the lattice to read, for a file that declares more than one. The name is the word
  before the closing brace of the declaration (`Data`, `Labels`). Bind the file without it: a file with one
  lattice opens, and one with several raises an error that lists them, e.g.

  ```
  the file holds more than one lattice: set params.data to the name of the one to read, one of ['Labels',
  'Data']; the file declares: Coordinates { float xyz } @1; Lattice { byte Labels } @2; Lattice { byte Data }
  @3 (it defines Lattice [7, 9, 3], Coordinates [19])
  ```

  The image is the one whose type is the record's dtype; a label field is usually `byte Labels` with
  HxByteRLE. A name that is not in the file raises the same list. A file with no lattice at all (a surface,
  a spatial graph) says so and lists what it declares instead.
- `unit`: the unit of the bounding box, one of `nm`, `um`, `mm`, `cm`, `m`, `angstrom`. Set it only when
  `voxel_size_nm` is `None` without it (`harness describe --binding` shows it) and the record or the
  dataset's description states the voxel size: choose the unit in which the reported shape and the stated
  size give the file's bounding box, and say so in `reasons`. It overrides a unit the file states. Another
  word is refused with the list.

`harness describe` is not needed for either: the choices are in the errors above.

## Pairing with MIB models

MIB's `.model` beside an `.am` is read by `hdf5-zip-member-krokicki-103` (`key: imOut` or `key: model`; its key
error lists which the file has) with its MATLAB default axes and **no `flip`**: a model is on the grid of the
Amira Mesh volume as this snippet presents it. Measured on all six models of the dataset, see below. (The same
models over an MRC volume need `flip: y`, as that snippet's README says; over Amira Mesh they do not.)

## Tested

Synthetic files through the loader and the harness's range server (24 tests, not part of the PR since CI
takes the snippet directory only): every type in both byte orders; regions with ints, steps, backward and
empty slices; a patch costing only its rows; headers of 0.2 kB to 300 kB with the marker on a block boundary;
HxZip and HxByteRLE sections and a corrupt RLE stream; a vector lattice; a file with three sections and two
lattices; a 2D lattice; a stored and a deflated zip member; the voxel size from each source of the unit; each
refusal.

`examples/zenodo-21068509-sbf-sem-golgi-nuclei-cell-models.yaml`, the whole dataset: the four `.am` volumes
as raw and the six models as labels.

- `harness smoke`: ok, raw `zyx` uint8 `[327, 192, 181]`, `[294, 213, 167]`, `[292, 245, 122]` and
  `[847, 685, 651]`, each label on its raw's shape; 276.6 MB fetched with an empty cache (all ten members are
  deflated, so they are the dataset). Warnings: the complete-volume models are uint16 where the record says
  unknown.
- `harness describe --binding`: `voxel_size_nm` z 79.88, y 80.26, x 80.29 (BStem01), z 80.00, y 80.05, x 80.07
  (BStem02), z 80.00, y 80.22, x 80.40 (BStem03), z 80.00, y 80.07, x 80.08 (complete volume); the record says
  80 nm. Raw p1–p99 on the middle plane 70–152, 71–227, 73–206 and 62–255. Cropped-cell models 1–3 ids per plane (semantic), complete-volume models
  3–33 ids per labelled plane with median_components 1.0–1.5 (instance).
- Orientation of the labels against the raw, for each of the six pairs and all 8 combinations of z, y and x
  flips: the mean raw step across in-plane label edges over the mean raw step everywhere.

  | pair | unflipped | best of the 7 flips |
  |---|---|---|
  | BStem01, 02, 03 (every plane) | 1.41, 1.41, 1.41 | 1.12, 1.12, 1.07 |
  | complete volume, cell outlines (every 6th plane) | 1.86 | 1.39 |
  | complete volume, nuclei | 1.81 | 1.27 |
  | complete volume, Golgi | 1.47 | 1.49 (z and x) |

  The Golgi model covers 0.14 % of the volume and the number does not separate it. It is on the grid of the
  other two by Zenodo's statement and by eye: drawn over the raw unflipped, its ribbons lie in the cytoplasm
  of the cells whose outline and nucleus the other two models trace.
- `harness crop --n 8` on the example and `--n 6` on its three cropped cells alone, then `harness preview`:
  14 crops, none rejected; 256 × 256 from the complete volume (20.5 µm), 122 × 122 whole-width crops from
  BStem03. In the previews the cell outlines run along the plasma membranes and the nucleus outlines along
  the nuclear envelopes. `harness verify` reported one error per crop, `crop.json has no licence`: the Record
  block of the issue, which the test used as `record.yaml`, carries no licence field.

## Known limits

- Tested on real files of one writer (MIB) and one kind: little-endian, `byte`, raw, one lattice. Big-endian
  files, the other types, HxZip, HxByteRLE, vector lattices and files with several sections were read from
  synthetic files written for the test from the format's documentation as the author knows it; none of
  these was checked against a file written by Amira itself.
- An encoded section is decoded whole into memory on the first read, and HxByteRLE in a Python loop over its
  runs. A lattice too large for the job's memory fails there with `MemoryError`.
- ASCII Amira Mesh files, the type `complex` and types this snippet does not list are refused, not read.
- Only uniform coordinates give a voxel size. A rectilinear or curvilinear lattice reads its values and
  reports `voxel_size_nm: None`; its coordinates section is stepped over, not interpreted.
- The unit found for a MIB file rests on MIB writing its pixel size as `XResolution` per `ResolutionUnit`
  beside the bounding box. It is inferred from x and applied to all three axes.
- The bounding box's origin is not used, and nothing else of the `Parameters` (materials of a label field,
  colours, MIB's history) is exposed through the array: class names come from the record.
- One lattice per array. A label field's `Materials` ids are returned as stored.
- A zip member that is deflated is fetched whole whatever the region asked for: 238 MB of zip for the 378 MB
  complete volume.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
