# jpeg-zip-coco-polygons-size-krokicki-522

Reads **JPEG pictures of a few different sizes**, members of one zip, together with the **polygon
segmentations** that one **MS COCO JSON in the same zip** holds for them: the pictures of one size as one array,
one picture per z plane with red, green and blue as the c axis (`zcyx`, `uint8`), and, with `params.polygons`,
each picture's polygons filled on the same plane (`zyx`). Written for BM-Cells49 (figshare 33238200): 2,466 bone
marrow smear fields in `images/P0001..P0487/`, 1,093 of 1216x1824 and 1,373 of 1824x2736 (height x width) mixed
inside the patient folders with no rule in the names, and one `annotation.json` (302 MB) with 27,587 polygons.

**Nothing is padded, cropped or resampled.** An array has one shape, so `params.size` chooses the pictures of
one size among the ones the glob matches, and a set of two sizes is two raws and two labels. The other COCO
polygon readers (`coco-json-polygons`, `coco-url-polygons-krokicki-30`) need one size per array and take the
pictures as urls or as a glob, which cannot separate sizes that the names do not tell apart; the canvas readers
(`jpeg-zip-canvas-glob`, `jpeg-zip-canvas-coco-boxes-krokicki-367`) would put the small pictures on planes that
are 56% fill here.

## What is read

- **URL.** One url, the zip, as a plain `<zip url>`. The pictures' pattern and the JSON's name are params and
  not `::` parts of the url, so that the url is one download for `harness fetch` and `stage`.
- **`glob`** picks the JPEGs: an `fnmatch` pattern over the zip's member names (`*` also crosses `/`), sorted by
  name as strings (`P0001_1`, `P0001_2`, ..., and `P0024_1`, `P0024_12`, `P0024_14`, `P0024_2`). Anchor it at the
  pictures' folder. **Without `glob`, or with one that matches nothing, open raises and lists the zip's
  folders** with the number of files of each extension under them and a pattern for each.
- **`coco`** names the zip member that holds the COCO JSON. **Without it, or with a name the zip does not hold,
  open raises and lists the zip's `.json` members** with their sizes. The document needs `images` and
  `annotations` lists; `categories` is needed for `polygons: semantic` only.
- **Which entry is a picture's.** The `images[]` entry whose `file_name` is the member's name or the end of its
  path: `P0359_1.jpg` and `P0359/P0359_1.jpg` both name the member `images/P0359/P0359_1.jpg`. Every file the
  glob matches needs exactly one entry; a file without one raises at open, naming the files. Entries of files
  the glob does not match are ignored, and so are their annotations. Two entries of one `file_name`, one entry
  for two matched files, and one `id` for two matched files raise.
- **Sizes come from the COCO file.** A picture's height and width are its entry's `height` and `width`, so open
  reads the zip's directory and the JSON and **no picture**. When `read` decodes a picture it compares the JPEG's
  size with the entry's and raises when they differ, naming both.
- **`size: [height, width]`.** Only the matched files whose entry states exactly this size are in the array, in
  name order. **Without `size`, when the files differ in size, open raises with what the COCO file states**:
  each size, its number of files and its first file, e.g. `... have 2 sizes by their images[] entries, [height,
  width]: [1824, 2736] 1373 files (the first: images/P0001/P0001_5.jpg), [1216, 1824] 1093 files (the first:
  images/P0001/P0001_1.jpg)`. A size that no file has raises with the same list. Files of one size need no
  `size`.
- **The pictures and their polygons hold the same files.** Both forms choose their planes from the same glob,
  COCO file and size, so plane k of the label is the picture on plane k of the raw whose params are the same.
- **Pictures (no `polygons`).** `zcyx`, c = 0, 1, 2 for red, green, blue, `uint8`. Baseline or progressive JPEG
  as `imagecodecs.jpeg_decode` returns it (YCbCr converted to RGB by libjpeg). A one-component (grey) JPEG is
  given as R = G = B. A four-sample or 12-bit JPEG raises, and so does a matched file that does not start as a
  JPEG (`FF D8 FF`), at read.
