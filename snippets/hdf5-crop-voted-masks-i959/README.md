# hdf5-crop-voted-masks-i959

Reads the **annotators' choice among the candidate masks** of an HDF5 crop set and presents it as a label: one
plane per crop, or pasted on the image the crops were cut from. One URL per array: a plain URL (https, public
`s3://`) or a zip member (`<zip url>::<member>`).

It is for the split files of Zenodo 15480470 (STED images of synaptic proteins, masks chosen on Zooniverse):

| member of `valid_2024-05-16.hdf5` | stored | what it is |
|---|---|---|
| `crops` | uint16 `[1140, 80, 80]` | the image crops (raw, read by `hdf5-zip-member-krokicki-134`, `key: crops`) |
| `crops` attribute `metadata` | JSON text, 1,102,698 characters | a list with one object per crop: the votes |
| `masks` | uint8 `[1140, 8, 80, 80]` | 8 candidate masks per crop, values 0 and 1 |
| `labels` | uint8 `[1140, 1]` | a shape class per crop (equal to `class_majority` of the metadata) |
| `original_images/<name>.tif` | uint16 `[2, Y, X]` | the two-colour images the crops were cut from |

`masks` alone is not an annotation: a generic reader returns all 8 candidates (`czyx`, which does not pair with
the crops) or one fixed candidate for every crop. Which candidates were chosen is in the metadata only:
`seg_votes` lists a crop's votes, each the number of a candidate, and `seg_majority` the candidate with the most
votes. This snippet reads the attribute when the array is opened and returns, per crop, the mask the votes stand
for.

## What it reads

- **On the grid of the crops** (no `image`): `zyx [N, 80, 80]` `uint8`, plane `i` = the chosen mask of crop
  `i`, in the file's order. It pairs with `crops` read as a `zyx` stack.
