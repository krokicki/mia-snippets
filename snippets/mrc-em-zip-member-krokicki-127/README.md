# mrc-em-zip-member-krokicki-127

Reads cryo-electron tomograms stored as **MRC** or as **EM** (the TOM toolbox format, `.em`) from a zip member
(`<zip url>::<member>`) or a plain URL, and **EM motive lists** (the particle tables of TOM, AV3, PyTom and
ArtiaX) as a label on the tomogram they were picked in. Written for `zenodo-7116187-artiax-demo-tomograms`,
whose two zips deflate every member: `mrc-http-3` stops there with `NeedsFetch`, and no catalog snippet reads
the EM format.

| urls | what comes back |
|---|---|
| one: an MRC or EM volume | the volume, `zyx`, in the file's dtype |
| two, in either order: an EM motive list and the MRC or EM volume its positions are in | a label on that volume's grid: `zyx` instance ids (uint16; uint32 above 65,535 particles), 0 background |

Which format a file is, and which of two urls is the list, is read from the headers, never from the names.

## Volumes

- **Access.** `io.open` first. A stored zip member, or a plain file on a server with Range, is read by range
  (`access: chunk`): rows `y0..y1` of one plane are one read, columns are cut in memory. A deflated member (or a
  server without Range) raises `NeedsFetch`; the snippet then stages the whole file once with `io.fetch`
  (`access: file`) and reads the same rows from the staged file. Nothing but the header is read at open, and a
  read takes no more of the file than the rows it was asked for. A deflated member cannot be read in part: the first
  open costs its stored size (573 MB and 1.15 GB for the two tomograms here), later opens come from the cache.
- **MRC.** Parsed as `mrc-http-3` parses it: `nx, ny, nz`, `mode`, `mx, my, mz`, cell, `mapc/mapr/maps`,
  `nsymbt`, `MACHST` for the byte order, the IMOD stamp. Modes 1 → int16, 2 → float32, 6 → uint16, 12 → float16;
  mode 0 → uint8 with the IMOD stamp (stored + 128 when its signed-bytes flag is set), int8 without. Data starts
  at `1024 + nsymbt`. Voxel size is cell / `m` in nm, `None` when a cell dimension is 0.
  One thing more than `mrc-http-3`: **`mapc/mapr/maps = 0 0 0` is read as the default order** (x fastest). The
  M. genitalium tomogram's header sets nothing but `nx, ny, nz` (896, 696, 250) and `mode` 2; every other byte
  of its 1024 is 0, and `mrc-http-3` would refuse it once staged. Any other order but `1 2 3` is refused.
- **EM.** A 512-byte header: byte 0 the machine (6 PC, little-endian; 0 OS-9, 3 SGI, 5 Mac, big-endian, as TOM's `tom_emread` takes
  them), byte 3
  the data type (2 int16, 4 int32, 5 float32, 9 float64), three int32 sizes `nx, ny, nz` at byte 4, then the
  values, x fastest, rows and planes in stored order. `voxel_size_nm` is always `None` (see the limits).
- Both come back as stored: plane `z`, row `y` counted from the first stored row, native byte order, no value
  changed.

## Motive lists

A motive list is an EM file with `nx = 20`, `nz = 1`, float type: `ny` particles, 20 values each. The snippet
reads columns 8, 9 and 10 (counted from 1): the particle's x, y, z in voxels of its tomogram.

- **Position → voxel.** `voxel = floor(position + 0.5) - 1` on each axis: positions count from 1 (a motive list
  is a MATLAB table), in the stored order of the volume, nothing mirrored. The shifts of columns 11-13 and
  14-16 are **not** added, and the angles (17-19) are not read.
- **Mark.** Particle `k` (its row, from 1) marks its voxel with id `k`. With `radius` r, every voxel within r
  voxels of it is marked too; a voxel in reach of several particles takes the nearest, the lower id of two
  equally near. Each voxel is decided alone, so any region reads as the same voxels of the whole array.
- **Grid.** Shape and voxel size are the volume's, from its header; no voxel of it is read. When the volume is
  a deflated member its header still needs the staged file, which is the paired raw's cache entry (0 bytes in a
  job that opened the raw; the volume's stored size in one that did not).
- `access: plane`: a plane is painted from the table in memory and costs no bytes.
- A particle outside the volume is refused at open, with the count, the first one and the list's span.

These conventions were measured on the five lists of the dataset, not assumed. The mean of the tomogram in a
box around every position ("centre minus surround": the mean within 4 voxels minus the mean at 12-16 voxels, in
standard deviations of the middle plane; particles are dark) for each way of reading the list:

| list on its tomogram | particles | as read here* | x mirrored | y mirrored | z mirrored | x ↔ y | moved 40 voxels | + shifts 11-13 |
|---|---|---|---|---|---|---|---|---|
| `empiar_10304_tomo_10_particles.em` | 913 | -0.65 | 0.00 | -0.01 | -0.10 | -0.02 | 0.00 | (all 0) |
| `motivelist_ribosomes.em` | 225 | -0.77 | -0.01 | -0.03 | -0.06 | +0.02 | +0.01 | -0.13 |
| `motivelist_nap.em` | 517 | -0.98 | 0.00 | -0.02 | -0.02 | +0.02 | +0.02 | (all 0; +14-16: -0.29) |
| `motivelist_RNAP.em` | 614 | -0.78 | -0.02 | -0.03 | -0.04 | +0.02 | -0.02 | (all 0) |
| `motvelist_GroELES.em` | 364 | -0.86 | -0.01 | +0.01 | 0.00 | -0.01 | -0.03 | (all 0) |

