# amiramesh-lattice-krokicki-111

Reads the lattice of one binary AmiraMesh file (`.am`, written by Amira and Avizo): a label field or an image
volume, from a zip member (`<zip url>::<member>`) or a plain URL. Exactly one URL per array. The snippet parses
the format itself, with numpy only.

Written for the Avizo segmentation of `edinburgh-datashare-9192-coccolith-cryo-ptycho-tomo`, a label field of
1792 x 1792 x 480 bytes compressed with HxByteRLE, which no snippet read ("not a TIFF file: header=b'# Av'").

## What it reads

An AmiraMesh file is a text header and, after a line `@1`, one binary data stream:

```
# Avizo BINARY-LITTLE-ENDIAN 2.1
define Lattice 1792 1792 480
Parameters {
    Materials {
        Exterior { Color 0.7 0.8 0.8 }
        Extracellular_coccoliths { Id 7, Color 1 1 0, ... }
        ...
    }
    Units { Coordinates "µm" }
    BoundingBox 0 1791 0 1791 0 479,
    CoordType "uniform"
}
Lattice { byte Labels } @1(HxByteRLE,26657171)
@1
<26657171 bytes>
```

- **First line.** `# AmiraMesh ...` or `# Avizo ...`, with `BINARY-LITTLE-ENDIAN` or `BINARY` (big-endian). An
  ASCII AmiraMesh and Amira's other formats (HyperSurface) are refused with the line they start with.
- **Lattice.** `define Lattice nx ny nz`, x fastest in the stream, then y, then z: the array is `zyx` with shape
  `(nz, ny, nx)`. `define Lattice nx ny` is `yx`. Plane `z` is the stream's z-th plane and row `y` its y-th row;
  nothing is flipped.
- **One stream on the Lattice**, one value per voxel: `byte` (uint8), `short`, `ushort`, `int`, `float`,
  `double`. A file with several streams, a stream on something else than a Lattice (a surface's `Nodes`, the
  `Coordinates` of a stacked or rectilinear grid) or several values per voxel (`float[3]`) is refused with what
  the file defines and declares.
- **Encoding.** Raw, or `HxByteRLE` for bytes: runs of a count byte `n` and a payload, `n < 128` repeating the
  next byte `n` times, `n >= 128` copying the next `n - 128` bytes. Runs cross row and plane ends. `HxZip` and
  any other encoding are refused by name.
- **Reads.** A raw stream is read by position: the rows of the region and nothing else (`access: plane`; by range
  requests when the server takes them). An RLE stream has no index, so the snippet makes one while it reads: it
  scans the count bytes forward from where it stopped last, as far as the plane asked for, and keeps for every
  plane the stream offset of its first run. A read then decodes the runs of its own planes. Its `access` is
  `file`: the first read of a plane needs the stream up to it. The last decoded plane is kept, so several boxes
  of one plane decode it once.
- **A deflated zip member** (or a server without Range) raises `NeedsFetch`; the member is staged whole with
  `io.fetch` and read from the local file (`access: file`).
- **dtype** is the stored type in native byte order. Nothing is cast or scaled.
- **Voxel size.** From `BoundingBox` (the centres of the first and last voxel on x, y, z) and
  `Units { Coordinates }`: `(max - min) / (n - 1)` in that unit, in nm. `None` when the header has no unit, no
  box, a unit the snippet does not know, an axis of one voxel, another `CoordType` than `uniform`, or a spacing
  of exactly 1 on every axis. That last box (`0 nx-1 0 ny-1 0 nz-1`) is the one Amira and Avizo give a stack
  that was loaded without a voxel size, and this dataset's file has it with unit `µm`: 1 µm voxels are not what
  a ptychographic tomogram of 1792 pixels across single cells has, and the record found no calibration either.

## What a label's values mean

A label field stores, for each voxel, **the position of its material in the header's `Materials` list**, from 0.
The first material is `Exterior`, the background, so 0 is "no label". The `Id` that a material carries in the
header is Amira's own bookkeeping and is *not* the stored value. In this dataset's file the two differ:
`Extracellular_coccoliths` has `Id 7` and is stored as 1; the Ids run to 61 and repeat (42 to 46 each name two
materials), and the stream holds 0 to 54, for 55 materials.

Without params the snippet returns the stored values. The array has the names as `materials` (a list, the stored
value being the index), and any error about `materials` lists them.

## Params

- `materials` (optional, for a label field): the names of the materials to keep, in id order. The value
  returned is the entry's position from 1; an entry may be a list of names that share one id; every material
  that no entry names reads as 0. `materials: [Extracellular_coccoliths]` is a binary mask of that material;
  `materials: [[Stage_1, Stage_1a], [Stage_2, Stage_2a]]` returns 1 and 2.

  How to choose it: from the file. Bind the label with `materials: ['?']` and run `harness smoke`; the error
  lists every material with its stored value and Id:

  ```
  ValueError: params.materials names '?', which is not a material of the file; the file's materials, by the value
  stored for each (its position in the header's Materials; Id is not the stored value): 0 Exterior,
  1 Extracellular_coccoliths (Id 7), 2 Stage_4 (Id 8), 3 Stage_2 (Id 9), 4 Stage_1 (Id 10), 5 Stage_3 (Id 11), ...
  ```

  Leave it out when every material belongs to the label as bound, as here. A name the file does not have, a name
  given twice, a value that is not a list of names, more entries than the dtype holds, a file whose header
  names a material twice, or a float lattice is refused at open. A stored value beyond the Materials list is
  refused at read when `materials` is set (it has no name to keep or drop it by), and returned as stored
  otherwise.

