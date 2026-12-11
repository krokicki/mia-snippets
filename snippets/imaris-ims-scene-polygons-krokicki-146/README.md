# imaris-ims-scene-polygons-krokicki-146

Reads one array of one **Imaris file** (`.ims`, an HDF5 file) with `h5py`, from a zip member
(`<zip url>::<member>`) or a plain URL. Exactly one URL per array, and exactly one of two params says which
array:

- `channel: <c>`: the **image**, one channel at full resolution, `zyx`, without the padding Imaris stores.
- `folder: <name>`: a **label**, the polygons of one folder of the file's Surpass scene drawn as instance ids on
  the image's grid, `zyx`, the same shape as the image.

So a file that holds an image and its annotation is bound twice, with the same URL. Written for
`zenodo-11353017-zebrafish-dorsal-aorta-contours`: confocal stacks of the dorsal aorta of zebrafish embryos, in
which the outline of each endothelial cell was clicked in Imaris as a Measurement Points object.

## The file

```
DataSetInfo/Image                 attrs X, Y, Z (voxels), ExtMin0..2, ExtMax0..2 (x, y, z), Unit
DataSetInfo/Channel <c>           attr Name ('Pecam1-EGFP', 'T PMT')
DataSet/ResolutionLevel <r>/TimePoint <t>/Channel <c>/Data     zyx, gzip chunks, padded to whole chunks
Scene8/Data  (Scene/Data)         the Surpass scene as XML text, in variable-length pieces of 1,000,060 bytes
```

Imaris writes every attribute, numbers included, as an array of single characters (`X` = `'2','0','4','8'`); the
snippet joins them. `ExtMin` and `ExtMax` are the outer corners of the volume, so

```
voxel size = (ExtMax - ExtMin) / (X, Y, Z)          in Unit; voxel i spans [ExtMin + i * size, ExtMin + (i + 1) * size)
```

In the scene, a folder is a `bpComponentGroup` and an object drawn by clicking points is a `bpMeasurementPoints`;
both are named by their `bpSurfaceComponent/name`, and a folder's members lie inside its `bpSurfaceComponent`:

```xml
<bpComponentGroup><bpSurfaceComponent><name>annotated cell outlines</name> ...
  <bpMeasurementPoints><bpSurfaceComponent><name>cell 1</name> ... </bpSurfaceComponent>
    <Point Name="A" Position="104.160 12.713 15.207" TimeIndex="0"/>
    <Point Name="B" Position="102.754 12.506 15.569" TimeIndex="0"/> ...
    <LineMode>Polygon</LineMode> ...
```

`Position` is x y z in the image's unit. `LineMode` `Polygon` is Imaris joining the points in file order.

## The image (`channel`)

- `DataSet/ResolutionLevel 0/TimePoint <t>/Channel <channel>/Data`, cut to `Z, Y, X` of `DataSetInfo/Image`.
  The tested file stores `[32, 512, 2048]` for an image of `[32, 400, 2048]`: rows 400 to 511 are padding
  (zeros) and are never returned; an index beyond the image is an `IndexError`. The other resolution levels are
  the file's pyramid of the same image and are not read.
- `axes` `zyx`, the dataset's own dtype (uint16 here), nothing cast or scaled.
- `read` turns the region into one h5py hyperslab, so only the chunks under it are decoded. Ints, negative
  ints, and slices of either direction and any step are read.
