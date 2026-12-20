# tiff-height-maps-surface-sheets-i1625

Reads **surface height maps, one single-page grey TIFF per surface**, as one integer label volume on the stack
the surfaces were drawn on. Written for the ground truth of the Zellige example dataset (Zenodo 6376582, an
inner ear organoid), which keeps beside its 35-plane confocal stack one height map per epithelial surface:

```
IEorganoid_C2-EXP6.6_Cntl_F10_Phalloidin_DAPI_25x.tif   the stack, uint8 35 x 465 x 520   (the raw, another reader's)
Surface1_Ground_truth_Height_map.tif                     float32 465 x 520, 85,897 bytes
Surface2_Ground_truth_Height_map.tif                     float32 465 x 520, 66,456 bytes
```

A height map is an image `z = h(y, x)`: a pixel holds the plane of the stack on which the surface lies in that
column of voxels, and 0 where the surface is absent. It is not a mask, and no reader of TIFF planes makes a
label of it: read as pixels, the two maps are a float `[2, 465, 520]` array beside a `[35, 465, 520]` raw.

## What it reads

- **URLs.** One height map per url, in the order of the ids: the first url is id 1, the second id 2. Plain
  urls; no globs (the order is the ids, so the binding writes it out). A url named twice raises.
- **File.** A TIFF of one grey page (tifffile series axes `YX`) with numeric samples. The example's are
  OME-TIFFs as Bio-Formats writes them: big-endian, float32, LZW, one row per strip. Whole-number sample types
  are read the same way. A stack, a colour or palette image, or a file that is not a TIFF raises with what it
  is. All maps of one array have one height and width.
- **Array.** `zyx`, `(depth, height, width)`, `uint8` (`uint16` above 255 maps). Height and width are the
  maps'; `depth` is `params.depth`, since a height map does not say how deep its stack is.
- **Values.** Voxel `(z, y, x)` is `k` where map `k` has `h(y, x) > 0` and `floor(h(y, x) + 0.5) == z`, and 0
  elsewhere. Each surface is a sheet one voxel thick: one voxel in every column where its map is above 0.
- **Heights are plane indices from 0, as stored; nothing is shifted.** The example's ground truth runs from
  13.5 to 34 in a stack whose planes are 0 to 34. (The deposit's `Surface?_Zellige_Height_map.tif`, the
  outputs of the Zellige program, count from 1, to 35; Zenodo's description says to take 1 off them before
  comparing with the ground truth. This snippet does not read maps that count from 1: with `depth: 35` they
  raise on their 35.)
- **Rounding: the nearest plane, a half goes up.** `floor(h + 0.5)`. The ground truth's heights are means of
  marked planes and have fractions (halves, thirds, quarters, ...). A height exactly halfway between two planes
  goes to the **higher** one, and that is not a rare case: 11,843 of the 28,218 surface pixels of Surface1 (42%)
  and 7,715 of the 17,128 of Surface2 (45%) are such halves. The deposit states no rounding rule. With halves
  going down, those pixels would lie one plane lower.
- **Exactly 0 is "absent".** Every sample above 0 is a height. So a surface drawn exactly on plane 0 cannot be
  told from no surface and is lost; a height between 0 and 0.5 is on plane 0. (The example's lowest height is
  13.5.) A negative, NaN or infinite sample raises: the snippet knows one way of saying "absent".
- **A height outside the stack raises.** If any nearest plane is above `depth - 1`, `open_array` raises with
  the files, how many of their pixels are outside and what the maps hold.
- **Collisions are never resolved silently.** A voxel holds one id. When the array is opened the snippet counts
  the voxels that more than one surface lands on (the same pixel above 0 in two maps, on the same nearest
  plane) and raises unless `params.collisions` states exactly that count, and, where it is above 0,
  `params.collision_keeps` says which id those voxels keep. The example has none (where both surfaces are
  present, Surface1 is 1 to 11 planes below Surface2), so its binding states neither.
- **Voxel size** is `None`. The maps' OME header gives `PhysicalSizeX/Y/Z` 1.0 µm (and X/YResolution to
  match), which is what an exporter writes for an image without a calibration: the stack's own header says
  0.69 µm, and a height map has no z step to state. The label is on the raw's grid and the raw carries the
  voxel size.
- **Access** is `file`. `open_array` takes each map whole and decodes it (152,353 bytes for the two of the
  example; at most 256 MiB a file), because what it has to refuse, a height outside the stack and a collision,
  is in the samples and not in a header. A read then fetches nothing and paints only the columns and planes of
  the region it is asked for.

## Choosing the params

- **`depth`** (required; declared optional in `snippet.yaml` only so that the snippet's own error can answer
  instead of the loader's). The z length of the raw the label pairs with: open the raw through its reader and
  take its shape (35 here). Without it `open_array` says what the maps hold:

  ```
  params.depth is required: the number of planes (z) of the stack the surfaces were drawn on, which is the raw
  the label pairs with; got None. A height map does not state it. The maps here are 520 wide and 465 high.
  Surface1_Ground_truth_Height_map.tif: heights 13.5 to 34 on 28218 of 241800 pixels (13616 whole numbers,
  11843 halfway between two planes), nearest planes 14 to 34; Surface2_Ground_truth_Height_map.tif: heights
  21.5 to 34 on 17128 of 241800 pixels (8476 whole numbers, 7715 halfway between two planes), nearest planes 22
  to 34. Heights are plane indices from 0, so the stack has at least 35 planes
  ```

  The least depth in that message is a lower bound from the highest surface, not the answer: a stack may have
  planes above its highest surface, and a wrong depth that is too large still opens (the harness then refuses
  the label for not having its raw's shape).
- **`collisions`** (default 0) and **`collision_keeps`** (`first` | `last`). Leave both out; if two surfaces
  share voxels, `open_array` raises with the count and, per pair of surfaces, how many they share. State that
  count, and with `collision_keeps` which surface a shared voxel belongs to: `first`, the first of the urls
  that name it (the lowest id), or `last` (the highest). The maps cannot say which; take it from what the
  dataset says about its surfaces, and give the reason in the binding. A stated count that is not the measured
  one raises, as does `collision_keeps` where nothing is shared.

Nothing here needs `harness describe`: every choice is answered by the snippet's own errors and by the raw's
shape.

## What was checked on the example

Both maps, whole, against the stack (`tiff-imagej-hyperstack-axes-range-i1514`, `axes: zyx`):

- The label is `[35, 465, 520]` `uint8` with the ids 0, 1 and 2 only: 28,218 voxels of id 1 on planes 14 to 34
  and 17,128 of id 2 on planes 22 to 34, one for each pixel above 0 of each map, and no shared voxel. It is
  equal, voxel for voxel, to a volume painted one pixel at a time from the maps as tifffile decodes them, and
  boxes of it (single planes, ranges of z with and without a step, single rows and pixels, boxes past the
  edge) are the same boxes of that volume.
- See the binding's reasons for what the stack says about the maps' orientation and their plane origin.

## Limits

- One sheet per map, one voxel thick. The thickness of an epithelium, or a surface that folds over itself (two
  heights in one column), is not something a height map holds.
- Rounding and the meaning of 0 are fixed, as above. A deposit whose maps count planes from 1, mark absence
  another way, or state heights in micrometres needs another reader.
- A map is decoded whole in memory, as float64 and as planes: about 16 bytes a pixel and map.
- Plain urls only; zip members were not tested.
