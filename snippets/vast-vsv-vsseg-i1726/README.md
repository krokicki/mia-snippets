# vast-vsv-vsseg-i1726

Reads one VAST volume file at a plain HTTP(S) URL by range, and presents it `zyx` at full resolution:

- a `.vsv` image volume (magic `VSV2`): 8-bit grey, `uint8`;
- a `.vsseg` segmentation layer (magic `VSS1`): 16-bit segment ids, `uint16`, 0 = Background.

Which of the two a file is comes from its first four bytes, never from its name. A `.vsseg` painted on a `.vsv`
has the same size in its header, so a label array pairs with its raw voxel for voxel. `access` is `chunk`: a
read fetches the tables and the 16 x 16 x 16 blocks under its box and decodes only the planes it is asked for.
Nothing is staged whole (the image of S-BIAD3895 is 12.9 GB).

It supersedes `vast-vsv-vsseg-i1221`, with the same params and the same arrays. That reader decoded `.vsv`
blocks that start with `02` and a unit size of up to 2**8 voxels, and refused the rest; the image of S-BIAD3895
holds two more kinds at full resolution (below), so a crop that met one failed. Where the older reader reads,
this one returns the same voxels.

## Where the format comes from

VAST (Volume Annotation and Segmentation Tool, Lichtman lab) publishes no description of these files, and the
deposit calls them "arivis Vision4D"; the magics say otherwise. The layout below was worked out from the bytes
of the seven files of S-BIAD3895 and checked on them (see "How it was checked"). Everything is little-endian.

**Header.** `.vsv`: number of mip levels (u32 at 0x38), offset of the level table (u64 at 0x48), size x, y, z
(3 u32 at 0x68), six edges that are all 16 (0x74), voxel size x, y, z (3 float32 at 0x98). `.vsseg`: bytes per
voxel = 2 (u32 at 0x08), mip levels (0x0C), voxel size (3 float32 at 0x10), size x, y, z (0x38), six edges of
16 (0x44), the last segment id (u64 at 0x64), offset of the segment table (u64 at 0x6C), level table at 0x74.

**Tree.** The level table holds one u64 offset per mip level, to that level's top node. A node has
16 x 16 x 16 entries, entry `x + 16 y + 256 z`; an entry is the offset of the next node down or, at the last
step, of a leaf table, and 0 where nothing is stored. A leaf table covers 256 voxels along each axis as
16 x 16 x 16 blocks of 16 x 16 x 16 voxels. A level has one step of nodes when it needs at most 16 leaf tables
along every axis, else two (8424 x 8232 x 250 needs 33 x 33 x 1, so two), and so on. A `.vsv` node is 4096 u64
and its leaf table 4096 u16 block sizes followed by 4096 u64 block offsets. A `.vsseg` node and leaf table are
4096 u8 flags (1 on a leaf entry = a block of one id) followed by 4096 u64 offsets.

**A `.vsv` block** is one of two kinds, named by its first byte:

- `01 v`, two bytes: every voxel of the block is `v`. The only one in this file is `01 ff`, 255: the white
  surround of the sections.
- `02 k`, bit-packed. The block's 4096 voxels are taken plane after plane, z ascending, and each plane along
  a Z-order curve (bit 0 of the position is bit 0 of x, bit 1 is bit 0 of y, and so on). That sequence is cut
  into `4096 >> k` units of `2**k` voxels. A unit is two bytes, its bit depth `n` (0 to 8) and its lowest
  value, then `2**k` offsets from that value of `n` bits each, packed from the low bit of each byte (no
  payload when `n` is 0: a constant unit). Up to `k` = 8 a unit lies inside one plane (`k` = 8 is a plane);
  `k` = 9, 10, 11 and 12 are units of 2, 4, 8 and all 16 planes. `k` runs from 4 to 12 in this file; the
  reader takes 0 to 12.

Any other first bytes raise an error that names them.

**A `.vsseg` block** is 12 bytes (`02`, then 1 where the block is one id, a u32 counter of edits) followed by
one u16 id or by 4096 u16 ids, x fastest, then y, then z. An entry with no block reads 0.

