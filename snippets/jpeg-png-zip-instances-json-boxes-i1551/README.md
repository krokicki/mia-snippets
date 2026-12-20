# jpeg-png-zip-instances-json-boxes-i1551

Reads a zip of JPEG and PNG pictures, each with a small JSON that names it and states its size and its boxes, as
arrays: one picture per z plane, and the boxes of its JSON painted on the same plane.

```json
{"image": "labelme_CNN1_Keyence_Nbenth_myc_7_r0000_c0013.jpg", "width": 768, "height": 768, "source": "labelme",
 "instances": [{"class_id": 1, "class_name": "arbuscule", "bbox": [95.0, 682.0, 154.0, 709.0], "has_mask": true}]}
```

`png-zip-json-boxes-krokicki-281` reads another JSON (`size`, `objects`, `label`) and PNGs only, and
`jpeg-png-zip-sizes-glob-i565` reads such pictures but opens every one of them to learn its size (610 range
requests for the example, about 55 minutes on a host that limits requests). This snippet takes the sizes from the
JSONs instead, and checks each picture against its JSON when it reads it.

**It adds no pixels.** An array has one shape, and pictures of differing size are not put on a canvas: an array
holds the pictures of **one size** (`size`). Every plane is its file's pixels, unshifted, and a box's coordinates
are plane coordinates.

## What it reads

- **URL.** One url: the zip (a plain URL; `<outer zip>::<inner zip member>` for a zip nested in another). The
  files inside it are chosen by params, not by a `::<glob>` url, which raises.
- **`annotations`, `glob`** (both needed by every array). `fnmatch` patterns over the zip's member names (`*`
  also crosses `/`) for the JSONs and for the pictures. A JSON is paired with the picture `glob` matches whose
  file name is the JSON's `image` (a folder in `image` is ignored). The two must cover the same pictures: a JSON
  whose picture `glob` does not match, a picture that no JSON names, and two JSONs that name one picture raise
  at open and are named. One folder of pictures: two matches of one file name raise.
- **`size`** `[height, width]`. The array's planes are the pictures whose JSON states exactly this `height` and
  `width`, sorted by **member name as strings** (the order `jpeg-png-zip-sizes-glob-i565` gives the same
  pictures). Arrays that are given the same `glob`, `annotations` and `size` therefore hold the same file in the
  same plane.
- **A size is what a JSON states, and a picture must have it.** The header of the array's first picture is read
  at open and every picture is measured when its plane is read; one whose height and width are not its JSON's
  raises, naming both sizes. Such a JSON describes another frame than its picture (see "The example" for 110 of
  them), so its boxes have no place on the picture and this snippet presents neither.
- **Pictures** (no `ids`): `zcyx`, `uint8`, c = R, G, B. A file is a JPEG or a PNG by its first bytes, not its
  name. 8-bit pictures only. A grey picture (a one-component JPEG, a grey PNG) is given as R = G = B; a PNG's
  alpha sample is dropped only when it is 255 everywhere, otherwise the file raises, as do a palette PNG, a
  16-bit PNG and a four-component JPEG.
- **Boxes** (`ids`): `zyx`, `uint16`, 0 where no box is.
  - `ids: semantic` fills each box with its instance's `class_id` as the file gives it; `ids: instance` with
    the 1-based number of the instance in its JSON's `instances` (ids restart in every plane).
  - `class_name` keeps only the boxes of the instances with that `class_name`, with the same values (semantic:
    that class's id; instance: the number among all instances of the JSON, so an id means the same instance in
    every array). One array per class keeps the boxes of one class from hiding those of another.
  - A `class_id` has one `class_name` and a `class_name` one `class_id` in all matched JSONs, or open raises
    with the pairs it found: an id must mean one class.
  - `bbox` is `[x0, y0, x1, y1]`, the corners of a rectangle in picture coordinates in which pixel (row y,
    column x) is the square `[x, x + 1) x [y, y + 1)`. A box covers the pixels whose centre lies in
    `[x0, x1) x [y0, y1)`: for whole-number corners, columns `x0 .. x1 - 1` and rows `y0 .. y1 - 1`.
  - A box that reaches past its picture is cut to it; one that keeps no pixel (empty, or wholly outside) raises
    at open and names its file.
  - Boxes are painted largest first (by the area their corners give), so where two overlap the smaller one is
    on top; of two equal boxes the later one in the file. An overlapped pixel carries one value and the other
    box's claim to it is lost.
  - A JSON whose `instances` is empty is an all-background plane.
  - `has_mask`, `source`, `tile_size` and any other key are not read. `has_mask: true` says the exporter had a
    mask; the JSON holds none.
- **The labels are boxes, not masks.** The array says where a box was drawn, not where an object's outline is.
  Whether a binding may call that `semantic` or `instance` is a human's decision.
- **Access.** `plane`: a picture is decoded whole whatever the region, and the last plane built is kept, so the
  patches and c planes of one picture cost one fetch and one decoding. `z` is a stack of independent pictures in
  name order, not depth.