- **Polygons (`polygons: instance` or `semantic`).** `zyx`. Of an annotation only `image_id`, `segmentation`
  and, for `semantic`, `category_id` are read; `bbox`, `area` and `iscrowd` are not.
  - `segmentation` is a list of rings `[x0, y0, x1, y1, ...]`; an annotation is the union of its rings, each
    closed and filled by the even-odd rule. See *Where a ring's points are* for which pixels that is.
  - **`instance`** (`uint16`): each annotation holds its 1-based number among its picture's annotations, in
    `annotations[]` order (not the annotation's `id`, which runs over all pictures). Numbers start again at 1 on
    every plane.
  - **`semantic`** (`uint8`, or `uint16` when `categories[]` has an id above 255): each annotation holds its
    `category_id`, the file's own id, not renumbered. An annotation whose `category_id` is not a positive
    whole-number `id` of `categories[]` raises and lists the categories.
  - **Overlap.** Where annotations overlap, the one covering fewer pixels is on top, of two equal ones the later
    in `annotations[]`. An annotation lying wholly under smaller ones has no pixel.
  - **0** is everything else, and the whole plane of **a picture without annotations**, which is not an error.
  - A ring reaching over the picture's edge is cut there.
- **What raises at open** for an annotation of a picture in the array, naming the annotation: a run-length (RLE)
  `segmentation`; no polygon at all (a box-only annotation); a ring that is not an even number of 6 or more
  finite numbers; an annotation wholly outside its picture. Annotations of pictures that are not in the array
  are not looked at.
- **Voxel size:** `None`. COCO states none and a JPEG's JFIF density is a print size.
- **Access:** `plane` for both forms. A picture is decoded whole whatever the region and the last one is kept,
  so its three c planes cost one decode. A label plane is drawn whole and costs no bytes after open.
- **Bytes.** A zip that `io.open` can read by range is read that way: its directory and the JSON member at open
  (deflated members are inflated and CRC-checked by `zipfile`), each picture's bytes when `read` asks, in `io`'s
  1 MiB blocks. When the server ignores Range the whole zip is staged with `io.fetch` at open.

## Where a ring's points are

This snippet reads a ring's numbers as **pixel positions**: x is a column and y a row, as numpy indexes them,
and **a pixel (row y, column x) belongs to an annotation when the point (x, y) lies inside one of its rings or
on it**. That is the convention of an outline traced from a mask (`cv2.findContours`): its points are the
mask's own border pixels, so filling the ring with its border gives the mask back.

BM-Cells49's file is written that way, and says so in three ways, each true of all 27,587 annotations: every
coordinate is a whole number; none is negative or reaches `width` or `height`, while 1,073 annotations reach
`width - 1` or `height - 1`; and `bbox` is `[min x, min y, max x - min x + 1, max y - min y + 1]` of the ring,
the box of the pixels and not of an outline around them. Every edge of every ring is horizontal, vertical or
diagonal, as a traced chain of pixels is.

`coco-json-polygons` and `coco-url-polygons-krokicki-30` use the other convention, in which x and y are
positions on the picture as a continuous plane and a pixel belongs when its centre (x + 0.5, y + 0.5) is
inside. On this file that rule loses the last row and the last column of every cell (a ring around the pixels
10..19 fills 9x9 of them instead of 10x10). On a file drawn in continuous coordinates (fractional numbers,
`bbox` width = max x - min x), this snippet's rule is the wrong one: by half a pixel, and one row and column too
many. `bbox` tells the two apart; nothing else in a COCO file does.

## Choosing params

Nothing here needs `harness describe`: the snippet's own errors say what the zip and the COCO file offer. Each
step is one `harness smoke`, and none of them reads a picture until the last.

1. The zip's url with no params: the error lists the zip's folders and the files under them. Choose `glob`.
2. With `glob`: the error lists the zip's `.json` members. Choose `coco`.
3. With `glob` and `coco`: when the files differ in size the error lists each size with its number of files.
   Bind one raw per size with that `size`.
4. The same params with `polygons` are a raw's labels (`pairs_with` it). The harness checks that the two shapes
   agree, which fails when their sizes differ.
5. `polygons`: `instance` when each annotation is one object, `semantic` for the class of each pixel. A binding
   may give both.

## Known limits

- One array per size. It fits a set with a few sizes; one where nearly every picture has its own needs a canvas
  reader. A picture's place among the planes depends on the size chosen, so planes of the two arrays of one
  folder do not follow each other as the files do.
- The ring convention above. Polygons only: no RLE masks, no boxes, no keypoints.
- A picture's size is checked against the COCO file when it is read, not at open; the label array never opens a
  picture.
- An EXIF orientation is not applied: pixels are as stored. JPEG is lossy: values carry compression noise.
- The COCO member is read and parsed with `json.loads` at every open, once per array of the binding. For the
  302 MB example that is 25 MB of the zip (fetched once per job), and `harness smoke` of its four arrays took
  16 s and a peak of 1.2 GB of memory; after open a label array holds its pictures' ring points only (8 bytes a number). A much larger COCO file needs a reader that
  parses element by element, as `coco-url-polygons-krokicki-30` does.
- One COCO file per array. Each picture is decoded whole, each label plane is drawn whole through arrays as long
  as the summed pixel count of its annotations, and reading a z range stacks that many regions in memory.
- Tested on real data with baseline three-component JPEGs in a plain zip URL with deflated members, and
  one-ring annotations of whole-number points. Rings with fractional points, several rings per annotation,
  rings over the edge, grey JPEGs, category ids above 255, string ids, `file_name` with a folder and a server
  without Range were exercised on synthetic zips only.

## Example

`examples/figshare-33238200-bm-cells49-bone-marrow-instances.yaml`: BM-Cells49, `BMCELLS49.zip` (586 MB) with
`annotation.json` (2,466 images, 27,587 annotations of one ring each with 46 to 3,292 points, 49 categories
with ids 1 to 49) and the JPEGs under `images/P<NNNN>/`.

- raw 0: the 1,093 pictures of 1216x1824, `(1093, 3, 1216, 1824)`; plane 0 is `images/P0001/P0001_1.jpg`.
- raw 1: the 1,373 pictures of 1824x2736, `(1373, 3, 1824, 2736)`; plane 0 is `images/P0001/P0001_5.jpg`.
- Each raw has its cells as `instance` labels (`uint16`), all 49 categories together.

What was tested:

- **Every picture against a separate decoding.** The whole zip was downloaded (585,982,169 bytes) and all 2,466
  JPEGs decoded on their own: each is three-component 8-bit and has exactly the height and width its `images[]`
  entry states, and none carries EXIF. All 1,093 + 1,373 planes of the two raws were then read through the
  snippet and compared with that decoding, with no difference; every JPEG is on exactly one plane.
- **Every label plane.** All 2,466 planes were drawn, as `instance` and as `semantic`: they hold 10,667 and
  16,920 annotations, together the file's 27,587; every point of every ring is a labelled pixel; no pixel of an
  annotation lies outside its `bbox`; the semantic plane is the instance plane with each number replaced by
  its annotation's `category_id`; and every annotation keeps pixels (none is hidden under others). 2 and 3
  planes have no annotation (`P0065_7`, `P0078_6`, `P0144_8`, `P0334_7`, `P0444_3`). Labels cover 9.7% and 12.6%
  of the pixels: the annotated cells are the nucleated ones, the erythrocytes around them have no polygon.
- **The drawing against a separately written rule.** 16 whole planes (8 of each size) equal planes
  filled point by point in whole-number arithmetic (inside by ray crossing, or on an edge), overlaps
  included; so do 1,500 random synthetic planes with whole-number and fractional points, several rings per
  annotation and rings over the edge.
- **The polygons on the pixels.** Outlines of the labels drawn over `images/P0001/P0001_1.jpg` (1216x1824) and
  `images/P0001/P0001_5.jpg` (1824x2736) follow the borders of the stained cells.
- **From figshare through the harness's `io`:** `harness smoke` (ok, the shapes above; opening the four arrays
  and reading one patch of each cost 28.1 MB, 16 s and a peak of 1.2 GB), the smoke runs that choose the params
  (no params, `glob`, `glob` and `coco`; 0.9 MB, 0.9 MB and 26 MB), and `harness crop --n 4` with `harness
  preview` (4 crops, none rejected). `harness verify` then reported `crop.json has no licence` for each crop and
  nothing else: the record block the issue gives has no licence field.
- **Synthetic zips** cover the rest: regions with steps and negative indices, every error and its list, grey
  JPEGs, rings over the edge, overlap order, several rings per annotation, category ids above 255, string ids,
  `file_name` with a folder, a JPEG whose size is not its entry's, a member that is not a JPEG, files of one
  size without `size`, and a server without Range.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