**The segment table** of a `.vsseg` has 256 rows of capacity, column after column: 8 bytes, colours (8 bytes a
row), anchor point x, y, z (3 i32; -1 for a segment that was never painted), bounding box (6 i32), hierarchy
(4 i32: parent, first child, previous, next), a u32, and the name (512 bytes, UTF-16).

## Params

- `segments` (optional, `.vsseg` only): a list of ids (integers) and/or names (strings, exactly as the table
  gives them). Those ids are kept and every other voxel reads 0. Left out, a voxel reads the id the file
  stores. Set a reason in the binding.

- `collapse` (optional, `.vsseg` only, default false): true makes a voxel read the id of its segment's
  top-level parent in the file's segment hierarchy. VAST lets a segment be the child of another, and a nucleus
  painted as a child of its cell has its own id inside the cell; collapsed, it reads as the cell, so a cell
  label has no nucleus-shaped hole. `segments` then chooses among the ids that remain. Set a reason in the
  binding.

**How it is chosen.** The file says what it offers: bind `segments: ['?']` (any value that names no segment)
and `harness smoke` fails with an error that lists every segment of that file: id, name, its parent where it
has one, and whether and where (bounding box) it was painted. Whether a layer's ids are objects or classes is
read from those names (`Actin 1`, `Actin 2`, ... are objects; `acinar-cell`, `tuft-nucleus` are classes), and
measured with `harness describe --binding`. Use `segments` to cut a layer that mixes classes into one label per
class, or to leave out segments that are not annotation (unnamed `Segment N` scribbles). Set `collapse`
where the listing shows children (`child of 8 'tuft-cell'`) and the label wanted is the parent, whole. A
`.vsv` takes no param; giving it one is an error.

## What S-BIAD3895 holds

All seven files are 8424 x 8232 x 250 (x, y, z) with voxel size (8, 8, 70) in the header. Segments that were
painted, by file (suffix after `A7827_bigsquarecropjpeg_SWIFTaligned`):

| file | painted segments (id name) |
| --- | --- |
| `.vsseg` ("Full segmentation") | 1 delta-nucleus (child of 15), 3 acinar-nucleus (child of 4), 4 acinar-cell, 5 Segment 5, 6 mucinous 1-nucleus (child of 11), 7 mucinous 2-nucleus (child of 10), 8 tuft-cell, 9 tuft-nucleus (child of 8), 10 mucin2-cell, 11 mucin1-cell, 12 Basement Membrane, 14 Segment 14, 15 delta-cell, 16 Segment 16 |
| `_ADM_nuclei.vsseg` | 1 Progenitor Nucleus 1, 2 Nucleus 5, 3 Tuft Nucleus 6, 4 Next nucleus 1, 5 Next nucleus 2, 6 Next nucleus 3, 7 Nucleus 4, 8 Next Nucleus 4 (EEC?), 9 Next Nucleus 5, 10 Nucleus 3, 11 Next Nucleus 6, 12 Next Nucleus 7, 13 nucleus 9, 14 Nucleus 14, 15 Nucleus 2, 16 is this nucleus?, 17 Segment 17 |
| `_ADM_second_tuft_nuclei.vsseg` | 14 Nucleus |
| `_second_tuft_cell.vsseg` | 1 to 58: Actin 1 ... Actin 58 |
| `_tuft_actin_rootlets.vsseg` | 11 Tuft Actin Rootlets |
| `_tuft_actin_rootlets_indiv.vsseg` | 1 to 66: Actin 1 ... Actin 66 |

The names are the files' own, typos and prefixes included (` Actin 22`, `*Actin 25`): the error lists them
exactly. Two things there are not what the deposit's file list says: the file named `_second_tuft_cell` holds
58 segments called `Actin N`, not a cell, and `_ADM_second_tuft_nuclei` holds one painted segment, `Nucleus`.

## Every block of the seven files