- **Access.** A stored zip member or a plain file on a server that honours Range is opened with `io.open` and
  read by chunk (`access: chunk`, or `plane` for a contiguous dataset). A deflated member (all of this
  dataset's) or a server without Range raises `NeedsFetch`; the file is then staged whole with `io.fetch`
  (`access: file`).
- A file whose `Data` is smaller than the stated image, or whose channel group states another size in
  `ImageSizeZ/Y/X`, is refused with both.

## The label (`folder`)

- Every Measurement Points object directly in the named folder is one instance. Its id is its position in the
  folder, from 1, in file order. That is not always the number in its name: `embryo01_48hpf` has `cell 1`,
  `cell 2`, `cell 3`, `cell 5`, ... `cell 10`, which are ids 1 to 9.
- A point lies in voxel `floor((Position - ExtMin) / voxel size)`: x the column, y the row, z the plane, no
  axis reversed. The id is written to the voxel of each point and to every voxel that the straight line from
  each point to the next passes through, so an outline is connected face to face. With `close`, the line from
  the last point back to the first is drawn too. All other voxels are 0.
- A line is a line: one voxel wide, in three dimensions. The points of an outline wander through z (the cell
  lies on the wall of a tube), so one z plane holds the pieces of the outline that cross it, not a closed ring,
  and nothing is filled: the file has no surface for the cell, only its border.
- Where two objects meet in a voxel (neighbouring cells share a junction), the lower id keeps it.
- Parts of a line outside the image are cut off at its faces; a folder that marks no voxel at all is refused,
  with the image's extent and the points' `TimeIndex` values.
- Only points whose `TimeIndex` is the time point are drawn (0 in a file with one time point).
- `uint16` (`uint32` past 65,535 objects). `access: plane`: the scene is read at open and a plane costs no
  bytes, so the harness can search a whole plane for an annotation. Opening costs what the image costs for a
  deflated member (the whole file, shared in the cache with the raw); over Range it is the HDF5 metadata and
  the scene text (1 MB here).

**Voxel size** of both arrays: `(ExtMax - ExtMin) / (X, Y, Z)` in nm, by `Unit` (`nm`, `um`, `µm`, `micron`,
`mm`, `m`); `None` for any other unit. For the tested file `{z: 1000.0, y: 103.783, x: 103.783}`.

## Params, and how each is chosen

None needs `harness describe`. Bind the file with no params (or any wrong one) and `harness smoke` reports what
the file offers; for the tested file:

```
ValueError: params must name exactly one of `channel` (the image: a channel number) and `folder` (a label: a
scene folder), and `timepoint` where the file has several; got channel None, folder None. <url> offers image
channels (`channel`): 0 'Pecam1-EGFP', 1 'T PMT'. scene folders of Measurement Points objects (`folder`; each
object with its number of points): 'annotated cell outlines' with 9 object(s): 'cell 1' (79), 'cell 2' (67),
'cell 3' (61), 'cell 4' (56), 'cell 5' (75), 'cell 6' (64), 'cell 7' (76), 'cell 8' (53), 'cell 9' (85);
'annotated+enriched cell outlines' with 9 object(s): 'cell 1' (239), ...; 'annotated+enriched+spline cell
outlines' with 9 object(s): 'cell 1' (644), ...; 'annotated+enriched+spline+projected cell outlines' with 9
object(s): 'cell 1' (656), ...; 'orientation' with 3 object(s): 'A-B anterior-posterior' (2), 'A-B
dorsal-ventral' (2), 'A-B left-right' (2)
```

- `channel` (int): the channel number, chosen by the name the error gives it (`0 'Pecam1-EGFP'` is the record's
  junction stain; `T PMT` is the transmitted light detector). The names and the number of channels differ per
  file.
- `folder` (str): the folder's name, exactly as listed. Choose the folder that holds what the record calls the
  annotation: here `annotated cell outlines`, the points a person clicked. The three `+...` folders are the
  authors' processing of the same outlines (points added between the clicked ones, a spline through them, the
  spline projected onto the vessel surface) and `orientation` is three body axes, not cells. Folder names differ
  per file too: `wt_angiogram_data/Embryo08_72hpf.ims` has `annotated cell outlines (V1)` and `... (V2)`, and
  `annotated angiogram slices`. The scene's top folder is listed as `Scene` when objects lie directly in it.
- `close` (bool, default `false`): `false` draws what the file states, the points joined in file order. `true`
  also joins the last point to the first. Choose `true` when the objects are outlines of something, which the
  folder's name or the record says; the file itself does not. In the tested folder the last point of an object
  lies 0.3 to 25.5 voxels from its first, where consecutive points are a median 20 voxels apart, and closing
  adds 49 voxels to 13,019. An object of one or two points is the same either way.
- `timepoint` (int): needed only for a file with several time points; the error lists them. It selects
  `TimePoint <t>` of the image and the points with that `TimeIndex`.

A param of the wrong type (`channel: "0"`, `close: "yes"`), `channel` together with `folder`, and `close` without
`folder` are refused the same way.

## Refused, at open

- A file without `DataSetInfo/Image` (not an Imaris file), or whose `X, Y, Z`, `ExtMin`, `ExtMax` are not
  usable numbers; the error shows what the file has.
- `folder` for a file without a scene; a scene that is not XML, or that carries a DOCTYPE or entity
  declaration; a point whose `Position` is not three numbers.
- An object of the chosen folder with more than one point whose `LineMode` is not `Polygon`: the snippet does
  not know how another mode joins points, and does not guess.

## Known limits

- **Outlines, not filled cells.** See above. A crop shows the label as thin line pieces along the junctions.
- **The lower id wins a shared voxel**, so an outline can have gaps where it runs along a neighbour's.
- Straight lines between points: with the hand-clicked folder that is the annotator's polygon, 20 voxels a
  side on average; the `+spline` folders have points 2.4 voxels apart.
- `close` is the binding's claim. The snippet does not check that an object's ends are near each other.
- Only Measurement Points are drawn. Imaris Spots, Surfaces, Filaments and Cells are not read; the scene of
  the tested file holds none (beside the folders and objects above: a light source, a frame and the volume). Objects of sub-folders are listed under their own folder's name; two folders
  with the same name are read as one.
