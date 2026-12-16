# png-zip-canvas-coco-boxes-krokicki-532

Reads a set of **PNG pictures that differ in height and width**, members of a zip, together with the **bounding
boxes** that the **MS COCO JSON files beside them** hold, one per folder of pictures, as arrays of one shape: one
picture per z plane with red, green and blue as the c axis (`zcyx`, `uint8`), and, with `params.boxes`, each
picture's `bbox` annotations as filled boxes on the same plane (`zyx`). Written for Zenodo 18420874: 1,972 RGBA
smear pictures of 95 sizes in 32 folders `bacteria/<taxon>/images/`, each folder with a Label Studio export
`bacteria/<taxon>/result.json` (14,615 boxes, `segmentation` empty).

It differs from `jpeg-zip-canvas-coco-boxes-krokicki-367`, which it follows, in four ways:

- the pictures are **PNG**, and it says what becomes of their **alpha** sample (`params.alpha`);
- there are **several COCO files**, and a picture's is the one in the nearest folder above it;
- an `images[]` entry is a picture's when its `file_name` **ends in the picture's file name after the last `/`
  or `\`**: Label Studio writes its own upload path there
  (`..\..\label-studio\label-studio\media\upload\15\67d3979d-01.png` for the member
  `bacteria/Escherichia coli/images/67d3979d-01.png`), which no member name ends with;
- semantic values come from a **list of category names** (`params.classes`), not from `category_id`, so a file
  whose categories start at id 0 (Label Studio's do) loses no class to the background value 0, and one array can
  hold the boxes of one family of classes only.

**This snippet adds pixels the files do not hold.** An array has one shape, so every plane is a canvas of
`params.canvas` (height, width). A picture's pixels sit unchanged in the centre of its plane, its boxes are moved
by the same offset, and the rest of the plane is 0. See *What the fill means*.

## What is read

- **URLs.** The pictures and the COCO files, each as a file or as a glob (`io.expand`: `fnmatch` over a zip's
  member names, `*` also crosses `/`), in any order: files ending `.png` are pictures, files ending `.json` are
  COCO files, anything else raises. Give every array of a binding (the pictures and each box array) the same
  urls. Example:
  `<zip url>::bacteria/*/images/*.png` and `<zip url>::bacteria/*/result.json`.
  **A glob that matches nothing, or urls without pictures or without COCO files, raise and list the zip's
  folders** with the number of files of each extension in them, and its `.json` members.
- **Planes.** Every picture is one z plane, in the order of the member urls as strings
  (`.../Acinetobacter baumannii/images/02433eae-51.png` first), less the ones `leave_out_larger` or
  `larger_than` leave out.
- **Which COCO file is a picture's.** The `.json` of the urls in the nearest folder above the picture: of the
  COCO files whose folder holds the picture's folder (or is it), the deepest. For
  `bacteria/Escherichia coli/images/x.png` that is `bacteria/Escherichia coli/result.json`. One COCO file at
  the top of the zip serves every picture below it. A picture with no COCO file above it raises.
- **Which entry is a picture's.** The `images[]` entry of that file whose `file_name`, cut at its last `/` or
  `\`, is the picture's file name. The folders in `file_name` are not compared. Every picture needs exactly one
  entry: a picture without one raises at open, naming the pictures and showing the file's `file_name` values;
  two entries for one picture raise; one `id` for two pictures of a file raises. Entries of files that are not
  among the pictures are ignored, and so are their annotations.
- **Sizes come from the COCO files.** A picture's height and width are its entry's `height` and `width`, so
  open reads the COCO files and **no picture**, and still knows every plane's place. When `read` fetches a
  picture it compares the PNG header's size with the entry's and raises when they differ, naming both: the
  boxes are stated on the entry's grid.
- **`canvas: [height, width]`.** The shape of every plane. A picture of `h x w` occupies rows
  `(height - h) // 2` to `+ h` and columns `(width - w) // 2` to `+ w`; every other pixel is 0. **Without
  `canvas`, open raises with what the COCO files state**: the number of pictures, the range of heights and
  widths, the three commonest sizes with their counts, the three largest pictures, the canvas that holds them
  all with the share of it that would be fill, and what a canvas of the commonest size would hold, e.g.
  `... the canvas that holds them all is [1532, 1532], and 47.0% of that array would be fill; a canvas of the
  commonest size [1225, 1225] holds 1939 of them with 18.1% fill, and the other 33 are larger`. A canvas
  smaller than a picture raises at open with the same account, unless `leave_out_larger` is true; nothing is
  ever cropped.