No param needs `harness describe` to be chosen.

## The file of `edinburgh-datashare-9192-coccolith-cryo-ptycho-tomo`

`Avizo segmentation.zip` (1.85 MB) holds
`Full calcified morphology 26-03-2026-files/tomo_delta_SAM2_FC_id_456_capil2_S00034_to_S01444_FBP_ram-lak_freqscl_1.00_2.labels.am_2.am`,
deflated, 26,870,647 bytes: a header of 213,475 bytes (Materials, `Units`, the `Seeds` and `Limits` of Avizo's
segmentation editor) and an HxByteRLE stream of 26,657,171 bytes with 13.3 million runs, 96,681 of them literal.
It decodes to exactly 480 x 1792 x 1792 voxels; one count byte is left over at the stream's end.

Stored values, all 480 planes read: 99.62 % are 0 (Exterior); 1 (`Extracellular_coccoliths`) has 4,947,426
voxels; the other 49 values that occur have 642 to 63,543 voxels each. Values 2, 12, 15 and 36 (`Stage_4`,
`Stage_2c`, `Stage_3d`, `Stage_4E`) have none.

| stored | material | | stored | material |
|---|---|---|---|---|
| 0 | Exterior | | 18–23 | Stage_1E … Stage_1J |
| 1 | Extracellular_coccoliths | | 24–29 | Stage_2E … Stage_2J |
| 2, 3, 4, 5 | Stage_4, Stage_2, Stage_1, Stage_3 | | 30–35 | Stage_3E … Stage_3J |
| 6, 7, 8, 9 | Stage_4a, Stage_3a, Stage_2a, Stage_1a | | 36–41 | Stage_4E … Stage_4J |
| 10, 11 | Stage_1c, Stage_1d | | 42 | extracellular |
| 12, 13 | Stage_2c, Stage_2d | | 43–48 | stage_0a … stage_0f |
| 14, 15 | Stage_3c, Stage_3d | | 49–54 | Material50, 53, 55, 57, 59, 62 |
| 16, 17 | Stage_4c, Stage_4d | | | |

The record's class table gives `Extracellular_coccoliths` id 7 and `Stage_4`, `Stage_2`, `Stage_1`, `Stage_3`
ids 8 to 11: those are the header's `Id` values. As stored, and as this snippet returns them, they are 1 to 5.

## Known limits

- One stream, on a uniform Lattice, one value per voxel; raw or HxByteRLE. `HxZip`, ASCII files, stacked and
  rectilinear coordinates, vector and colour fields, surfaces and multi-stream files are refused, not read.
- The stored value is taken as the position in `Materials`. That is how Amira and Avizo write label fields and
  what this file shows; a writer that stored the `Id` instead would be read wrongly, and nothing in the file
  says which it did. Values above the list's length are a sign of it (refused with `materials`).
- A voxel size of exactly 1 unit on every axis is taken as uncalibrated and reported as `None`, also in a file
  whose voxels really are 1 µm. The header's `TransformationMatrix`, if any, is not read.
- Of the raw path only what synthetic files exercise is tested: the dataset's file is HxByteRLE in a deflated
  member. Raw streams of every type in both byte orders, 2D lattices, stored members and RLE over range reads
  were checked on files written for the test.
- The first read of a plane of an RLE stream scans the stream from where the last scan stopped; planes are best
  read in rising order. For this file the whole scan takes 0.2 s.
- The header is searched for its data section within the first 64 MiB.
- Material colours and the editor's `Seeds` and `Limits` are parsed and not used.

## Example

`examples/edinburgh-datashare-9192-coccolith-cryo-ptycho-tomo.yaml`: the delta and beta tomograms as two raw
volumes (`image-tiles-glob-krokicki-9`, one TIFF per plane) and the label field on the delta volume, as stored.

- `harness smoke`: ok; raw `[480, 1792, 1792]` twice, label `[480, 1792, 1792]`, no warnings, 12.5 MB.
- `harness describe --binding`: label `zyx` uint8, `access: file`, `voxel_size_nm: null`; on planes 48, 144,
  240, 336 and 432 `fraction_nonzero` 0.009 to 0.021, 4 to 12 ids per plane between 1 and 54, with several
  components per id (median 2 to 6), as semantic ids look.
- `harness crop --n 6` and `harness preview`: 6 crops, no errors; on the delta crops the label outlines follow
  the bright coccolith shells around the cells.
- Against a decoder written as a plain loop over the runs: planes 0 to 11 equal voxel for voxel, and the
  histogram of all 1,541,406,720 voxels equal. Opening the array takes 2.4 s (the member is fetched and
  inflated), the first patch 0.03 s, a patch of an indexed plane 2 ms, all 480 planes 5 s.
- Orientation and plane order, looked at through the two snippets: planes 100 and 380 of the label drawn over
  planes 100 and 380 of the delta raw, whole plane. In both, the labels are rings on the shells of the same few
  cells and small arcs inside others; the two planes show different cells, so the planes are not in reverse
  order, and the sample is not symmetric, so no axis is mirrored.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
