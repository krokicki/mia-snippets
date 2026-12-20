# stl-structure-meshes-tiff-targz-grid-i1291

A label only. Fills the **closed triangle surfaces of one scan's structures**, kept as **one STL file per
structure**, as one `zyx` **semantic** label on the grid of the scan's **TIFF slices, which are members of one
tar.gz**. Written for the Xenopus laevis micro-CT deposit (Zenodo 10951411), where a scan is

```
NF54_native.tar.gz            NF54_native/NF54_native000.tif ... 335.tif   one uint8 PackBits page per z slice
NF54_stained.tar.gz           NF54_stained/NF54_stained000.tif ... 590.tif the same animal, stained and scanned again
NF54_bones.stl, NF54_body.stl, NF54_guts.stl, (NF59 on: _skull, _brain)    <scan>_<structure>.stl
```

and every file is a download link that goes on behind its name: `.../files/NF54_bones.stl/content`.

`stl-structure-meshes-tiff-slices-i940` fills STL surfaces the same way, for another deposit: it tells urls
apart by a name that ends in `.stl` or `.tif`, takes its grid from loose TIFFs or zip members, and knows that
deposit's 24 structures. This one reads links that end in `/content`, a tar.gz as the grid, and the five
structures named here.

## Urls

Told apart by their names, in any order; a url named twice counts once. A name is the **last part of the url's
path that ends in `.stl`, `.tar.gz` or `.tgz`**, so `https://zenodo.org/api/records/10951411/files/NF54_bones.stl/content`
is `NF54_bones.stl`. No globs: a tar.gz has no index and the deposit has no listing.

- **the `.stl` files of one scan**, one or more, named `<scan>_<structure>.stl`. The word behind the last `_`
  is the structure; what is before it (`NF54`, `NF44-45`, `NF62_2`, `Male`) must be the same for all of them. A
  label holds each structure once. Only meshes that share one frame belong in one label (below).
- **one `.tar.gz` / `.tgz`**, the slices the label pairs with: bind the raw's own url, and the raw's own
  `members`.

## The array

- **Axes** `zyx`, shape (number of slices, rows, columns), `uint8`, access `plane`.
- **Values**: 0 background, otherwise the id of the structure, from the file name, the same in every scan:
  **1 body, 2 bones, 3 skull, 4 brain, 5 guts**. The name is read without case; one outside the table is refused
  with the table. `array.structures` lists the ids a label holds.
- **Several structures at one voxel**: the one that **encloses the least volume** keeps it, so the skull is
  not hidden by the skeleton it is part of, nor anything by the body.
- **Fill**: exact for voxel centres. Page `k` cuts every triangle at `z = k + 0.5` into a segment, a structure's
  segments close into outlines, and a pixel centre is inside when an odd number of outline crossings lie to its
  left on its row. A surface with an edge that an odd number of its triangles use is not closed and is refused.
- **STL**: a file is binary whenever its size is 84 + 50 x the count at byte 80, whatever its header starts with
  (`[Unit:Millimeter] (Written by VGL 4.2.0`), and ASCII (`solid ...`, `vertex x y z`) only otherwise. Both
  occur: `NF54_bones.stl` and `NF54_body.stl` are binary, `NF54_guts.stl` is ASCII (326 MB, 1,644,252 triangles,
  parsed in 5 s). All three are closed.
- **Cost**: `open_array` inflates the archive once, as a stream through `io.open`, to count the slices; the
  blocks are the ones the raw's reader caches, so they are fetched once a job. The first slice is opened for its
  rows, columns and resolution tags, and no pixel is decoded. An STL has no index, so the first `read` fetches
  the label's meshes whole (5 MB for NF54's bones, 173 MB for its body, up to 1.8 GB for NF57's body) and holds
  their triangles; after that a plane costs no bytes and `read` fills only the planes and the window asked for.
  With `mesh_axes` or `mesh_origin` missing, the meshes are fetched at the open, to say where they lie.
- **Voxel size**: `voxel_size_nm`, else the first slice's `XResolution` / `YResolution` with a `ResolutionUnit`
  of inch or centimetre, z being the mean of y and x where those agree to 0.1%. These slices carry the scan's
  voxel size as pixels per inch: 13814381/8192 per inch, 15,062.33 nm, in NF54_native; 15,067.10 (y) and
  15,068.05 (x) nm in NF54_stained. `NF54_info.txt` says `0.0150` mm, which is that number rounded: filled at
  15,000 nm the bones overlap the image less than at the tag's size (below), so no `voxel_size_nm` is bound.

## The mapping, and its two params

Mesh coordinates are **millimetres** in a frame that nothing states, and the deposit has more than one:

```
mesh_axes   = [for z, for y, for x]   the mesh coordinate along the grid's pages, rows, columns; - before one
                                      that runs against it
mesh_origin = [z, y, x]               where on the grid, in voxels, the mesh frame's point 0, 0, 0 lies
page, row, column (continuous) = mesh_origin +/- mesh coordinate of that axis in mm x 1e6 / voxel size in nm
voxel (page k, row j, column i) = id of the structure enclosing (i + 0.5, j + 0.5, k + 0.5), else 0
```