- **`leave_out_larger: true`** leaves the pictures that are higher or wider than `canvas` out of the array, and
  **`larger_than: [height, width]`** keeps only the pictures higher than that height or wider than that width.
  Together they split a set in two arrays without naming a file: `{canvas: [1225, 1225], leave_out_larger:
  true}` and `{canvas: [1532, 1532], larger_than: [1225, 1225]}` hold every picture once. A choice that leaves
  no picture raises.
- **Pictures (no `boxes`).** `zcyx`, c = 0, 1, 2 for red, green, blue, `uint8`. 8-bit RGBA, RGB, grey and
  grey-with-alpha PNGs as `imagecodecs.png_decode` returns them; a grey PNG is given as R = G = B. A palette PNG,
  a 16-bit PNG and a file that does not start as a PNG raise at read.
- **Alpha (`alpha`).** The colour samples are always given as the file stores them; alpha is never multiplied
  in and nothing is blended against a background.
  - left out: c = R, G, B. A PNG whose alpha is 255 everywhere reads so. **A PNG whose alpha is not 255
    everywhere raises when it is read**, stating the share of its pixels with alpha 0, 1 to 254 and 255, and
    whether the colour samples are 0 wherever alpha is 0, so that the binding chooses one of the two below with
    a reason.
  - `drop`: c = R, G, B, and alpha is left out whatever it holds.
  - `channel`: c = R, G, B, A. A PNG without alpha gets 255, and the fill around a picture is 0 in A as in the
    colours (fully transparent).
