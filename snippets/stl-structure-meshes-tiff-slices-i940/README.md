# stl-structure-meshes-tiff-slices-i940

A label only. Fills the **closed triangle surfaces of one specimen's anatomical structures**, kept as **one STL
file per structure**, as one `zyx` **semantic** label on the grid of the specimen's **TIFF slices**. Written for the
paradise fish micro-CT atlas (BioStudies S-BIAD4318), where a specimen is

```
Paradise-fish_TIFF/PF_1_11WPF/TIFF/PF1_11WPF_0000.tif ... _0281.tif    one uint8 slice per file (loose, or
Paradise-fish_TIFF/PF_3_16WPF/PF_3_16WPF.zip                           the same files as members of one zip)
Paradise-fish_STL/PF1-STL/PF_1_11WPF-1-brain.stl                       <specimen>-<number>-<structure>.stl:
Paradise-fish_STL/PF1-STL/PF_1_11WPF-5-muscles.stl                     6 per juvenile, 22 per adult
```

and a mesh is binary STL of 0.2 to 290 MB (4,000 to 5.8 million triangles). Its 80-byte header starts with text
(`COLOR=\x7f\x7f\x7f MATERIAL=...`, `Q:/2304 Paradise fish/fish 01_rec/STL/creva.stl (183696 triangles, ...`,
`[Unit:Millimeter]...`), so a file is taken for binary whenever its size is 84 + 50 x the count at byte 80, and
for ASCII STL (`solid ...`, `vertex x y z`) only otherwise. Every one of the deposit's 156 surfaces is closed
(no edge used an odd number of times); one that is not is refused, since it encloses nothing to fill.

## Urls

Told apart by their names, in any order. **Globs are taken** (`<folder>/::*.stl`, `<zip>::<glob>`; expanded with
`io.expand`), and a file named twice counts once.

- **the `.stl` files of one specimen**, one or more. A label holds each structure once and files of one
  `<specimen>` prefix. The prefix is not compared with the TIFF's name: the deposit's folder `PF10-STL` holds
  files named `PF_8_FEMALE3-*`, beside the TIFF folder `PF_10_FEMALE3`.
- **the `.tif` slices of the grid**: one page per file, the files counted being z, or one multi-page stack. Only
  the first file (natural order of the names) is opened, for its row and column counts and its resolution tags;
  no pixel is read and the other slices are not opened. Bind the raw's own urls.

## The array

- **Axes** `zyx`, shape (number of slices, rows, columns), `uint8`, access `plane`.
- **Values**: 0 background, otherwise the id of the structure, from the file name, the same in every specimen:

  | id | structure | id | structure | id | structure | id | structure |
  |---|---|---|---|---|---|---|---|
  | 1 | brain-stem | 7 | eye-layer-sclera | 13 | muscles | 19 | swimming-bladder |
  | 2 | bulbus | 8 | heart | 14 | olfactory-bulb | 20 | telencephalon |
  | 3 | cerebellum | 9 | hypophysis | 15 | optic-nerve | 21 | testis |
  | 4 | diencephalon | 10 | intestines | 16 | sinus-venosus | 22 | optic-tectum |
  | 5 | eye-layer-choridea | 11 | lens | 17 | spinal-cord | 23 | eggs |
  | 6 | eye-layer-retina | 12 | liver | 18 | stomach | 24 | brain |

  1 to 22 are the numbers the adults' files carry; their number 21 is `21a-testis` in males and `21b-eggs` in
  females, so the eggs are 23. The juveniles' six files are numbered otherwise (`1-brain`, `2-intestines`,
  `3-liver`, `4-heart`, `5-muscles`, `6-stomach`) and get the ids of their names: 24, 10, 12, 8, 13, 18; the whole
  brain (24) is outlined only there, the adults have its parts. The name is read without case, `_` as `-`
  (`14-olfactory_bulb` in PF9-STL), `hypohysis` (PF5-STL) as hypophysis and `mucles` (PF4-STL) as muscles;
  `choridea` is the deposit's spelling throughout and is kept. A name outside the table is refused with the table.
  `array.structures` lists the ids a label holds.