Counted on whole copies of the files, by walking every leaf table of the full-resolution level and taking the
first bytes of every block it points to.

The `.vsv` has 1,089 leaf tables (33 x 33 x 1) with 4,460,544 entries. 118,064 have no block, and they are
exactly the entries outside the volume (block columns past x = 8424, block rows past y = 8232). The other
4,342,480 are:

| block starts | blocks | what it is |
| --- | ---: | --- |
| `01 ff` | 315,756 | one value, 255 (2 bytes) |
| `02 04` | 682,082 | units of 16 voxels |
| `02 05` | 1,993,938 | units of 32 voxels |
| `02 06` | 424,709 | units of 64 voxels |
| `02 07` | 211,843 | units of 128 voxels |
| `02 08` | 704,098 | units of 256 voxels, a plane |
| `02 09` | 9,571 | units of 512 voxels, 2 planes |
| `02 0a` | 250 | units of 1024 voxels, 4 planes |
| `02 0b` | 92 | units of 2048 voxels, 8 planes |
| `02 0c` | 141 | one unit of 4096 voxels, the block |

No other kind is there. Every `02 k` block, walked unit by unit, ends exactly at the size its leaf table
gives, and no unit is deeper than 8 bits. `02 09` gathers in the last layer of blocks (z 240 to 249: 8,140
of the 9,571), whose blocks reach past the last plane of the volume.

The six `.vsseg` (suffix after `A7827_bigsquarecropjpeg_SWIFTaligned`), full-resolution level:

| file | leaf tables | blocks | `02 00` plain | `02 01` one id |
| --- | ---: | ---: | ---: | ---: |
| `.vsseg` | 806 | 121,347 | 112,255 | 9,092 |
| `_ADM_nuclei.vsseg` | 403 | 141,681 | 98,986 | 42,695 |
| `_ADM_second_tuft_nuclei.vsseg` | 26 | 11,432 | 7,108 | 4,324 |
| `_second_tuft_cell.vsseg` | 709 | 5,577 | 5,409 | 168 |
| `_tuft_actin_rootlets.vsseg` | 575 | 8,064 | 7,511 | 553 |
| `_tuft_actin_rootlets_indiv.vsseg` | 692 | 8,155 | 7,887 | 268 |

No other kind is there either: every block starts `02 00 00 00` or `02 01 00 00`, the flag of its leaf entry
is 1 exactly where the block is one id, no entry without a block carries a flag, and no node entry does.

## Known limits

- **Full resolution only.** The files store five coarser mip levels behind the same level table. They are
  not offered as `scales`: which voxels a coarse voxel covers was not established, and their blocks were not
  tallied.
- **The voxel size has no unit in the file.** The header holds the three numbers 8, 8, 70; the reader reports
  them as nanometres, x, y, z, which is what VAST's own dialogs ask for and what serial-section EM gives, but
  no document of the deposit states it. A binding should say so.
- **Up to 256 segments.** The segment table of every file here has 256 rows of capacity; a file whose header
  names more segments, or whose rows carry no name, raises an error instead of guessing where the columns are.
  Reading voxels without `segments` does not need the table.
- **Only what these files use.** A `.vsv` block that starts with neither `01` nor `02`, a unit size above
  2**12 or a unit deeper than 8 bits, a `.vsseg` of other than 2 bytes a voxel, or edges other than 16 raise
  an error that says what was found. RGB or 16-bit `.vsv` volumes, if VAST writes them, are not read.
- **`01 v` was seen with one value.** 255 is what the blocks beside a `01 ff` block hold along the shared
  border (below); a `01` block with another second byte reads as that byte, which no file here tests.