- **Boxes (`boxes: instance` or `semantic`).** `zyx`. Only an annotation's `image_id`, `bbox` and, with
  `classes`, `category_id` are read; `segmentation`, `area`, `iscrowd` and `ignore` are not.
  - **`bbox` is COCO's own `[x, y, width, height]`**, in pixels of the picture, x to the right and y down from
    its top left corner, where pixel (row r, column c) covers `[c, c + 1) x [r, r + 1)`.
  - **A pixel belongs to a box when its centre lies in it**: columns `ceil(x - 0.5)` to
    `ceil(x + width - 0.5)` (exclusive), rows likewise. Label Studio's boxes are fractions of a pixel (it keeps
    them as percentages of the picture), and this rounds each edge to the nearest pixel boundary. A box so thin
    that it holds no pixel centre keeps the one pixel under its middle.
  - A box reaching over the picture's edge is cut to the picture. A box that lies wholly outside it, a `bbox`
    that is not four finite numbers, and a width or height that is not positive raise at open, naming the
    annotation.
  - **`classes`** is a list of category names (`categories[].name`). The array holds the boxes of those
    categories and no others, each file's `category_id` being looked up in its own `categories[]`: the files
    need not number their categories alike, and an id of 0 is a category like any other. With `classes`, an
    annotation whose `category_id` is not an id of its file's `categories[]` raises. A name that no file has
    raises and **lists the names the files offer, with their ids and their number of boxes** on the array's
    pictures (`'Bacillus' (id 0; boxes: 6,677), ...`); `semantic` without `classes` raises the same list.
  - **`semantic`** (`uint8`; `uint16` for more than 255 names): each box holds the 1-based place of its
    category's name in `classes`. The values are the binding's, not the file's ids: with
    `classes: [Gram-negative, Gram-positive]` they are 1 and 2 where the files say 5 and 6.
  - **`instance`** (`uint32`): each box holds its 1-based number among its picture's boxes, in `annotations[]`
    order (not the annotation's `id`). With `classes`, only the boxes of those categories are numbered. Numbers
    start again at 1 on every plane.
  - **Overlap.** Boxes are painted largest first (by `width * height` as stated), so where two overlap the
    smaller one is on top; among boxes of one area the later one in `annotations[]` is on top.
  - **0** is everything else: the picture outside its boxes, the plane around the picture, and the whole plane
    of a picture without boxes (or without boxes of `classes`), which is not an error.
- **Voxel size:** `None`. COCO states none.
- **Access:** `plane` for both forms. A picture is fetched and decoded whole whatever the region (the last one
  decoded is kept, so its c planes cost one decode); `read` then builds only the region it is asked for, never a
  whole canvas for a box. Boxes cost no bytes after open and are painted for the asked region only.
- **Bytes.** Open reads the zip's directory and every COCO file of the urls (a deflated member is one request
  for its compressed bytes, checked against the zip's CRC; a stored one is read by range). `read` takes each
  picture the same way when it is asked for it. When the server ignores Range, the whole zip is staged with
  `io.fetch` at open and the members are read from that.

## What the fill means

- The 0 around a picture is not data, and it cannot be told from data by its value. The picture's extent can be
  recomputed from its `images[]` height and width and the canvas.
- The harness draws crops anywhere on the canvas, so a crop near a plane's edge shows part of a picture with
  black beside it. A crop that holds no picture pixel is constant and the harness's content filter drops it.
- In a label array the fill is 0 like background. Around the picture it means "no picture", not "no object".
- Keep the canvas tight, and split a set whose sizes differ much with `leave_out_larger` and `larger_than`. In
  the example one array of all 1,972 pictures would be 47.0% fill; two arrays are 18.1% and 9.8%.
- The planes are independent pictures. z is the order of the member urls, and position on the canvas means
  nothing.

## Choosing params

Nothing here needs `harness describe`: the snippet's own errors say what the zip and the COCO files offer. Each
step is one `harness smoke`.

1. Urls that match nothing (or no `.json`): the error lists the zip's folders and the files in them. Choose the
   two globs.
2. With the urls and no params: the error states the sizes, the commonest and the largest, the canvas and its
   fill. Choose `canvas`; when a few pictures are much larger, give the canvas of the rest with
   `leave_out_larger: true` and bind the larger ones as a second array with `larger_than`.
3. That array is the pictures. Smoke reads one of them: if its alpha is not 255 everywhere the error says what
   alpha holds; choose `alpha`.
4. The same urls, `canvas`, `leave_out_larger` and `larger_than` with `boxes` are the labels (`pairs_with` the
   pictures; no `alpha`). `boxes: semantic` without `classes` lists the category names with their box counts.
   Choose `classes`; classes that describe different things (here the shape of the cells and their Gram stain)
   go into different arrays, since one pixel holds one value.

## Known limits

- The fill, above.
- **The labels are boxes, not masks**: the rectangle someone drew, not an outline. Whether a binding may call
  that `instance` or `semantic` is a human's decision (see the example binding's `reasons`).
- Only `bbox` is read. Polygons and RLE masks in `segmentation` are ignored.
- `bbox` is taken as `[x, y, width, height]`. A file that writes corners there reads as boxes that are too
  large; nothing in the file says which it is, so check it on the pixels.
- A box lying wholly under smaller ones leaves no pixel, so its instance number is unused on that plane, and
  where boxes overlap much (they do in the example) a semantic plane shows the smallest box at each pixel.
- A picture's size is checked against the COCO file when it is read, not at open; the label array, which never
  opens a picture, does not notice a PNG of another size by itself (the harness reads the raw first).
- Alpha is looked at only without `params.alpha`, and only in the pictures that are read. `drop` and `channel`
  never raise over it.
- An `eXIf` orientation is not applied: pixels are as stored. Gamma and colour profile chunks are not applied.
- File names are matched as written; two pictures of one folder cannot share a file name, and a `file_name`
  whose last step is not the picture's file name (another extension, a prefix) is not matched.
- Every COCO file of the urls is fetched and parsed at every open (once per array of the binding; `io` keeps
  the files, so only the first open of a job costs bytes).
- Each picture is decoded whole, and reading a z range stacks that many regions in memory.
- A plain url whose path does not end in `.png` or `.json` (a `?download=1` after it) is refused.

## Example

