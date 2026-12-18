# kernet-network-csv-rar5-tiff-grid-i851

A label only. It draws the filament network that [KerNet](https://kernet.rwth-aachen.de) traced in one cell as a
`zyx` instance label on the grid of the cell's TIFF z-stack. The cell's files are members of one RAR 5 archive
(compressed or stored), read by range requests; the snippet carries the RAR 5 decoder of
`tiff-stack-rar5-member-i707`, which reads the raw stacks of the same archives.

## What it reads

`urls` is one url, the archive's plain url (never `<url>::<member>`, which is a zip member's address). `nodes`
names the cell's node table, and the cell's other files are taken beside it by KerNet's names:

| member | read for |
|---|---|
| `<cell>_raw.tif` | the grid (pages, rows, columns) and the voxel size. Only the first page's tags are unpacked, no pixel |
| `<cell>_new_NODES_XYZ.csv` | `node_id,x,y,z,brightness`: the nodes, where filaments meet or end |
| `<cell>_new_segments_list.csv` | `segment,start_node,end_node`: a segment is the filament between two nodes |
| `<cell>_new_all_segments_nodes.csv` | `segment,vertex,segment_id,vertex_id,x,y,z,brightness`: the vertices of each segment between its two nodes, `vertex` counting from the start node |
| `<cell>_new_ADJL_Nodes.csv` | a node id and its neighbours per line, padded with 0: every edge of the graph |

Columns are found by their names in the first line. The four tables are unpacked whole and checked against the
CRC-32 the archive keeps of them (0.6 to 3.3 MB a cell, a few seconds).

## The frame of x, y, z

The files and the archive's `data file documentation.pdf` name the columns and no unit. They are micrometres in
the frame of the tracer (TSOAX), and the snippet places them with the voxel size `(sx, sy, sz)` that the stack
states (ImageJ `unit`, `XResolution`, `YResolution`, `spacing`):

    column = round(x / sx)      row = round(rows - 1 - y / sy)      page = round(z / sz)

so x runs along the columns, y along the rows **from the last row up**, z along the pages, and 0 is the centre of
a voxel. This was settled from the files of Zenodo 5807876:

- `ex_001_snakes.txt`, the tracer's output in voxels, times the stack's voxel size gives the tables' x, y, z
  (the `vertex_id` of a vertex is the place of its point in that file, its `brightness` that point's intensity).
- The intensity the tracer wrote beside each point is the stack interpolated at column x, row `rows - 1 - y`,
  page z: over 99.9% of the 20087 points of MDCK/ex_001 agree within 1% (median difference 0.03 grey values).
  Without the flip of the rows the correlation is -0.12, and half a voxel of shift on any axis raises the median
  difference above 40.
- In MDCK/ex_001, HACAT/ex_032 and RPE/ex_047 the mean of the raw under the label is 4.5 to 13 times the mean of
  the stack, higher than under the label shifted by one or two voxels along any axis, and more than twice what a
  label flipped along y, x or z covers.
- The voxel size differs between stacks (44 to 66 nm in x and y, 182 to 204 nm in z) and with each stack's own
  size every node and vertex of all 30 cells lies inside its grid.

A stack that states no voxel size for x, y and z is refused with what it does state; the snippet takes a voxel
size from nowhere else.

## The label

- A **segment** is drawn from its start node through its vertices, in the order of `vertex`, to its end node:
  every voxel the straight line between two points in a row passes through, so a line is connected face to
  face. Its voxels hold the segment's number of `segments_list.csv` (from 1). A segment is the unit KerNet
  measures (`class_segment_properties.dat` has one row per segment), so the label is an instance label of
  filament segments, one voxel wide.
- An **edge without a segment**: `ADJL_Nodes.csv` (and `graph.gml`, which holds the same edges) joins pairs of
  nodes that `segments_list.csv` does not, 128 of 1846 edges in MDCK/ex_001. They are nodes a few voxels apart
  (median 3.7) with the filament running on between them. Each is drawn as the straight line between its two
  nodes and holds a number behind the last segment's, in the order of (lower node id, higher node id), so the
  network has no gap at its junctions.
- Where lines meet, at a node, the lowest id keeps the voxel. 0 is background.
- `dtype` is uint16, uint32 for a cell with more than 65535 ids. `voxel_size_nm` is the stack's.
- A node or vertex outside the grid is refused, never clipped onto it; the error names the first one, the range
  the grid holds and the range the table spans.

In `ADJL_Nodes.csv` 0 pads a line and is also the id of a node. A 0 is therefore never read as a neighbour: the
edges of node 0 are taken from its own line, where its neighbours stand.

## Choosing `nodes`

`nodes` is the full member name of a cell's `<cell>_new_NODES_XYZ.csv`, e.g.
`MDCK/ex_001/ex_001_new_NODES_XYZ.csv`: the record's label path. An exact name is taken first; a value with
`*`, `?` or `[` that is no member's name is a glob which one member must match. Left out, or matching nothing or
several members, the error lists the archive's node tables, one per cell, so the choice is read from
`harness smoke`'s error and needs no other tool. It is declared `required: false` only so that a binding without
it reaches that error. The label pairs with the raw whose `member` is the same cell's `<cell>_raw.tif`
(`tiff-stack-rar5-member-i707`).

## Limits

- One cell per array, files named as KerNet names them, all in one archive. A cell that lacks one of the five
  files is refused with the names its folder holds.
- RAR 5 only, not solid, encrypted or multi-volume (the decoder's limits, as in `tiff-stack-rar5-member-i707`).
- The stack is a grey z-stack, one page per plane, that states its voxel size; no hyperstack.
- The tables give two decimals of a micrometre, 0.15 voxel in x and y at 66 nm, so a point can fall in the
  voxel next to the one its full-precision position names.
- The line is the filament's centre line, one voxel wide: the tables hold no filament width.
- The whole network is read when the array is opened (`access` is `plane`: a read costs no bytes).

## Tested on

`zenodo-5807876-kernet-keratin-networks-3d`: all 30 cells of MDCK.rar, HACAT.rar and RPE.rar, each paired with
its raw stack; `harness smoke` passes with 30 raw and 30 label arrays of equal shapes.