Each animal was scanned twice, native and stained, and the two scans are different grids (NF54: 336 x 514 x
1091 and 591 x 882 x 1853). **Which scan a mesh was drawn on is not stated either.** So a label is bound per
scan, with the meshes drawn on it, and both params are **measured against the image**.

**How they are chosen**, without `harness describe`:

1. Bind the urls with `members` and no other param. The error gives each surface's extent in mm on each mesh
   axis, and the grid's size in mm and its centre in voxels. A mesh longer than a grid axis cannot lie along
   it: NF54's body spans 27.2 mm on mesh x and the native grid is 16.4 mm long, so the body is not the native
   scan's.
2. Bind `mesh_axes` alone. The error gives the range of `mesh_origin` for which the meshes lie wholly on the
   grid, and what the first slice's resolution tags say. A mesh whose extent straddles 0 on every axis was
   written about its volume's centre (the files VGL wrote: the candidate is the grid's centre, [slices / 2,
   rows / 2, columns / 2]); one with only positive coordinates from a corner. Both are candidates, not facts.
3. Measure: fill the label on some twenty slices spread through z and compare it with the image at or above a
   grey threshold (Dice; the surface is an isosurface, so the threshold with the highest Dice is its level).
   The frame with the highest Dice is bound, when moving it by half a voxel on any axis lowers the score and
   the other directions score far below it.

A `mesh_origin` that leaves less than half of the meshes on the grid on some axis is refused at the first read;
one that is off by a voxel cannot be told from the files and is not caught.

**What was measured** for NF54 (Dice of the filled label against the image at the threshold, on the slices
named; "next" is the best other direction):

| label | grid z, y, x | voxel nm | mesh_axes | mesh_origin | threshold | Dice | half a voxel off | next |
|---|---|---|---|---|---|---|---|---|
| NF54_bones on NF54_native | 336 x 514 x 1091 | 15,062.33 | z, y, x | 168, 257, 545.5 | 17 | 0.930 | 0.912 to 0.922 | 0.63 (z, -y, x) |
| NF54_body on NF54_stained (not in the example) | 591 x 882 x 1853 | 15,067.58 | z, y, x | 295.5, 441, 926.5 | 32 | 0.898 | 0.884 to 0.890 | 0.35 (-z, y, x) |

- Bones: 29 slices, every 8th from 70. A first search with the triangles' centres against the image, over all
  48 orders and directions (16 fit the grid), put the frame at [z, y, x] near the centre; the 7 other
  directions of that order were then filled, each at its best place on a grid of 5 to 12 voxel steps, and reach
  0.01 to 0.63 (on 12 slices, threshold 19, at 15,000 nm, where the bound frame has 0.89). The animal is nearly
  mirror symmetric across y, which is why the mirrored y comes second.
- Bones, voxel size: at the centre, 14,900 nm gives 0.856, 15,000 (info.txt) 0.908, 15,030 0.924, 15,062.33
  (the TIFF's tags) 0.930, 15,100 0.924, 15,200 0.870. The mesh was written at the tags' size.
- Body: 20 slices, every 25th from 60; the 7 other directions were filled at the centre only. A voxel off on
  an axis gives 0.861 to 0.876. The binding with both scans passes smoke and `harness crop` (300 MB fetched).
  It is left out of the example: the surface holds closed specks far from the animal (one voxel on page 45, a
  few on page 21, of pages 21 to 498), which are filled as the file has them, and the crops of that run were
  drawn on pages 45 and 518, where the label is one voxel or nothing. The animal fills up to 9% of a page
  (page 295).
- Seen by eye as well: the harness's overlay of a bones crop follows the bright bone, and the body's outline
  lies on the edges of the tissue on slice 235 of the stained scan.
- **NF54_guts is not established** and not bound. It is ASCII STL from another tool (its first line names
  `.../stained/pre_meta 1_guts.stl`), with positive coordinates only (x 13.77..20.31, y 4.63..8.37, z 2.04..5.96
  mm), so not in the frame of the VGL files. At [z, y, x] from the corner [0, 0, 0] of the stained grid 61% of
  its voxels lie inside the body's surface, and its outline is seen tens of voxels off the gut's coils. It
  needs its own measurement, and soft tissue against soft tissue is not a threshold.
- The other scans were not opened. `<scan>_info.txt` gives 5 um (NF44-45, NF52, NF53), 15 or 15.06 um (NF54 to
  NF66) and 40 um (Male, Female), rounded; the slices' tags are what the meshes were written with here.

## Limits

- One scan per label, and one frame per label: meshes written by different tools, or drawn on the other scan
  of the animal, are other labels. The structure table is this deposit's five names.
- The frame is two params measured per scan; nothing in an STL or in these TIFFs lets the snippet find it.
- A structure's outline that folds over itself is filled by the even-odd rule, as any parity fill does.
- The grid's size is the first slice's rows and columns and the number of members `members` matches; a slice
  of another size among them is the raw reader's finding, not this one's.
- Memory: a mesh's triangles are held as float32, 36 bytes each, and as much again while they are placed. The
  deposit's largest surface (NF57_body.stl, 1.8 GB, 36 million triangles) was not tried.