\* `position - 1`. Read as an index from 0 the same column is -0.63, -0.69, -0.65, -0.64, -0.71: weaker in all
five, and the darkest voxel of the mean around the RNAP, GroEL-ES and EMPIAR positions is then at offset
(-1, -1, -1). The other columns were measured with the positions from 0; a voxel does not change them.

## Params

- `radius` (optional, motive list label only): whole voxels ≥ 0, default 0. The list states a centre and an
  orientation, never a size, so the ball is the binding's choice of mark, with the reason in `reasons`.
  **How to choose it:** the particle's known radius divided by the tomogram's voxel size, both from the
  dataset's documents (here 70S ribosomes, 20-25 nm across; 8.4 Å from `empiar_10304/NOTE`, 13 Å from the demo
  script: 12 and 7 voxels). Leave it out when no size is known: the label is then one voxel per particle.
  On a volume (one url) it is refused, with what the file is.

There is no param for the format, the member or the columns: the files say them. What the errors list:

- one url that is a motive list: `… is an EM motive list of 225 particles (20 x 225 float32), a table and not an
  image: bind it as a label with two urls, this file and the MRC or EM volume its positions (columns 8-10) are
  in`;
- two urls that are not one list and one volume: what each is, e.g. `… is an EM volume, 448 x 348 x 125 (x, y,
  z) float32`;
- a list on the wrong volume: `136 of its 225 particles lie outside the 448 x 348 x 125 voxels (x, y, z) of …,
  the first particle 1 at x 210, y 353, z 130 (positions count from 1); the list's positions span x 176..590,
  y 167..495, z 75..130 … bind the volume the particles were picked in, at the same binning`;
- a file that is neither format: why it fails as MRC and as EM (mode, machine or type code and the codes read,
  sizes against the file's length) and its first 16 bytes.

A zip's members are listed with `harness list <zip url>`.

## Known limits

- **EM pixel size is not read.** The header's block of 40 user parameters has a field for an object pixel
  size, but every EM file of this dataset leaves it 0, and `motivelist_nap.em` fills the whole parameter block with
  the character `0`. A voxel size comes from the dataset's documents (8.4 Å and 13 Å here).
- **EM types 1 (byte) and 8 (complex) are refused**, as is every machine code but 0, 3, 5 and 6 (1 is VAX,
  whose floats are not IEEE). Only machine 6 with type 5 (float32) was met in real files; the other codes read
  are covered by synthetic files only.
- **MRC**: no `mode0` param (an un-stamped mode 0 file of unsigned bytes reads as int8: use `mrc-http-3`), no
  extended-header parsing, no complex modes, byte order from `MACHST` only. An all-zero `mapc/mapr/maps` is
  taken as x fastest; a file that means another order by it reads transposed.
- A read with a step on `y` fetches every row between the first and the last asked for.
- **A motive list label is a set of marks**, not a segmentation: balls of one radius, whatever the particle's
  shape and orientation. It is as complete as the picking was (see the example).
- Positions are taken as 1-based and unshifted for every list, on the evidence of this dataset's five. A list
  written with 0-based positions would sit one voxel high on each axis; one whose refined positions need the
  shifts added would be off by its shifts. Neither can be told from the file; the measurement above can.
- Columns 1-7 and 11-20 (score, tomogram number, shifts, angles, class) are not read: a list that holds
  particles of several tomograms or classes is painted whole.
- The membrane segmentation of this dataset reads as a volume but cannot be a label here: it is stored at half
  the tomogram's size on every axis with continuous values, and a reader neither resamples nor thresholds.

## Example

`examples/zenodo-7116187-artiax-demo-tomograms.yaml`: both tomograms as raw (the deflated `.mrc` member, then
the deflated `.em` member) and the two ribosome lists as labels, `radius` 7 and 12.

- `harness smoke`: ok. Raw `zyx` `[250, 696, 896]` and `[200, 1700, 1024]` float32, `access: file`; labels the
  same shapes, uint16. The two dtype warnings are the labels' (the record gives the tables' float32). Staging
  cost 572,650,361 and 1,146,962,687 bytes (1.72 GB of the 5 GB cap) on the first open; with the files in the
  cache the run fetches 0 bytes.
- `harness describe --binding`: raw middle planes span -0.0021..0.0017 and -0.0043..0.0015; the labels hold
  38-41 ids per plane (0.6-0.7 % of the plane) at z = 75 and 125 of M. genitalium and 164-205 ids (3.9-4.4 %)
  at z = 100 and 140 of EMPIAR-10304, every id but one of one component, and nothing (2 voxels at z = 180 of EMPIAR-10304) on
  the other planes measured, above and below the sample.
- `harness crop --n 4`, `verify`, `preview`: 4 crops (all of the EMPIAR tomogram, two of them placed on a
  particle), no errors from the crop; `verify`'s only finding is
  `crop.json has no licence`, because the record block of the issue carries no `license`.
- Looked at: label outlines over a 400 x 400 region of the plane with the most particles (z = 95 and z = 120,
  mean of three planes). In EMPIAR-10304 the circles enclose the dark, round ribosomes; in M. genitalium they
  lie inside the cell, on dark granules of the cytoplasm. The raw is 0.99 and 0.61 standard deviations darker
  inside the label than outside. In the EMPIAR region there are more dark particles than marked ones: the list
  is a selection (913 picks), so background means "not picked".

Not bound, with the reasons in the binding: the half-size membrane segmentation, and the NAP, RNAP and GroEL-ES
lists (they open on the tomogram and lie on density, but nothing gives a size for their mark, and the RNAP and
GroEL-ES lists look made for the rendering demo: orientation angles of up to 35,000 degrees, a mean density
spot of about 2 voxels radius).

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
