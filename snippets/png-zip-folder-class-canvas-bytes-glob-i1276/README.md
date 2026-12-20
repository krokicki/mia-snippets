# png-zip-folder-class-canvas-bytes-glob-i1276

**A label only.** The class of each picture of a zip of class folders, as a label on the canvas planes of
`png-rgba-palette-zip-canvas-glob-i1041`: one z plane per PNG, holding the id of the picture's folder on the
pixels the picture occupies in the centre of its plane and 0 on the fill around them (`zyx`, `uint8`).

It was written for Zenodo 24691935: RGBA crops of lung cancer organoids, 27 to 972 pixels high and 23 to 1055
wide, whose only annotation is the folder a crop lies in (`lung_cancer_data/<split>/<subtype>/*.png`,
`livedead_data/<split>/<subtype>/<Live|Dead>/*.png`). `png-rgba-palette-zip-canvas-glob-i1041` is the raw reader
that takes such files and divides one glob into arrays with tight canvases by the length of the files
(`min_bytes`, `max_bytes`). The folder-class label that centres pictures the same way,
`csv-folder-class-png-zip-canvas-glob-i1095`, divides a glob only by height and width (`skip_larger`,
`skip_fitting`), so the two pair only on one canvas for all files, which for these crops is 99% fill. This snippet
is the label for i1041's arrays.

## What it presents

Bound with **the urls, `glob`, `min_bytes`, `max_bytes`, `canvas` and `count` of its raw**, the array has the
raw's planes:

- **The same files in the same order.** Each URL names one zip (a plain `<zip url>`, or
  `<outer zip url>::<inner zip member>`); several are concatenated in binding order; a zip named twice raises, and
  so does a URL whose member part is a pattern. `glob` is an `fnmatch` pattern over the member names of each zip
  (`*` also crosses `/`, letters match in their own case only), folder entries left out, matches sorted by name
  as strings within a zip (`2_101.png` before `2_8.png`). Then `min_bytes <= length < max_bytes` keeps files by the
  length of the PNG file in bytes as the zip's directory gives it, and `count` must be the number kept.
- **The same place.** Every plane is `canvas` (height, width). A picture of `h x w` occupies rows
  `(height - h) // 2` to `+ h` and columns `(width - w) // 2` to `+ w`; the label holds the picture's class id on
  that rectangle and 0 on the rest of the plane. The fill is no picture, so it has no class.
- **The class** is the name of a folder above the picture, mapped to an id by `classes`. `folder` says which:
  1 (the default) is the folder that holds the picture, 2 the folder that holds that one, and so on. For
  `livedead_data/train/Lung adenocarcinoma/Dead/a.png`: folder 1 is `Dead`, folder 2 `Lung adenocarcinoma`,
  folder 3 `train`. Where a deposit nests two classes, bind one label per level on the same raw.
- **Axes** `zyx`; z is there for one picture too, and is a stack of independent pictures, not depth. **dtype**
  `uint8`. **Voxel size** `None`, as the raw's.

The label says which class a picture is, not where the object is in it: every pixel of a picture has the
picture's id, whatever its colour or alpha. The raw's `transparent` and `fill` have no counterpart here.

## What open reads, and what a read costs

`open_array` reads each zip's directory and no file, as the raw's snippet does: the planes, their order and
their classes are all in the member names and lengths. From a job that has opened the raw it costs no request.

`read` needs the height and width of the pictures of the planes it is asked for. It takes them from the PNG
header of each file: the member's local header and the first bytes of its data, inflated as far as the header.
By range that is the 1 MiB block of the zip in which the member starts, the block the raw's read of the same
plane takes first, so a label read after its raw's costs nothing more. No pixel is decoded. A size is kept once
read. The headers of several planes of one zip (a z range) are read together, those within 1 MiB of each other
in one request. `access` is `plane`: a read costs its planes' headers whatever the y/x region.

As in the raw's snippet, nothing about a file is checked at open: a picture taller or wider than the canvas
raises when its plane is read, naming its size, and so does a member that is not a PNG. Bit depth and colour type
are the raw's to judge.

Only a binding **without `canvas`** measures: it reads the PNG header of every file of the array and fails with
what a canvas is chosen from, the numbers the raw's snippet states for the same params.

## Choosing params

No param needs anything but this snippet's own errors (and the raw's binding).

- `glob`, `min_bytes`, `max_bytes`, `canvas`, `count`: the raw's. To choose them from this snippet alone: leave
  `glob` out and the error lists the zip's folders with the number of files of each extension and a first file;
  leave `canvas` out and the error starts with the answer:

  ```
  params.canvas is missing: [height, width] of every plane, the canvas the paired raw
  (png-rgba-palette-zip-canvas-glob-i1041) is bound with. canvas: [972, 1055] is the smallest that holds the 1956
  files that params.glob 'lung_cancer_data/*/*/*.png' matches, and 99% of such an array would be fill; heights 27
  to 972 (half up to 74, 90% up to 154, 99% up to 346), widths 23 to 1055 (half up to 73, 90% up to 162, 99% up
  to 380); the tallest is 'lung_cancer_data/test/Lung adenocarcinoma/2_184.png' (972x1055), the widest ... By
  length: 781 to under 1562 bytes: 57 files, canvas [46, 48], 41% fill; 1562 to under 3124 bytes: 576 files,
  canvas [71, 71], 50% fill; ...
  ```

  Where the fill of one canvas is high, the raw is bound as a chain of arrays, one per length class (the first
  with `max_bytes` only, the last with `min_bytes` only), and each gets its own label with the same numbers.