- **Several structures at one voxel**: the one that **encloses the least volume** keeps it, so a part is never
  hidden by what surrounds it. Measured on 12 slices per specimen, structures share few voxels, at borders: 0.3%
  of the labelled pixels in PF_1 (intestines/muscles), in PF_5 0.5% (muscles/swimming bladder 9,536 of 3.1
  million; brain stem/diencephalon 1,731), in PF_8 0.6%. The eye's layers are shells that share only border
  pixels, and the lens shares none with them.
- **Fill**: exact for voxel centres. Page `k` cuts every triangle at `z = k + 0.5` into a segment, a structure's
  segments close into outlines, and a pixel centre is inside when an odd number of outline crossings lie to its
  left on its row.
- **Cost**: an STL has no index, so the first `read` fetches all the specimen's meshes whole (96 to 395 MB a
  specimen, 2.55 GB for the ten) and holds their triangles; after that a plane costs no bytes and `read` fills only
  the planes and the window asked for. `open_array` reads the listing and one TIFF header.
- **Voxel size**: `voxel_size_nm`, else the first TIFF's `XResolution`/`YResolution` in its ImageJ `unit` or TIFF
  `ResolutionUnit`, with z as x and y where no ImageJ `spacing` is given and those two are equal. The deposit's
  tags give 10 um (PF_1 to PF_3, unit `inch`: 2539.9958 pixels per inch), 16 um (PF_4), 19 um (PF_5, 6, 7, 9, 10)
  and 25 um (PF_8, unit `mm`, 40 pixels per mm; the record's notes expected 19). The outlines of the seven
  specimens measured below lie on the image's edges at these sizes.

## The mapping, and its two params

Mesh coordinates are **millimetres** (PF9-STL's headers say `[Unit:Millimeter]`; the others say nothing) in the
frame of the scan the structures were drawn in. The deposited slices are a crop of that scan, turned or mirrored,
and neither is stated anywhere. So both are params, both required, and both are **measured against the image**:

```
mesh_axes   = [for z, for y, for x]   the mesh coordinate along the grid's pages, rows, columns; - before one
                                      that runs against it
mesh_origin = [z, y, x]               where on the grid, in voxels, the mesh frame's point 0, 0, 0 lies
page, row, column (continuous) = mesh_origin +/- mesh coordinate of that axis in mm x 1e6 / voxel size in nm
voxel (page k, row j, column i) = id of the structure enclosing (i + 0.5, j + 0.5, k + 0.5), else 0
```

**How they are chosen**, without `harness describe`:

1. Bind the urls with no params. The error gives the meshes' extent in mm on each mesh axis and the grid's in mm.
   A mesh extent longer than a grid axis cannot lie along it, which leaves one or two orders: the fish's length
   (30 to 45 mm in adults) fits only the rows.
2. Bind `mesh_axes` alone. The error gives the range of `mesh_origin` for which the meshes lie wholly on the grid
   (for PF_1: z -314..-292, y 974..1355, x -335..-232) and the first slice's ImageJ label.
3. Within that range the place is measured: fill the outlines on a few slices for each candidate, and take the
   one where the image's gradient is strongest on the outlines (score: mean gradient magnitude on the outline
   pixels minus the slice's mean, in grey levels per pixel, over 12 slices spread through z; in-plane place by
   cross-correlation, z by trying every page offset in the range). The same score separates the directions.

A `mesh_origin` that leaves less than half of the meshes on the grid on some axis is refused; one that is off by
a few voxels cannot be told from the files and is not caught.

**What was measured** for this deposit (score at the binding's values; "next" is the best score of any other
order or direction that fits the grid, each at its own best place):

| specimen | grid z, y, x | voxel | mesh_axes | mesh_origin | score | next | first slice's label |
|---|---|---|---|---|---|---|---|
| PF_1_11WPF | 282 x 1156 x 394 | 10 um | z, -x, y | -300, 1230, -282 | 6.75 | 2.30 | fish01_301.tif |
| PF_2_13WPF | 531 x 1948 x 536 | 10 um | z, -x, y | -129, 2068, -525 | 5.99 | 2.49 | fish_02_129.tif |
| PF_3_16WPF | 591 x 1987 x 559 | 10 um | z, -x, y | -346, 2223, -451 | 5.55 | 2.04 | fish03_0346.tif |
| PF_4_20WPF | 505 x 1736 x 618 | 16 um | z, -x, y | -509, 1919, -641 | 5.35 | 2.57 | fish04_0509.tif |
| PF_5_MALE1 | 873 x 2407 x 481 | 19 um | z, y, x | 1, 0, 0 | 3.20 | 1.68 | M1000.tif |
| PF_6_MALE2 | 1074 x 3493 x 943 | 19 um | not established | | | | M2_0000.tif |
| PF_7_MALE3 | 1074 x 3519 x 1196 | 19 um | not established | | | | M3_0000.tif |
| PF_8_FEMALE1 | 708 x 1893 x 516 | 25 um | z, -x, y | -20, 1912, -19 | 6.41 | 2.79 | none |
| PF_9_FEMALE2 | 862 x 2633 x 766 | 19 um | z, -y, -x | 0, 2631, 766 | 2.46 | 1.96 | vol_000.tif |
| PF_10_FEMALE3 | 1116 x 2691 x 1064 | 19 um | not established | | | | PF_10_FEMALE3_0000.tif |

- Three frames occur. The juveniles and PF_8 have mesh x running **back** along the rows and mesh y along the
  columns, a mirror image of the scan, cropped on every axis. PF_5 has mesh x, y, z along columns, rows, pages
  with the grid starting at the scan's corner. PF_9 is that grid turned half round in the plane: rows and
  columns both run against mesh y and x, from the far corner (2631, 766 of 2633 x 766).
- For PF_1 all 48 orders and directions were tried: 8 fit the grid, and the 7 others score 0.91 to 2.30 against
  6.75. For the other specimens the 8 directions of each order that fits were tried (one order; two for PF_9).
- Where the first slice's label keeps the scan's slice number (`fish01_301.tif`), `mesh_origin` z is minus that
  number: a slice numbered N has its centre near mesh z = N x voxel size.
- Precision: about a voxel. One voxel off on x costs 1 to 17% of the score, on y and z 0 to 5%, and the score is
  flat within half a voxel on z (PF_1 at z -300, -300.5, -301: 6.75, 6.77, 6.70), so whole numbers are bound.
- PF_9's margin is the smallest (2.46 against 1.96). The same place, within one page, came out of a second
  measurement on slices blurred over 5 pixels (1.92 against 1.14 for the next direction).
- Seen by eye as well: outlines drawn on a middle slice of PF_5 and of PF_9 follow the body wall, the liver,
  the swimming bladder and the eye's layers and lens.
- **PF_6, PF_7 and PF_10 are not established**, and no label is bound for them. Their slices are dim (99th
  percentile 60 to 75 grey levels, against 125 to 210 in PF_5) and the score has no peak that stands out: PF_6
  1.1 against 0.86, PF_7 1.4 against 1.0 with places 20 voxels apart between two measurements, PF_10 1.39
  against 1.34 (5-pixel blur, order z, y, x; the order z, y, mesh z along the columns scores under 0.9). The
  tissue's extent on the slices is what `["z", "y", "x"]` at about 0, 0, 0 gives for PF_6 and PF_7, and what a
  mirrored y gives for PF_10 (whose folder `PF10-STL` holds files named `PF_8_FEMALE3-*`), but an extent is not
  a measurement of the place. They need a measure that does not rest on edge contrast, or a look by eye.

## Limits

- One specimen per label; the structure table is this deposit's. Another deposit's structure names are refused.
- The frame is two params measured per specimen; nothing in an STL or in these TIFFs lets the snippet find it.
- A structure's outline that folds over itself is filled by the even-odd rule, as any parity fill does.
- The grid's size is the first TIFF's rows and columns and the number of `.tif` urls; a slice of another size
  among them is the raw snippet's finding, not this one's.