`examples/zenodo-18420874-bacteria-gram-morphology-boxes.yaml`: Zenodo 18420874, brightfield smear pictures of 32
bacterial taxa in one 3.4 GB zip, `bacteria/<taxon>/images/*.png` (1,972 RGBA PNGs, all members deflated) and
`bacteria/<taxon>/result.json` (32 Label Studio COCO exports with the same 11 categories, ids 0 to 10; 14,615
boxes; every picture has 2 to 38).

- raw 0: the 1,939 pictures of up to 1225x1225 on a canvas of `[1225, 1225]`: `(1939, 3, 1225, 1225)`.
- raw 1: the 33 larger pictures (1238x1238 to 1532x1532) on `[1532, 1532]`: `(33, 3, 1532, 1532)`.
- Each raw has three label arrays: the nine morphology classes as `semantic` (values 1 to 9), the two Gram
  classes as `semantic` (1, 2), and the morphology boxes as `instance`.
- `alpha: drop`: alpha is the mask of the round field of view, see the binding's `reasons`.

What was tested:

- **Every label plane against a separate painting.** The 32 COCO files were read from the zip on their own and
  the boxes painted by a separately written rule (masks from pixel centres, the entry found by the file name
  after the last backslash, the class by its name). All 11,832 planes of the six label arrays (1,939 and 33
  planes, three arrays each) were read through the snippet and compared whole, and a 256x256 region of every
  40th plane: no difference. 11,881 morphology boxes and 2,734 Gram boxes; no box is hidden under others.
- **The files against each other.** In all 32 folders the `images[]` entries (by the last step of `file_name`)
  and the folder's PNG members are the same set of names, 1,972 in all, none in two folders. All pictures are
  square by their entries, in 95 sizes. In all 14,615 annotations `area` is `bbox[2] * bbox[3]`, width and
  height are positive, no box leaves its picture, `segmentation` is `[]` and `iscrowd` and `ignore` are 0.
- **Pictures against a separate decoding.** 15 pictures spread over the two raws (12 and 3, from 14 folders)
  were read through the snippet, whole and as a stepped region, and compared with the member's bytes decoded on
  their own: each is 8-bit RGBA of exactly the size its entry states, and the plane holds its R, G, B at rows
  `(H - h) // 2`, columns `(W - w) // 2` and 0 elsewhere, with no difference. Their alpha is 255 on a centred
  disc, 0 outside it (21.3% of the pixels) with R = G = B = 0 there, and 1 to 254 on a rim one pixel wide; the
  two pictures the match agent probed are the same. Their `eXIf` chunks carry no orientation. The other 1,955
  pictures were not decoded.
- **The boxes on the pixels.** The boxes of one picture (`Listeria monocytogenes/images/8cc84adf-03.png`,
  1025x1025) were drawn over its plane as read: the picture's round field lies in the centre of the canvas, the
  five morphology boxes frame bands of cells inside it and the Gram box spans the stained part of the field.
  One picture only; that `bbox` is `[x, y, width, height]` rests on `area` and on no box leaving its picture.
- **From zenodo.org through the harness's `io`:** `harness smoke` (ok, the shapes above; opening all eight
  arrays and reading one patch cost 2.1 MB, the 32 COCO files being 0.67 MB deflated), the snippet's errors
  that choose the params, raised on the real files (no params, `larger_than` alone, a canvas that is too small,
  `semantic` without `classes`, no `alpha`, urls without `.json`), and `harness crop --n 4` with `harness
  verify` and `harness preview` (4 crops written; verify passes all four once the record names a licence, and
  reports `crop.json has no licence` with the issue's record excerpt, which has none).
  Zenodo answers each request slowly: the first open of a job took about two minutes for the 32 COCO files.
- **Synthetic zips over the harness's range server** cover the rest: RGB, grey and grey-with-alpha PNGs,
  `alpha: channel`, stored members, COCO files that number their categories differently, a file name that
  occurs in two folders, boxes over the edge, thin boxes, overlap order, regions with steps and negative
  indices, an empty z range, the split by size, every error and its list, a PNG whose size is not its entry's,
  and a server without Range.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