- `classes`: leave it out. The error lists the names of the folders above the files that the glob matches, level
  by level, with the number of files of each (and, in an array divided by length, how many of them it holds):

  ```
  params.classes is needed: ... The 3103 files that params.glob matches lie in, with the number of files of each
  name: folder 1 (the folder that holds a picture): 'Dead' (x1487), 'Live' (x1616); folder 2 (the folder that
  holds folder 1): 'Lung adenocarcinoma' (x1639), 'lung squamous cell carcinomas' (x1464); folder 3 (the folder
  that holds folder 2): 'test' (x467), 'train' (x2176), 'val' (x460); folder 4 (the folder that holds folder 3):
  'livedead_data' (x3103)
  ```

  The mapping must name every name of the chosen level among the files the glob matches, also one that only the
  files of another length class have: the arrays that divide one glob are then bound with one mapping, and a
  class has one id in all of them. Ids are whole numbers from 1 to 255; 0 is the fill. A name no file has is
  allowed, and two names may share an id. Quote a name YAML would read as a number (`'7': 7`).
- `folder`: from the same listing, the level whose names are the class wanted. Which level is a class and which
  a split is the record's to say.

### macOS sidecars

A zip made on macOS holds, for each picture, a member of the same name with `._` in front, under `__MACOSX/` or
beside the picture (`classified_patient_level/test/LUSC/7/._7_6_384.png` in this deposit's patient-level zip),
and `.DS_Store` files. They are no pictures, and the raw's snippet raises when it reads one. This snippet refuses
a glob that matches any at open, names one and gives the glob that leaves them out where there is one: anchor
the glob at the pictures' top folder, and write the file name as `[!.]*.png`, a name that does not start with a
dot (`classified_patient_level/*/*/*/[!.]*.png`). The raw is bound with the same glob.

## Known limits

- It pairs with `png-rgba-palette-zip-canvas-glob-i1041` and with nothing that chooses, orders or places files
  otherwise (by height and width, with digit runs as numbers, in a corner).
- The class is one folder name per picture. A class written in the file name, or in a table, is not read
  (`csv-folder-class-png-zip-canvas-glob-i1095` reads a table, on its own raw's planes).
- With `canvas`, no file is looked at before its plane is read; a canvas that is too small for one file of the
  array is found when that plane is read, not at open. The example's canvases were checked against every file.
- The fill is 0 in the label and `fill` in the raw. A crop that the harness places on the canvas shows the class
  on the part of the picture it covers and 0 beside it; a crop that lies wholly in the fill has no label.
- A read of a z range holds its planes at once, a `uint8` per pixel of the region.
- Stored members, a zip nested in another zip, several urls, the fallbacks of the header read (a local header
  longer than allowed for, a deflate stream that needs more input) and the errors were exercised on synthetic
  zips only; the example is deflated 8 bit RGBA PNGs in plain zip URLs.
- Every open reads the zip's directory through `zipfile`, once per array (from `io`'s blocks after the first).

## Example

`examples/zenodo-24691935-nsclc-brightfield-classification.yaml`: Zenodo 24691935, bright-field crops of NSCLC
organoids. `classified_data.zip` (23 MB, 1956 RGBA crops, subtype by folder) is bound as 10 raws by length class
with canvases from [46, 48] to [972, 1055] and 20% to 50% fill, each with a subtype label; `livedead_data.zip`
(26 MB, 3103 RGBA crops) as 8 raws with canvases from [46, 52] to [488, 567] and 33% to 54% fill, each with a
Live/Dead label (`folder` 1) and a subtype label (`folder: 2`). The four Efficacy zips (500x500 RGB tiles) are
read by `jpeg-png-zip-rgb-glob` and `jpeg-png-zip-folder-class-glob-i945`, as the issue's draft has them.
`classified_patient_level.zip` is not bound: its 1956 pictures are the files of `classified_data.zip` (the same
CRCs).

Tested: `harness smoke` on the example binding; every plane of the 18 crop raws and 26 labels of this snippet
(5,059 pictures, from the downloaded zips over a local range server) compared with an expectation built from
`zipfile`, `fnmatch` and each file's IHDR, the raw's plane compared with the decoded picture on the label's
rectangle and with 0 outside it; synthetic zips for the rest (see *Known limits*). The example binding's
`snippets_commit` is the commit before this snippet's own (a binding can't name the commit that adds it); a
binding written by the worker names a commit that contains the snippet.
