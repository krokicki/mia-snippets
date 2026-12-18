# jpeg-zip-asset-json-rle-masks-i869

Reads the JPEG pictures of a zip **and** the instance masks that one annotation JSON of the same zip holds for
them as uncompressed run-lengths. The JSON has the layout of the Cell Instance Segmentation Dataset (CISD,
issue #869), which is not MS COCO:

```json
{"info": {...},
 "categories": ["RED_BLOOD_CELL", "NEUTROPHIL", "SUPERFICIAL", "UROTHELIAL"],
 "assets": [{"asset_id": 0, "file_name": "0241_BB_01471.jpg", "set": "test",
             "annotations": [{"annotation_id": 2,
                              "data": [{"category_name": "SUPERFICIAL", "bbox": [20, 105, 163, 334],
                                        "mask": {"counts": [7368, 5, 22, 1, 320, ...], "size": [214, 356]}},
                                       ...]}]},
            ...]}
```

One snippet gives both arrays, so that they cannot disagree about which asset is which plane:

- without `masks`: the pictures, `zcyx` `uint8`, c = R, G, B (a raw);
- with `masks: true`: the instance ids, `zyx` `uint16`, 0 = background (a label).

A label takes its raw's params and adds `masks: true`; plane k of both is then the same asset and pixel (y, x) the
same place.

## What it reads

- **URL**: one, the zip. Not a member and not a glob: the JSON is named by `annotations`, the pictures by
  `images`.
- **Assets**: the entries of the JSON's `assets`, in the order of their `file_name` as strings (not the file's
  order), all of them or the ones `assets` and `set` choose.
- **Pictures**: `images` names a folder of the zip. An asset's pictures there are
  - the member `<folder>/<file_name>`: one picture, one z plane (CISD: `CISD/edf`, `CISD/center_slice`), or
  - the JPEG members `<folder>/<file_name without extension>/<any name>`, sorted by name: one z plane each
    (CISD: `CISD/stack/0241_BB_01471/00000.jpg` .. `00020.jpg`, the 21 focal planes of one field).

  Every chosen asset needs pictures in the folder, and all the same number of them (the depth); else open
  raises.
- **Slots**: asset k is the z planes `k * depth .. k * depth + depth - 1`. With one picture per asset z is a stack
  of independent pictures. With a folder of pictures per asset, z inside a slot is that asset's own stack, and a
  new, unrelated field starts every `depth` planes. `assets` naming one asset gives that one field as a volume of
  its own.
- **Grid**: an asset's height and width are the `size` its masks state (all instances of an asset must state the
  same). Open therefore reads no picture. A picture is decoded when its plane is read, and one whose size is
  not its asset's raises, naming both. The masks array reads no picture at all, so this check is the pictures
  array's: bind the two together.
- **Canvas**: an array has one shape. Assets of one size (one asset, for example) are read at that size. Where
  the chosen assets differ, every plane is `canvas` [height, width]: the asset's pixels sit unchanged in the
  centre, at row `(H - h) // 2` and column `(W - w) // 2`, and the rest is 0, in the pictures and in the masks.
  That is where `jpeg-zip-canvas-glob` puts a picture, and for a folder of one picture per asset the order is
  its order too (the member names sorted).