- Full resolution only. `ResolutionLevel 1...` are not offered, since the scene's grid is level 0.
- Folder and channel names are the file's own, so a binding over many files has to name them per file.
- `Unit` values other than those listed give `voxel_size_nm: None`; the label is still placed, since points
  and extents share the unit.

## Tested on

`examples/zenodo-11353017-zebrafish-dorsal-aorta-contours.yaml`: `eng_wt_data/embryo21_72hpf_pecamEGFP_DA.ims`
(a deflated member of `eng_wt_data.zip`: 77,645,575 bytes stored, 83,284,183 inflated), channel 0 as raw and
the folder `annotated cell outlines` with `close: true` as the label.

- **`harness smoke`**: ok. Raw and label both `zyx [32, 400, 2048]`; raw uint16, `access: file`; label uint16,
  `access: plane`; one warning, the label's dtype, which the record gives as `unknown`. From an empty cache
  77,932,761 bytes are fetched: the zip's directory and the member, once for both arrays.

  ```json
  {"ok": true, "shapes": {"raw": [[32, 400, 2048]], "labels": [[32, 400, 2048]]},
   "warnings": ["label 0: dtype uint16 is not the record's ['unknown']"], "errors": [], "bytes_fetched": 77932761}
  ```
- **`harness describe --binding`** (8 planes): `voxel_size_nm` z 1000, y 103.78, x 103.78 for both. Label
  `fraction_nonzero` 0 on z 2 and 30, 0.0004 to 0.002 on z 6 to 22 with 3 to 7 ids per plane, each in several
  pieces (median 2 to 9 components), and a single pixel of one id on z 26: the outline pieces of a plane.
- **The mapping, measured.** The whole image and the label were read through the snippet. Channel 0 (the
  junction stain) at the 13,068 marked voxels, and minus the mean of its 15 x 15 in-plane surround:

  | label read as | mean | minus surround |
  |---|---|---|
  | the snippet's | **822** | **265** |
  | y mirrored | 139 | -2 |
  | x mirrored | 182 | 8 |
  | z mirrored | 213 | 12 |
  | shifted 5 voxels in y (+ / -) | 464 / 438 | -24 / -34 |
  | shifted 5 voxels in x, along most junctions (+ / -) | 767 / 772 | 220 / 228 |
  | shifted 1 plane (+ / -) | 629 / 613 | 175 / 126 |
  | shifted 2 planes (+ / -) | 363 / 371 | 48 / 27 |

  At the 616 clicked points alone, `floor` gives a mean of 980 and `floor(p + 0.5)` 873. All 616 points, and
  all 14,718 points of the scene, lie inside the image.
- **The label.** Ids 1 to 9 with 826 to 1,860 voxels each, on planes z 5 to 26 of 32. Without `close` 13,019
  voxels. The folder `annotated+enriched+spline+projected cell outlines` reads as 10,972 voxels, mean 614.
- **`harness crop --n 4`** (seed 1): 4 crops, no errors, 1 candidate rejected as unlabelled. `harness verify`
  reports only `crop.json has no licence` (the issue's Record block has no licence field). In the previews
  the outline runs along the bright cell border.
- **Two more files of the record**, opened through the snippet (not in the example binding):
  - `eng_wt_data/embryo01_48hpf_pecamEGFP_DA.ims`: channels `0 'Pecam1-EGFP', 1 'HRas-mCherry', 2 'T PMT'`;
    image `[59, 400, 2048]`, voxel z 1081.83, y and x 103.78 nm; `annotated cell outlines` has 9 objects
    (`cell 4` missing), 12,472 voxels with `close`, channel 0 mean 326 at them against 116, 114 and 122 with y,
    x and z mirrored.
  - `wt_angiogram_data/Embryo08_72hpf.ims`: channels `0 'Pecam1-EGFP', 1 'Dextran Texas Red', 2 'T PMT'`;
    image `[79, 280, 1878]`, voxel z 762.39, y and x 129.73 nm; folders `annotated cell outlines (V1)`,
    `annotated+enriched cell outlines (V1)`, `annotated+enriched+spline cell outlines (V1)`, the same three
    with `(V2)`, `annotated angiogram slices` (54 objects) and `orientation`. `annotated cell outlines (V1)`:
    12 objects, 14,481 voxels, channel 0 mean 5,597 at them against 775, 593 and 1,019 mirrored (image mean
    398).
- **Synthetic Imaris files** over the harness's local range server (12 tests, not part of this directory since
  a snippet PR adds nothing outside it): the image cut to the stated size from a padded dataset, over Range, in
  a stored and a deflated zip member and from a server without Range; any region (ints, negative ints, slices,
  steps, reversed, empty, out of range) against the same part of the whole array, for image and label; the
  lines against a dense sampling of every segment, open and closed; `floor` at voxel borders; a single point;
  the lower id in a shared voxel; lines cut at the image's faces; time points; units and a nonzero `ExtMin`;
  the scene in `Scene/Data`, in one piece and as a plain byte array; and every error named above.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