- **Voxel size:** `None`. The JSONs give none, and a JPEG's JFIF density and a PNG's pHYs are print sizes.

## Params, and how each is chosen

No param needs `harness describe`: each is chosen from this snippet's own errors, which a `harness smoke` of a
binding shows.

| param | how it is chosen |
|---|---|
| `annotations` | The pattern of the JSONs. Left out or matching nothing, the error lists the zip's folders as patterns with their file counts: `'dataset_final_export/annotations/*.json' (610), 'dataset_final_export/images/*.jpg' (180), 'dataset_final_export/images/*.png' (430), ...`. |
| `glob` | The pattern of the pictures, from the same list; one pattern over both extensions (`.../images/*`) where a folder holds JPEGs and PNGs. Patterns that do not pair up raise with the names left over on either side. |
| `size` | Leave it out: where the JSONs state more than one size, the error lists each size with its number of pictures and the first of them, the most frequent first (`[768, 768] has 500 (labelme_..._patch1_x7296_y768.png); [504, 504] has 103 (amfinder_..._myc_10.jpg); ...`). Bind one raw and its labels per size. A size whose pictures do not have it raises at open and says so. |
| `count` | The number of pictures of `size`, from the same error; open fails on another number, so a changed zip is noticed instead of shifting z. |
| `ids` | `semantic` for class ids, `instance` for per-picture instance numbers; left out for the pictures. |
| `class_name` | With `ids`, for one class per array. A name no JSON uses raises with the classes as `id 'name' (instances)`, for the array's size and for all matched JSONs: `1 'arbuscule' (1159), 2 'vesicle' (1048), 3 'hypha' (861)`. A class that the array's size does not use, but another size does, gives an all-background array. |

## What open and read cost

`open_array` reads the zip's directory, every matched JSON and the header of the array's first picture. The zip
is read through a 1 MiB buffer over `io.open`, so JSONs that lie together cost a few reads: in the example all
610 JSONs lie in the first 254 kB of the zip, and an open fetches 4 to 5 MB in 3 or 4 requests (the directory,
two blocks for the JSONs, one or two for the header). `read` fetches the plane's member (its compressed bytes, in the 1 MiB blocks `io` keeps)
and decodes it; `zipfile` checks its CRC. A zip that cannot be read by range (a deflated inner zip, a server
without Range) is staged whole with `io.fetch`.

## The example: zenodo-22293818-micoscan-amf-instance-seg

`DATASET MICOSCAN.zip` (7.07 GB, 1,222 deflated members): `dataset_final_export/images/` with 610 pictures (430
`.png`, 180 `.jpg`) and `dataset_final_export/annotations/` with 610 JSONs, each naming its picture.

- **500 pictures are 768x768 tiles** (`labelme_*_patch*_x*_y*.png`, `labelme_*_r*_c*.jpg|png`,
  `labelme_*_x*_y*.png`; 430 PNG and 70 JPEG, 470 MB together) and their JSONs state 768x768. These are the
  example's arrays: the pictures, the boxes as class ids (1 arbuscule, 2 vesicle, 3 hypha: 1,159, 1,048 and 861
  instances, 1 to 25 per picture, none empty) and, in the tests, as instance numbers and one class per array.
  All corners are whole numbers inside the picture (8 boxes end at column 768, 5 at row 768, none beyond), so
  they are read as edges. Boxes overlap in 286 pairs, 90 of them between two classes (in 42 pictures); in 32
  pairs one box lies wholly inside the other, which is painted first and stays visible around it.
- **110 pictures are whole mosaics** (`amfinder_*_myc_<n>.jpg` and `labelme_*_myc_<n>.jpg`, 55 each and of the
  same length pair by pair, 11 to 100 MB; `amfinder_CNN2_Keyence_Nbenth_myc_10.jpg` is 3204x9560, `..._myc_15.jpg`
  3403x10942, `..._myc_29.jpg` 4062x11810), **but their JSONs state 504x504** (103 of them)
  or a 504 frame cut at one side (`[379, 504]`, `[504, 296]`, ...: 7 of them), with boxes on a 126-pixel grid
  inside that frame (`tile_size: 126` in the AMFinder ones). The JSON describes a 4x4-tile window of the mosaic
  and does not say where in the mosaic it lies, so its boxes cannot be placed on the picture.
  `size: [504, 504]` therefore raises at open (`the picture is 3204x9560 (height x width) but its JSON
  (...) states 504x504`). The mosaics remain readable as pictures without labels through
  `jpeg-png-zip-sizes-glob-i565`, by their own sizes.

## Known limits

- One zip per array, and one JSON per picture in the layout above. A JSON with other keys raises and lists the
  keys it has.
- Pictures of one size per array; the sizes come from the JSONs, and only the first picture of an array is
  checked against its JSON at open. Another picture that differs raises when its plane is read.
- 8-bit pictures only, always presented as three channels.
- Overlapping boxes hide each other (smaller on top); `class_name` separates the classes, not the instances of
  one class.
- A `class_id` above 65535 or a JSON with more than 65535 instances raises (`uint16`).