- **Masks**: `mask.counts` are the lengths of alternating runs of background and object, background first (so a
  mask starting with an object starts with 0), along the rows (row-major, C order), filling `size[0] * size[1]`
  pixels. `bbox` is `[first row, first column, last row, last column]` of the object, both ends included. Open
  checks **every instance of the chosen assets** against its bbox, from the runs: a file whose runs go down the
  columns (COCO's order) or whose bbox is written another way raises there and is not read. Each instance also
  needs a `category_name` of the file's `categories`, runs that sum to the grid, and at least one pixel.
- **Ids**: `ids: instance` (default) gives each instance its 1-based number among its asset's instances, in file
  order (all `annotations[].data[]` of the asset, flattened); ids restart in every asset. `ids: semantic` gives
  the 1-based position of its `category_name` in `categories`. Masks of one asset may overlap (they outline
  whole cells that lie over each other): the instance covering fewer pixels is on top, of two equal ones the
  later in the file. With one picture folder per asset the asset's one mask image is on every plane of its slot.
- **Axes** `zcyx` / `zyx`, the z axis is there for one picture too. **Voxel size** `None`: the JSON states none
  and a JPEG's density is a print size. **Access** `plane`: any region of a plane costs decoding its picture, or
  painting its asset's masks; the last plane built is kept, so the three channels of a plane cost one decode.
- **I/O**: the zip is read by range through `io` (staged whole only where the server serves no ranges). Open
  reads the zip's directory and the JSON member (CRC-checked), parses it and checks the chosen assets. A picture
  is read from the zip when its plane is read, in io's 1 MiB blocks: the pictures of one asset's folder lie
  together, so a slot costs a few requests, not one per picture. Reading masks costs no request.

## Choosing params

No param needs `harness describe`: leave one out and the error at open says what the file offers. A binding with
only the url gets, round by round:

- `annotations`: the JSON's member name. Without it the error lists the zip's `.json` members.
- `images`: the pictures' folder; the masks need it too (it gives their depth). Without it, or naming no such
  folder, the error lists every folder that holds the assets' pictures, with its number of assets and of
  pictures per asset. The folders are found from the JSON's file names, so macOS sidecars and stray files are
  not offered.
- `canvas`: without it, where the chosen assets differ in size, the error states the sizes (above 30 of them:
  their number and the range of heights and widths), the smallest canvas and the share of it that would be fill.
  Take the smallest; every pixel beyond an asset is fill.
- `assets`, `set`: only to bind part of the file: one asset as its own volume (`assets: 0241_BB_01471`, no
  canvas), one stain or slide by pattern, or the file's `train` / `test` split. A pattern or a set that matches
  nothing raises with the file's names or sets.
- `ids`: `instance` for one id per object; `semantic` for the category as the class.
- `masks`: `true` on the label.

## What the fill and the ids mean

- The 0 around an asset on a canvas is "no picture here", not "no object": it cannot be told from background by
  its value. The harness draws crops anywhere on the canvas, so a crop can lie partly on fill, black in the
  pictures.
- 0 inside an asset is "no outlined object", which is "no object" only as far as the dataset outlined every one.
- Where two instances overlap, only the smaller one's id is there; the larger one's mask has a hole. An
  instance wholly under smaller ones has no pixel in the array.
- The one mask image of an asset is repeated on every picture of its slot. Whether an outline drawn on one
  rendering of a field fits each focal plane is a fact of the dataset; the pictures are on one grid.

## Known limits

- This JSON layout only: `assets[].annotations[].data[].mask` with `counts` as a list of numbers. COCO files,
  compressed (string) run-lengths, column-major runs and polygons raise.
- An asset without an instance has no size in the file and raises at open; leave it out with `assets`.
- The pictures are 8-bit JPEGs with three samples (taken as R, G, B) or one (grey, R = G = B); anything else
  raises when its plane is read. EXIF orientation is not applied.
- One zip per array; the JSON and the pictures are members of the same zip.
- A slot is not a volume to the harness: a crop several planes deep can span the end of one asset's slot and
  the start of the next. Bind single assets (`assets`) where true volumes are needed.
- The whole JSON is parsed at every open and the runs of every chosen instance are kept (the example: 19.8 MB,
  9,378 instances, about 4 million numbers).
- Tested on the real file: the binding below, and its planes against a separate decoding (see the binding's
  `reasons`). `ids: semantic`, `set`, `assets` with several patterns, a stored zip, a server without ranges, a
  grey JPEG, assets of one size without a canvas and the error paths other than the missing-param ones were
  exercised on synthetic zips only.

## Example

`examples/zenodo-5938893-urothelial-cell-zstacks.yaml`: the Cell Instance Segmentation Dataset (Zenodo 5938893,
`CISD.zip`, 1.9 GB, 93,869 members, all deflated): 3,911 fields of Papanicolaou-stained urothelial cells, each as
an extended-depth-of-field picture (`CISD/edf/`), a centre slice (`CISD/center_slice/`) and a 21-plane focal
stack (`CISD/stack/<stem>/00000.jpg` .. `00020.jpg`), with `CISD/CISD.json` (19.8 MB) holding 9,378 instances,
2 to 7 per field. The fields have 3,544 distinct sizes, 150..706 high and 140..710 wide, so both pairs take the
canvas `[706, 710]`:

- raw 0 `(3911, 3, 706, 710)`, the EDF pictures, with label 0 `(3911, 706, 710)`;
- raw 1 `(82131, 3, 706, 710)`, the focal stacks in slots of 21 planes, with label 1 `(82131, 706, 710)`.

What was checked on the real file is in the binding's `reasons`. The example binding's `snippets_commit` is the
commit before this snippet's own (a binding can't name the commit that adds it); a binding written by the worker
names a commit that contains the snippet.