- A `.vsseg` is edited in place by VAST and keeps blocks no table points to; the reader follows the tables only.
- `collapse` goes to the top of the hierarchy in one step; it cannot stop at a level between.
- **A read costs more bytes than its blocks**, and a block holds 16 planes. `io` fetches whole 1 MiB pieces
  and the blocks under a small box lie spread over several of them. One whole plane of the image fetches its
  layer of blocks, about 600 MB; the 15 planes that share the layer then cost nothing more (the 32 planes
  of the stage's read below lie in three layers: 1.8 GB).
- **Blocks are asked for in runs.** Blocks that lie within 64 KiB of each other in the file are read as one
  run of bytes (8 MiB at most), up to 32 MiB of blocks a call to `io.read_many`. Asked for one by one, a whole
  plane is 271,000 reads and took the harness about 110 s from its own cache; in runs, a plane and the read
  of the copy it was compared with took 10 s together.
- **The host once changed bytes in transit.** While the whole image was copied for the tally, one answer of
  `ftp.ebi.ac.uk` to a range request (status 206, the right length) held 202 bytes of an error document
  (`<Error><Code>ConnectionClosedException</Code>...`) in place of the file's bytes at offset 113,198,857. Two
  later requests for the same range gave the file's bytes, alike. A block that such an answer falls into does
  not parse, and the reader's error then shows its first bytes and says so; the bytes are in the job's cache,
  so the read is to be made again in a new job. The reader cannot tell a changed byte inside a block that
  still parses.

## How it was checked

On the real files. The tally and the whole-volume decode ran on copies of the seven files, through the reader
with an `io` that answers `read_many` from the copy; everything else ran through the harness `io` against
`ftp.ebi.ac.uk`.

- **Every voxel of the image decodes**: all 250 planes, 17,336,592,000 voxels, read through the reader 16
  planes at a time with no error (10.2 GB of tables and blocks read), and every voxel of a `01 ff` block
  reads 255.
- **`01 ff` is 255.** On plane 100, 26,534 blocks are `01 ff`; they have 2,020 borders with a packed block,
  and all 32,320 voxels of the packed blocks along those borders are 255. The plane shows the sections with a
  white band above and below (the `01 ff` blocks) inside the grey fill of the alignment.
- **`02 09` to `02 0c` are continuous with their neighbours.** For blocks of each kind (150 of `02 09` and
  `02 0a`, all 76 and 132 inner blocks of `02 0b` and `02 0c`), the mean absolute difference between a voxel
  on the block's border and the voxel beside it in the neighbouring block, plane for plane, against the same
  between neighbouring rows and columns inside the block: 3.6 against 3.2 (k = 9), 6.1 against 5.6 (10), 10.2
  against 9.5 (11), 10.4 against 9.9 (12). 73 to 99 % of those neighbours are blocks of another kind. The
  difference between one plane and the next is 26 in the blocks of k = 11 and 12, so a block whose planes
  were in another order would not meet its neighbours plane for plane.
- **Where `vast-vsv-vsseg-i1221` reads, the voxels are the same**: 27 of 40 random boxes of the image (it
  fails on the other 13), and 30 boxes of five label bindings with and without `segments` and `collapse`.
- **The stage's read**: planes z 215 to 246 of the image, each whole (8232 x 8424), a plane at a time through
  the harness `io` against the host: 32 planes, each equal to the same plane of the copy. Those planes lie
  in three layers of blocks that hold every kind of the table above.
- **The probe of the issue**: a binding of the image and `_ADM_nuclei.vsseg` with no params passes
  `harness smoke` at `--size 512` (8 MB fetched) and at `--size 2048` (124 MB), the two the older reader
  failed.
- labels laid over the image outline the structures they are named for, a read with steps and with integer
  indices equals the same voxels cut from a plain box, and `collapse` and `segments` change ids as the table
  says: these were checked for the older reader and hold by the equality above.

`examples/s-biad3895-pancreas-tuft-cell-3dem.yaml` is the binding that was tested: `harness smoke` passes on
it at the default size (17 MB fetched), at 512 (19 MB) and at 2048 (145 MB). `harness crop --n 4` on it writes
four crops of the image and its eight labels (247 MB fetched; 41 draws rejected, 40 of them for holding no
label), and the overlay of a crop shows a label outline on the structure it names. `harness verify` on those
crops reports one thing, `crop.json has no licence`: the Record block of the issue, which the test used as the
record, has no licence field.
