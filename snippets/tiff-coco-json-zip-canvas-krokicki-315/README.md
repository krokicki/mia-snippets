# tiff-coco-json-zip-canvas-krokicki-315

Reads a zip of ImageJ TIFF images in which **each annotated image has its own COCO file beside it**
(`Arabidopsis_Hpa/Arabidopsis_Hpa-001.tif` and `Arabidopsis_Hpa/Arabidopsis_Hpa-001.json`, one `images` entry
each), where the images of one zip differ in height and width and in their number of channels. One binding entry
is one array:

- **raw** (no `categories`): one file per z plane, the pages of a file as its channels, `zcyx`, stored values;
- **labels** (`categories: [haustorium]`): the polygons of those categories as instance ids on the same planes,
  `zyx`, uint16. Give the label the raw's urls and the raw's other params: both then hold the same files in the
  same order.

Only TIFFs that have a JSON with the same name (everything but the extension) are read, sorted by member name as
strings. A TIFF without a JSON is in no array: the files do not say whether it has no objects or was not
annotated.

It **reads the first IFD of every such TIFF and every JSON at open** (no pixel), so heights, widths, channel
counts and dtypes are known before any read, and what does not fit is an error at open that lists the choices.

## What it reads

- **URLs.** `<zip url>`: the zip is staged whole with `io.fetch` and read locally (63 MB is 8 requests), and
  `glob` may narrow the members. Or `<zip url>::<glob>`: each member is read through `io` on its own, which is
  one request per TIFF and per JSON (a deflated TIFF comes whole, at open). Prefer the plain zip url where the
  host limits requests: Zenodo answered most requests of the test runs with 429, about five answered a minute,
  and `harness fetch` asks for what the binding's urls name. In either form a pattern chooses a TIFF when the
  TIFF or its JSON matches, so `*.tif`, `*.json` and `*` choose the same files. Several urls are concatenated,
  zips in the order first named. macOS sidecars (`__MACOSX/`, `._x.tif`) are ignored.