- **On the grid of an original image** (`image: original_images/<name>.tif`): `zyx [channels, Y, X]` `uint8`,
  z being the image's channel, as `hdf5-zip-member-krokicki-134` presents that dataset. Every crop whose
  `img_name` is `<name>.tif` has its chosen mask pasted into plane `channel` at rows `id_coord[0] - 40 ..
  id_coord[0] + 39` and columns `id_coord[1] - 40 .. id_coord[1] + 39` (half the crop's side). This is the
  target the deposit's loader builds (`synaptic-protein-segmentation.py`), made binary. Where the masks of two
  crops overlap, the crop later in the file gives the id.
- **The chosen mask.** `choice: majority`: the plane `seg_majority` names, as stored (nonzero = set).
  `choice: votes`: over the planes `seg_votes` names, a plane as often as it was voted for, a pixel is set
  where the share of votes whose plane has it reaches `threshold` (default 0.5). That share is the loader's
  `mean(masks[i][votes])`; the loader keeps it as a float, a label has to be whole numbers.
- **Votes that name no plane.** The planes are `0..7`; `seg_votes` and `seg_majority` also hold 8, and
  `seg_votes` -1. Neither is a stored plane, so neither is counted, and a crop with no counted vote is an empty
  plane. The loader drops 8 the same way (`votes < len(mask)`) but lets -1 through, and numpy then reads
  `mask[-1]`, plane 7. This snippet does not follow that: it is taken for an accident of the loader. What it
  changes is measured below.
- **Ids.** 1 inside the mask (`ids: binary`), or the crop's `class_majority` + 1 (`ids: class`), 0 elsewhere.
- **Access.** `io.open` with h5py's file-object driver: range requests in `io`'s 1 MiB blocks. A deflated zip
  member (or a server without Range) raises `NeedsFetch` and is staged whole with `io.fetch` (`access: file`).
  Otherwise `plane` for unchunked masks, as here, and `chunk` for chunked ones.
- **When.** `open_array` reads the file's headers and the metadata attribute and no mask: 3,331,632 bytes for
  this file from an empty cache (four blocks), the raw's open included. `read` reads, for each crop under the
  region, only the planes that were voted for, and of them only the rows and columns under the region: a
  crop's 8 planes are 51,200 bytes, so a plane of the crop grid is one block. On an image grid a 256 × 256 box
  reads the crops that touch it; a whole plane reads the voted planes of every crop of that channel, at most
  the 58 MB of `masks`. Ints, slices, steps and backward slices are read as numpy would; an index outside the
  array raises `IndexError`, an axis it does not have `KeyError`.
- **Voxel size.** `None`: the file has no attribute that gives one.

## Params

Each is chosen from this snippet's own errors; no other tool is needed.

- `key`, `patches`: the mask dataset and the crop dataset. Left out or wrong:

  ```
  params.key is needed, the HDF5 path of the candidate masks, stored [crops, candidates, y, x] (got None); the
  file holds (dtype, stored shape): crops (uint16 [1140, 80, 80], attributes ['metadata']), labels (uint8
  [1140, 1]), masks (uint8 [1140, 8, 80, 80]), original_images/R-Homer_GARSTAR635_M-PSD95_GAMAlexa594_Block_01.tif
  (uint16 [2, 3300, 2273]), original_images/R-Rim_GARSTAR635_M-Bassoon_GAMAlexa594_Block_01.tif (uint16 [2, 2889,
  2897])
  ```

  `key` is the rank 4 one, `patches` the rank 3 one with the `metadata` attribute and the same crops, y and x;
  a pair that does not fit is refused with both stored shapes.
- `choice`: `majority` or `votes`. Left out or another word:

  ```
  params.choice is needed, how a crop's mask is chosen among its 8 candidate planes (got None): 'majority', the
  plane seg_majority names, or 'votes', the mean of the planes seg_votes names (a plane as often as it was voted
  for), kept where it reaches params.threshold; the metadata of the 1140 crops has the keys ['bbox', 'channel',
  'class_majority', 'class_votes', 'cluster_id', 'id_coord', 'idx_total', 'img_name', 'seg_majority',
  'seg_votes', 'x_coord', 'y_coord']; seg_votes holds 35369 votes with the values -1 (x156), 0 (x1568), 1
  (x2876), 2 (x3614), 3 (x4232), 4 (x5662), 5 (x6041), 6 (x3674), 7 (x3971), 8 (x3575); seg_majority is 0 (x32),
  1 (x70), 2 (x127), 3 (x145), 4 (x239), 5 (x301), 6 (x62), 7 (x65), 8 (x99); the candidate planes are 0..7, so
  a vote for another number names no stored plane and is not counted; class_majority is 0 (x531), 1 (x153), 2
  (x36), 3 (x382), 4 (x38)
  ```

  The counts say what each choice costs: `seg_majority` 8 on 99 crops means 99 empty planes with `majority`.
  `votes` is what the deposit's own loader averages. A crop whose metadata lacks the key the choice reads is
  refused with the crop's number and its keys.
- `threshold`: only with `choice: votes`; a number above 0 and up to 1, default 0.5. 1 keeps the pixels every
  voted plane has, a small number their union.
- `ids`, `classes`: `ids: class` paints a mask with the crop's `class_majority` + 1 and needs `classes`, the
  class numbers the crops have, each once. Left out or different, the error names them with their counts
  (`names exactly the values of class_majority, each once, [0, 1, 2, 3, 4] here (class_majority: 0 (x531), 1
  (x153), 2 (x36), 3 (x382), 4 (x38))`). The file names no class: the names are the binding's, with their source
  in its reasons.
- `image`: the HDF5 path of an original image, the `key` its raw is bound with. A path that is not a
  `[channels, Y, X]` dataset, or that no crop names, is refused with the `img_name` values and their counts
  (`'R-Homer_GARSTAR635_M-PSD95_GAMAlexa594_Block_01.tif' (x696),
  'R-Rim_GARSTAR635_M-Bassoon_GAMAlexa594_Block_01.tif' (x444)`) and the file's datasets.

## valid_2024-05-16.hdf5 (Zenodo 15480470)

137,549,360 bytes, plain HDF5, every dataset unchunked and uncompressed, served by zenodo.org with range
requests. Measured on the whole file (fetched once for this, outside the smoke test):

- **`masks`** holds 0 and 1 and nothing else (58,368,000 values, 2,568,703 of them 1). No two crops have 8
  equal planes; per candidate, 0 to 256 crops have an empty plane.
- **Metadata.** 1140 objects, every one with the same 12 keys. `idx_total` is the crop's number.
  `class_majority` equals `labels` on all 1140 crops. `seg_majority` is always one of the most frequent votes.
  A crop has 1, 3, 6, 10, 15, 21, 28 or 36 votes (884 crops have 36).
- **`id_coord` is `[y, x]`, the crop is 40 before to 39 after it**: `crops[i]` equals
  `original_images/<img_name>[channel, y-40:y+40, x-40:x+40]` on all 1140 crops, and no crop leaves its image.
- **Empty planes.** `votes`: 5 crops (82, 919, 1056, 1090, 1094; their votes are `[8]` or `[-1, 8, 8]`).
  `majority`: 99 crops (`seg_majority` 8), 94 of which have a mask with `votes`.
- **The two choices.** Pixels set: 357,342 with `votes`, 341,230 with `majority`. On the 1041 crops where
  `majority` is not empty the two have a mean IoU of 0.85 (median 0.88); they are equal on 86 crops.
- **-1.** 156 votes on 114 crops. Read as plane 7, as the loader's indexing does, the thresholded mask differs
  on 47 crops, 1399 pixels in all.
- **Classes.** `class_majority` 0 to 4. The loader names 0 to 3 (round, elongated, perforated, multidomains)
  and uses only the crops of those classes; nothing in the deposit's files names 4 (38 crops here).
- **On the images** (`choice: votes`): 201,284 pixels set of the Homer/PSD95 image `[2, 3300, 2273]` (696
  crops, 1.3 %), 155,890 of the Rim/Bassoon image `[2, 2889, 2897]` (444 crops, 0.9 %); 138 and 30 pixels lie
  under the masks of two crops.

## Known limits

- **A mask is of one cluster, the background is not "no protein".** Each crop was cut around one protein
  cluster and its mask covers that cluster. Other clusters in the same 80 × 80 crop are not in its plane, and
  crop boxes overlap (945,135 pixels of the Homer image lie under two or more boxes). On the image grid the
  masks of all crops are together, but clusters no crop was cut for stay unlabelled.
- **Not the loader's -1.** See above; a binding that wants the loader's target exactly cannot have it here.
- **Binary, not the vote share.** The loader's float mean is not presented.
- **Class 4 has no name** in the deposit, and `ids: class` paints it as 5 like any other class.
- **Overlaps on the image grid** keep the later crop's id; with `ids: binary` that is a union.
- **A crop that leaves its image** is pasted clipped, crop pixel `(r, c)` at image `(y - 40 + r, x - 40 + c)`.
  No crop of this file does; tested on synthetic files only.
- **Only the valid split was read.** The train and test files (3741 and 1386 crops) are laid out the same by
  the record's probe; their vote and class values are whatever the errors above list for them.
- The metadata is read and parsed whole at every open (1.1 MB here). `y_coord`, `x_coord`, `bbox`,
  `class_votes` and `cluster_id` are not used. One file per array.

## Example

`examples/zenodo-15480470-sted-synaptic-protein-segmentation.yaml`: `crops` as raw 0 through
`hdf5-zip-member-krokicki-134`, `masks` with `choice: votes` as its binary label. With
`MIA_HARNESS_JOB_BYTES=5000000000 MIA_HARNESS_ALLOWED_HOSTS=zenodo.org`:

- `harness smoke`: ok; raw `[1140, 80, 80]`, label `[1140, 80, 80]`; no warnings, no errors; 3,331,632 bytes
  fetched from an empty cache, in 9 min 56 s (zenodo.org answered most range requests with 429 after the
  whole-file fetch of these tests; `io` waits and asks again).
- `harness describe --binding`, 5 planes (z 114, 342, 570, 798, 1026): label `uint8`, `access: plane`, one id
  (1) on each, `fraction_nonzero` 0.018, 0.057, 0.125, 0.017, 0.025, 1 to 4 components.
- `harness crop --n 4 --seed 1`: 4 crops (planes 90, 1037, 1013, 48, each the whole 80 × 80 crop), none
  rejected for content or as unlabelled. The overlay of plane 90 shows the mask on the bright cluster at the
  crop's centre. `harness verify` found one fault per crop, `crop.json has no licence`: the record block of the
  issue, all this test had of the record, carries no `license`.
- Through the loader and `io`, against h5py on the same file: the whole array equal to the mean of the counted
  votes' planes thresholded, computed apart from the snippet, for `votes`, `majority`, `votes` with
  `threshold: 0.9` and `ids: class` (ids 1 to 5); on both original images the whole `[2, Y, X]` array equal to
  the loader's paste (`max(0, y-40):min(y+40, Y)`) of those masks for `votes`, `majority` and `ids: class`,
  200 random 256 × 256 boxes each, and stepped and backward regions.
- On synthetic files over the harness's range server, through the loader (21 tests): both grids against a
  reference written from the definition, for every choice, thresholds 0.01 to 1, class ids, unchunked and
  chunked masks, stored and deflated zip members, a crop that leaves its image, crops without a counted vote,
  ints, slices, steps, backward and empty slices; one plane of a 15 MB mask set read in at most two blocks;
  and every refusal above.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