- **TIFF.** An ImageJ TIFF of grey pages (ImageJ's description in the first IFD: `images`, `channels`, `slices`,
  `frames`), any dtype and byte order tifffile reads, pages compressed or not. The channels are the pages, in
  file order. A page with a colour table (ImageJ's LUT, photometric palette) is read as its stored values, which
  are the intensities; the table is display only. A TIFF without ImageJ's description, or an RGB page, raises
  naming the file.
- **Z stacks and time series.** A COCO polygon names no z plane and no time point, so the snippet cannot say
  which page a polygon was drawn on. A file with `slices` or `frames` above 1 raises at open with the list of
  such files; `stacks: skip` leaves them out. Nothing is projected.
- **COCO JSON.** One `images` entry whose `file_name` is the TIFF's name (compared without leading zeros in digit
  runs: the example's `Niben_NRC4-GFP_Ppalmivora-001.json` says `Niben_NRC4-GFP_Ppalmivora-1.tif`) and whose
  `height` and `width` are the TIFF's; anything else raises naming the file. A JSON without annotations may omit
  height and width (one of the example's does). `segmentation` is a list of rings of x, y pairs in pixels;
  `bbox` and `area` are not used; run-length masks and `iscrowd` annotations raise.
- **Label ids.** A pixel belongs to an annotation when its centre (column + 0.5, row + 0.5) is inside one of the
  annotation's rings, each closed and filled by the even-odd rule. Its value is the annotation's 1-based number
  among all annotations of its file (so the ids of two categories of one image do not collide); 0 elsewhere.
  Where annotations overlap, the one covering fewer pixels is on top, of equals the later in the file. Ids start
  again in every plane.
- **Array.** `access` is `plane`. Voxel size: `{y, x}` in nm from ImageJ's calibration (XResolution,
  YResolution and `unit` micron, um, nm or mm) when every file of the array states the same one, else `None`.
  z is a stack of independent images in name order, not depth.

## Choosing params

Every choice can be made from this snippet's own errors (`harness smoke` shows them); nothing else has to read
the files.

- Bind the zip with no params once. Where the files differ, open fails and states them, e.g. `the 30 TIFFs with
  a JSON are (height x width): 4 of 828x828 with 2 channels, uint8 (first Arabidopsis_Hpa/Arabidopsis_Hpa-005.tif);
  2 of 1180x1180 ...; 19 of 1240x1240 ...; 2 of 1656x1656 ...; 3 of 2484x2484 ...`, with the smallest canvas
  that holds them.
- `size: [H, W]`: one array per size, the files as they are. Right where a zip has few sizes.
- `canvas: [H, W]`: one array of all sizes; each file sits unchanged in the centre of its plane, at row
  `(H - h) // 2` and column `(W - w) // 2`, with 0 around it, and its polygons move by the same offset. **These
  are pixels the files do not hold.** Right where a zip has many sizes (the example's Nucleus.zip has 43 kinds
  of size and channel count among 114 files). The harness's content filter drops a crop that lies on the fill.
- `channels: N`: where the files differ in channel count (the error counts them: `10 with 2, 81 with 3, 23 with
  4 channels`), one array per count. What channel k shows may still differ between files; the snippet reads no
  channel names.
- `stacks: skip`: when the error asks for it.
- `categories`: the names in the JSON's `categories`. A name the file does not have raises with the names it
  has; categories that no file of the array has an annotation of raise with the number of annotations of each
  category, so an empty label array is not bound by accident.
- `glob`: only for a plain zip url whose zip holds more than the files of one array.

## Known limits

- Open costs the zip: staged whole for a plain zip url (kept in the dataset cache), every chosen TIFF whole for
  a `::<glob>` url with deflated members. Each array of a binding opens on its own and reads the headers again
  from the staged zip.
- A file is inflated and decoded whole when a region meets it, and its label plane is drawn whole; the last one
  is kept. A region on the fill reads nothing.
- Files with several z planes or time points cannot be bound, only left out. TIFFs without a JSON are not read.
- One COCO file per image only; no boxes, no key points, no run-length masks; no semantic (category id) form.
- At most 65535 annotations per image (uint16).
- Real data: big-endian uint8 ImageJ TIFFs of 2, 3 and 4 channels, deflated in plain zip urls on zenodo.org.
  `::<glob>` urls, stored members, uint16 and little-endian files, z stacks and time series, several rings and
  overlapping annotations, and the error paths were exercised on synthetic zips over a local range server only.

## Example

`examples/zenodo-17091805-hfinder-plant-oomycete-haustoria.yaml`: Zenodo record 17091805, the HFinder training
set, confocal images of infected leaf tissue. It binds `Arabidopsis_Hpa.zip` (63,065,800 bytes, 30 TIFFs, 30
JSONs) as five raws by `size` (19 files of 1240 x 1240, 4 of 828, 2 of 1180, 2 of 1656, 3 of 2484; all 2
channels, uint8) with a haustorium label each. Raw 0, z 0 is the record's sample `Arabidopsis_Hpa-001.tif` (2 x
1240 x 1240, values 2 to 255) with its 16 haustorium polygons as ids 1 to 16.

Tested from `zenodo.org`:

- All 30 files of the binding, and the 69 files of 680 and 1360 pixels of `Niben_NRC4-GFP_Ppalmivora.zip` (4
  channels, palette pages), were compared with a separate decoding of the same members (`zipfile` and
  `tifffile.imread`) and a separate point-in-polygon test of every annotation: 0 differing pixels in raws and
  labels; all 848 annotations present as ids; pixel count over the COCO `area` between 0.98 and 1.02. With
  `canvas: [2484, 2484]` the 30 Arabidopsis files read the same pixels at the stated offset and 0 around them.
  In the 19 files of raw 0 channel 0 averages 92 inside the polygons and 42 outside.
- `harness smoke` passes (5 warnings: label dtype uint16 is not the record's `unknown`); `harness crop --n 4`
  (seed 1) made 4 of 4 crops (0 draws rejected for content, 0 as unlabelled, 2 for overlap).
- All six zips open (390 TIFFs with a JSON; none of them is a z stack or time series, which occur only among
  the 152 TIFFs without a JSON). By channel count, with `canvas`: Arabidopsis_Hpa 30 files of 2 channels (529
  haustorium annotations); Niben-infection_Ppalmivora 1 of 2, 76 of 3 and 2 of 4 channels (496 haustorium, 2
  chloroplast), up to 4424 x 4424; Niben_NRC4-GFP_Ppalmivora 93 of 4 (469 haustorium), 11 sizes; Nucleus 10 of
  2, 81 of 3 and 23 of 4 (237 nucleus, 5 chloroplast); Plant-sample 1 of 3 (1 nucleus); Ppalmivora 72 of 3 (689
  haustorium) and 1 of 2 whose JSON has no annotations. No file has a hypha annotation.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
