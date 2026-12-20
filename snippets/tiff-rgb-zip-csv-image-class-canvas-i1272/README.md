# tiff-rgb-zip-csv-image-class-canvas-i1272

Reads **single-page 8-bit RGB TIFFs of differing height and width that are members of a zip**, one image per z
plane on a canvas the binding gives (`zcyx` `uint8`), and **the class a CSV table gives each image** as a label on
the same planes (`zyx` `uint8`).

It is for a classification set kept as two files:

| file | what it is | array |
|---|---|---|
| a zip of small RGB TIFFs, one object each, of many sizes (`PlanktoShare/<name>.tif`) | the images | the pictures, `zcyx`, each image in the centre of a canvas |
| a CSV with one row per image: a column with the image's file name, columns with its class as text | the annotation: a class per image | the label, `zyx`, the class id on the image's pixels |

It supersedes `tiff-rgb-zip-csv-image-class-canvas-i1143` and reads what that one reads, by the same rules and
the same params, with three params added for files that one refuses. Without them the two read alike:

| param | for | default (as i1143) | the other choice |
|---|---|---|---|
| `pixel_size` | images whose TIFF resolution tags differ, or are absent, within one set | `tags`: the first image's tags give the pixel size, an image stating another raises | `unstated`: every image is read, the array states no pixel size |
| `damaged` | a member that is a TIFF cut short | `error`: its plane raises (i1143: an `IndexError`) | `empty`: its plane is 0 in both arrays |
| `extra_samples` | an RGB image with an alpha sample (RGBA) | `error`: its plane raises | `drop`: its red, green and blue are read |

One snippet reads both arrays, so that the two get their planes by one rule. `tiff-rgb-zip-sizes-glob-i412` reads
such pictures but knows no table, and `csv-image-class-tiff-zip-canvas-glob-i1071` reads such a table but orders
the planes otherwise, refuses a member without a row and measures every header at open.

## What it reads

- **URLs.** The images as `<zip url>::<pattern>`: an `fnmatch` pattern over the zip's member names (`*` also
  crosses `/`), or one member's name; several such urls are one set. And, optionally, the table: the one url
  whose path ends `.csv` (a query string and Zenodo's trailing `/content` are left out of that test). Any order.
- **Planes.** The chosen members, sorted by member name as plain text (the order of `io.expand`), the zips in the
  order the urls first name them. Then, in this order:
  - *with a table*, a row belongs to the member whose file name without folders, extension included, equals the
    row's cell in `image_column`. The table may hold rows for images the urls do not choose (a test binding of
    two members takes the whole table); those rows are ignored. A chosen member **without a row** is what
    `no_row` says: `leave_out` of the array, or `zero`, kept as a plane that a label leaves 0. Where such
    members exist and `no_row` is not given, open raises with their number and names.
  - *with `duplicates: first`*, a member whose bytes are those of an earlier plane is left out. Equal bytes are
    read from the zip's directory, one CRC-32 and one uncompressed size, with no file read. On a label, two such
    members whose classes differ raise.
- **Canvas.** Every plane is `canvas` `[height, width]`. An image of `h x w` sits unchanged at rows
  `(H - h) // 2` to `+ h` and columns `(W - w) // 2` to `+ w`; the rest is 0. Nothing is cropped or resampled. An
  image **larger than the canvas** is what `larger` says: `error` (default) raises when its plane is read, naming
  the image, its plane and its size; `empty` leaves its plane 0 in the pictures and in the label.
- **Pictures** (no `class_column`): `zcyx` `uint8`, c = red, green, blue, the file's samples unchanged. A file
  must be a single-page TIFF of three 8-bit samples with photometric RGB (chunky or planar, any compression
  `tifffile` decodes); anything else raises when its plane is read, saying what the file holds.
- **RGB with further samples.** A single-page 8-bit TIFF of photometric RGB with more than three samples per
  pixel (RGBA) is what `extra_samples` says: `error` (default) raises, naming what its `ExtraSamples` tag calls
  them; `drop` reads the first three samples, red, green and blue, as stored and leaves the rest out. Nothing is
  computed from an alpha.
- **Damaged members.** A member that begins as a TIFF (`II*`, `MM*` or BigTIFF) and holds no whole image is what
  `damaged` says: `error` (default) raises, with the member's size in bytes and what is missing; `empty` leaves
  its plane 0 in the pictures and in the label. Such a member is one whose header places the first image
  directory beyond its end (`tifffile` finds no page), whose tags place image data beyond its end, or that
  `tifffile` cannot parse after the header. This is judged from the header and tags alone, so the label, which
  decodes nothing, finds it as the pictures do. A member that does not begin as a TIFF raises whatever `damaged`
  says: the urls chose a file that is no image. With `damaged: empty` open passes over damaged members (up to
  8) on its way to the first whole image.
- **Label** (`class_column` and `classes`): `zyx` `uint8`. The rectangle the image occupies holds the 1-based
  position in `classes` of the image's class; **the fill around it is 0: it is no image and has no class**. So a
  nonzero label pixel is where a picture is, which is what the crop job aims a crop at. Planes of a member
  without a row (`no_row: zero`) and of an image larger than the canvas (`larger: empty`) are 0 throughout.
- **Table.** Comma separated with a header line (UTF-8, a BOM accepted, quoted cells as Python's `csv` reads
  them); names and cells lose the blanks around them; empty lines are passed over; a row with another number of
  fields than the header raises with its line; two rows for one image raise with both lines.
- **Voxel size.** What `pixel_size` says. `tags` (default): what the first image's tags state: `XResolution` =
  `YResolution` with `ResolutionUnit` centimetre or inch give `y` and `x` in nm; no tags, no unit or two that
  differ give `None`. An image whose tags state another size than the first, or none where the first states
  one, raises when it is read, with both sizes in nm and in pixels per inch. `unstated`: `voxel_size_nm` is
  `None` and no image's resolution tags are read or compared.
- **When, and how much.** A member's height and width are in its own TIFF header, and a deflated member cannot
  be read from the middle, so no open reads them all. `open_array` reads the zip's directory (by range), the
  table (whole) and the first image, which gives the kind of file and the pixel size. Plane `k` costs member `k`,
  one request for its local header and data together (`io.fetch`), the first time either array reads it; the
  label reads only the header of the staged member. `access` is `plane`. Any int, slice, step and direction is
  read; an index outside the array raises `IndexError`.
- **A transfer that fails.** The harness asks four times, within 21 s, for a request that fails in transit. A
  step of this snippet that still fails then (a zip's directory, the table, a member) is made again after 2, 10,
  30 and 60 s, and its fifth failure is raised. That is done for the HTTP client's transport errors (a proxy's
  `502 Bad Gateway` for the tunnel, a connection refused, dropped or cut inside a body, a timeout), a 5xx answer
  and the plain `OSError` `io` raises for a body of another length than stated, told by class name. A 4xx, the
  byte cap, a host that is not allowed and whatever a file says are raised at once, as before. What `io` kept of
  a step (the blocks of a directory, a staged member) is not asked for again. `harness smoke` of the example is
  some 40 requests before the first pixel (the 14 zips' sizes and directories, the table, the first image), all
  to one host.

The opened label also has `classes`, the names in id order, for a test or a debugging round.

## Params

Every param is chosen from this snippet's own errors and the record, with no other tool: leave one out (or get it
wrong) and `harness smoke` reports what the files offer. No param needs `harness describe`'s format parsers.

- A url without `::<pattern>`, or a pattern that matches nothing, raises with the zip's file counts by folder
  and extension: `it holds 53325 files (the first is 'PlanktoShare/pia1.2022-09-25.1742+N00003361.tif'):
  'PlanktoShare/': 53325 .tif`.
- `image_column` (needed with a table): left out, or not a column, the error lists every column, with all its
  values and their rows when they are at most 12, the number of distinct values and three examples otherwise:

  ```
  params.image_column is needed, the name of the column that holds each image's file name (got None); the table
  has 52882 rows and the columns 'Organisation' (2 distinct: 'CEFAS' (x3838), 'WMR' (x49044)), 'Instrument' (2
  distinct: 'Pi10_01' (x3838), 'Pi10_06' (x49044)), 'imageID' (52882 distinct, e.g.
  'pia6.2023-05-30.1203+N00024928.tif', ...), 'group' (3 distinct: 'Non_taxo_particle' (x10140), 'Organism'
  (x39291), 'Taxo_particle' (x3451)), 'aphiaID' (90 distinct, e.g. 'NA', '1080', '148899'), ...
  ```

  The image column is the one with as many distinct values as rows and file names as values.
- `no_row` (needed where chosen members have no row): `443 of the 53325 chosen members have no row in the table
  (pia1.2022-09-25.1800+N00000373.tif, ... and 435 more), and params.no_row says what becomes of them`.
  `leave_out` or `zero`; the same value on the pictures and their label.
- `duplicates`: `keep` (default) or `first`.
- `canvas` (needed): left out, the error states what the zip's directory says of the chosen images, their sizes
  in bytes, and, where the first image is an uncompressed file, the pixel counts those amount to:

  ```
  params.canvas is needed, [height, width] of every plane: the images differ in size and an array has one shape.
  the first image (pia1.2022-09-25.1742+N00003361.tif) is 32x32 (height x width) in 3572 bytes; the 52870 images
  are 2204 to 8550524 bytes (median 17804; the largest is pia7.2024-07-18.0400+N00003691.tif). If every file is
  laid out as the first (uncompressed, 3 bytes a pixel and about 500 bytes of header and tags), their pixel
  counts are: median 5768 (a square of 75), 90% 33016 (a square of 181), 99% 241770 (a square of 491), largest
  2850008 (a square of 1688); and of the canvases ([64, 64], ..., [2048, 2048]) an image with more pixels than
  the canvas cannot fit: 32400 hold more than [64, 64], 10467 hold more than [128, 128], 2775 hold more than
  [256, 256], 461 hold more than [512, 512], 32 hold more than [1024, 1024], 0 hold more than [2048, 2048]. A
  long narrow image of fewer pixels may not fit either: ...
  ```

  These counts are a lower bound on the images that do not fit: here 4,665 of the 52,870 are taller or wider
  than 256, not 2,775 (below). The same value on the pictures and their label.
- `larger`: `error` (default) or `empty`. `empty` where the canvas is meant to hold most images and not all.
- `pixel_size`: `tags` (default) or `unstated`. Choose `unstated` where the tags are not a calibration: the
  record states no pixel size and the tags are what the writing software puts there, or they differ or are
  absent among the images of one set. `harness smoke` reads plane 0 only and so cannot show this; the first
  plane read whose tags differ does (`harness describe --binding --planes 8` reads eight):

  ```
  ...zipped/aedes.zip::aedes/aedes_aegypti-lifehistory-traits_f_l_10d7350ecb86.tif (plane 1): its resolution
  tags state a pixel size of 352778 nm (72 pixels per inch) where the array's first image
  (...zipped/Glossina.zip::Glossina/glossina_isodore_f_l_00b39d9e3d09.tif) states 264583 nm (96 pixels per
  inch). With params.pixel_size: tags (the default) the array has the pixel size of its first image's tags and
  every image must state the same. Where the tags are a calibration, bind the files of another pixel size in an
  array of their own. Where they are not (...), give params.pixel_size: unstated on the pictures and their
  label: every image is then read whatever its tags, and the array states no pixel size (voxel_size_nm None)
  ```

  Round numbers per inch (72, 96, 300) on photographs are a writer's default; a microscope's calibration is
  rarely one. Where the tags are a calibration and differ, bind each pixel size as an array of its own.
- `damaged`: `error` (default) or `empty`. The error of a plane names the member: `...culex.zip::culex/
  culex_pipiens-complex-study_m_r_6a14be3bbaa4.tif: a TIFF of 4096 bytes that holds no image: its header places
  the first image directory at byte 19598862, which the file does not hold whole (plane 0). ... params.damaged:
  empty, on the pictures and their label, leaves the plane of every such member 0 in both`. `empty` where such
  members have rows in the table, so that `no_row` does not leave them out.
- `extra_samples`: `error` (default) or `drop`. The error of a plane says what the file holds: `a TIFF of 1 page,
  the first uint8 YXS (819, 1218, 4), photometric RGB; ... This one is RGB with 1 further sample per pixel (its
  ExtraSamples tag: ASSOCALPHA; ...): params.extra_samples: drop ... reads the red, green and blue samples of
  such an image as stored and leaves the further ones out`.
- `class_column` (makes the array the label) and `classes` (needed with it): the class names in id order, each
  once, at most 255. `classes` must name every value the column holds on the rows of the array's images; left
  out, or leaving one out, the error lists each such value with its rows (`column 'group' holds 3 distinct values
  on the 52882 rows of this array's images, each with its rows: 'Non_taxo_particle' (x10140), 'Organism'
  (x39291), 'Taxo_particle' (x3451)`; for `customName` all 132). A name no row has is allowed and keeps its id.
  The order is the binding's choice, since a table of text has none: the record's class order.

## Dipteran wing images (BioStudies S-BIAD1478, MosquitoWingImages_v2)

- `Files/zipped/`: 14 zips, one per genus (`aedes.zip` 89.5 GB, `culex.zip` 83.3 GB), each with a folder of
  `<genus>_<project>_<sex>_<side>_<id>.tif` and macOS sidecars `__MACOSX/<genus>/._<name>.tif`, which are no
  TIFFs: the member pattern `[!_]*.tif` leaves them out. All members are deflated. The patterns choose 25,004
  TIFFs; 24,852 have a row in `metadata/00_metadata_v2.csv` (column `File Name`), 152 have none.
- The images come from several microscopes and cameras, and their TIFFs differ accordingly. Read while this
  snippet was written, 103 members chosen from the zips' directories, one or two for every zip, project and
  file size (80 zip-and-project groups), and the ten files the issue names:

  | height x width | file | resolution tags | seen |
  |---|---|---|---|
  | 2076 x 3088 | uncompressed | 96 per inch | 64 and the first image, `Glossina/glossina_isodore_f_l_00b39d9e3d09.tif` |
  | 2076 x 3088, 2048 x 3072 | uncompressed, written by `tifffile.py` | 1/1 without a unit: no size | 7 |
  | 1920 x 2560 | uncompressed | 300 per inch | 12 |
  | 2048 x 3072 | uncompressed or LZW | 72 per inch (4294967295/59652324) | 13 |
  | 3024 x 3024 | uncompressed, CameraPixels | 72 per inch, 1/1 without a unit, or no tags at all | 2 and 3 of the issue's |
  | 819 x 1218, **four samples** (RGBA, associated alpha) | uncompressed, with an OME-XML description | 96 per inch | 4 |
  | **4,096 bytes, no image** | a TIFF header, then fill | | 1 |

  The record states no pixel size, and none of these is one: `pixel_size: unstated`.
- The four RGBA files are the only members of 4,113,797 bytes: `aedes_urca_f_l_b066bf8d05c8.tif`,
  `anopheles_ai-data-collection-25_f_r_b26a2a2c66f4.tif`, `anopheles_isodore_f_l_300a8393bc28.tif`,
  `culex_need_f_l_7f1e33041e16.tif`. All have a row, and in all four the alpha is 255 on every pixel:
  `extra_samples: drop` loses nothing.
- `culex/culex_pipiens-complex-study_m_r_6a14be3bbaa4.tif` is 4,096 bytes (177 deflated), the only chosen member
  under 2 MB: `II*`, a directory offset of 19,598,862, then fill. It has a row: `damaged: empty`.
- Sizes in bytes, from the zips' directories: 23,840 of the 25,004 members have one of 42 sizes that 20 or more
  share (14.7 MB: 1920 x 2560; 18.9 MB: 2048 x 3072; 19.2 to 19.6 MB: 2076 x 3088; 27.4 MB: 3024 x 3024); the
  other 1,164 have rarer sizes, 1,036 of them between 2 and 14.4 MB (LZW files, where read). No image read was taller or wider than
  3088, the example's canvas; no directory states heights and widths, so `larger: empty` guards the rest.

`tiff-rgb-zip-csv-image-class-canvas-i1143`'s README describes the set that one was written for (PlanktoShare,
Zenodo 19119233: 53,325 small uncompressed RGB TIFFs that all state 1000 pixels per centimetre), which this
snippet reads with the same binding params.

## Known limits

- The label says what class an image is, not where the object is in it: every pixel of an image has the same
  id, the bright background around the object too.
- No canvas serves every image of a set like this one. With `larger: empty` the largest and the long narrow
  objects are left out, and which ones is known only when a plane is read: the shape counts them as planes. A
  canvas that holds everything makes most planes nearly all fill.
- One request per plane, for the member whole: a deflated member is not read from the middle, so a crop of a
  3088 x 3088 plane costs its file, 2 to 20 MB here. `ftp.ebi.ac.uk` served a member in 3 to 50 s during the
  tests. The snippet never takes a zip whole (they are up to 89.5 GB); where a job has staged one, `io` serves
  the members from that file and the snippet asks the network for nothing.
- `damaged` is judged from the header and tags. A member whose tags are whole and whose compressed data is
  corrupt within the file passes that test and raises in the pictures when it is decoded, not in the label.
- `extra_samples: drop` takes the first three samples for red, green and blue, as TIFF orders them, and reads
  no alpha: where an alpha is not 255 throughout, the colours are the stored ones (premultiplied where the tag
  says associated alpha), and nothing says which pixels were transparent.
- With `larger: empty` and `damaged: empty` the shape counts planes that hold nothing; which ones is known only
  when a plane is read.
- Equal bytes are judged by CRC-32 and size as the zip's directory states them, not by reading the files.
- A row is matched by file name without folders, exactly; a chosen file name that occurs in two folders and has
  a row raises. Rows are never chosen by another column (a split).
- One table per array, comma separated with a header, one class per image from one column; at most 255
  classes. An empty cell is a value like any other. The table is read whole at open (refused over 256 MiB).
- A zip inside a zip is not read; encrypted members raise.
- A link that fails for longer than the tries of a step last (the harness's 21 s, then 102 s of waits here)
  still ends the job, with the transfer's own error. A read of a zip's end record that fails with an `OSError`
  is raised as that error; `zipfile` alone would call the file "not a zip".
- With `pixel_size: tags` the pixel size is what the first image's tags state, right or not; tags that state a
  print size (72 per inch) are reported the same way. Whether tags are a calibration is the binding's
  judgement, from the record; the snippet does not guess it. There is no param that gives a pixel size.
- The example's files are deflated members holding chunky RGB or RGBA, uncompressed or LZW. Stored members,
  zlib-compressed and planar files, grey files, non-TIFFs, a file whose image data is cut short and BigTIFF
  headers were exercised on synthetic zips over a local range server only.

## Example

`examples/s-biad1478-dipteran-wing-images.yaml`: the 24,852 wing images of the 14 zips that have a row as raw 0
and their `TAXA LABEL` (74 classes) as its semantic label, canvas `[3088, 3088]`, with `pixel_size: unstated`,
`damaged: empty` and `extra_samples: drop`. The 741 segmentation PNGs are not bound (the binding's reasons say
why). With `MIA_HARNESS_JOB_BYTES=5000000000 MIA_HARNESS_ALLOWED_HOSTS=ftp.ebi.ac.uk`:

- `harness smoke`: ok; raw `[24852, 3, 3088, 3088]` uint8, label `[24852, 3088, 3088]` uint8; no warnings, no
  errors; 40,533,542 bytes fetched from an empty cache: the 14 zips' directories, the table and the first image.
- `harness describe --binding --planes 8` on the example: ok, no errors, `voxel_size_nm` null on both arrays; the
  raw plane 12426 and all eight label planes measured (z 1553, 4659, 7766, 10872, 13979, 17085, 20192, 23298;
  ids 1, 13, 2, 19, 47, 55, 55, 55); 64,471,254 bytes. With i1143 the same command raised on the raw plane and
  on five label planes.
- The same on `aedes.zip` alone (urls `aedes.zip::[!_]*.tif` and the table, same params, the 23 Aedes classes):
  ok, no errors; raw `[11154, 3, 3088, 3088]`, plane 5577 and all eight label planes measured (ids 1, 1, 18, 13,
  14, 13, 13, 19); 95,589,819 bytes.
- **The files the issue names**, in one array after an ordinary first image (`Glossina/
  glossina_isodore_f_l_00b39d9e3d09.tif`, 96 per inch): `aedes_aegypti-lifehistory-traits_f_r_b46949644298.tif`
  (72 per inch, LZW), `aedes_convector_f_l_7e00a5b8789f.tif` (no tags), `anopheles_culifo2_f_r_d4473dab0b38.tif`
  (300 per inch) and the six of the earlier round (`..._f_l_10d7350ecb86`, `..._f_l_1ff390461e17`,
  `..._f_l_0c1ced50c97c`, `..._f_r_ecb378945f7a`, `..._f_l_d515c900263f`, `..._f_r_b653bfd6a660`). All ten raw
  planes, a sub-region of each and all ten label planes equal a reference built without the snippet: the member
  decoded with `tifffile`, placed in the centre of zeros, and the class from the table read with
  `csv.DictReader`. With the default `pixel_size` the same array states 264583.33 nm and planes 1 to 9 raise
  with the error quoted above.
- **103 members across the set** (above), each as a one-image array: 102 planes equal the `tifffile` decode on
  the centred rectangle (the four RGBA ones their first three samples), and the 4,096-byte member raises as
  quoted. In an array with its neighbour by name and `damaged: empty` that member's plane is 0 in the raw and in
  the label, and the neighbour's is its image.
- `harness crop --n 8` (second round, below): 8 crops, no errors.
- On synthetic zips and tables over a local range server (17 tests through the harness loader, not part of the
  repository): `pixel_size: unstated` reads images of 96, 72, 300 per inch, of 1/1 without a unit and without
  tags, both arrays equal to a reference on whole planes and on regions, one member per plane and once for both
  arrays; the default equals i1143 in what it opens and reads and raises where i1143 raises; `damaged` error
  and empty for a header whose directory lies beyond the file and for image data cut short, as first member and
  later, and not for a file that is no TIFF; `extra_samples` error and drop for chunky and planar RGBA, five
  samples, an RGBA first image, and not for grey with alpha; a value that is no choice names the choices.

**The transfers (second round).** The worker's crop job on the first head ended in `ProxyError: 502 Bad Gateway`
after 7,792,628 bytes. Opening the arrays takes 40.5 MB from an empty cache, so it most likely ended inside
`open_array`, among the zips' directories. It is the link and not the files (`nd2-frames-tiff-field-masks-glob-i699`'s README measured the
same proxy refusing the tunnel to `ftp.ebi.ac.uk` for 22 of 60 requests, in runs of up to five): no request of
the first head was made again by the snippet, so one that failed the harness's four attempts ended the job.
With **A transfer that fails**, from this round's sandbox, each run in an empty workspace:

- `harness smoke`: ok, the shapes above, no warnings, 40,533,542 bytes; 38 requests, 1 dropped. The first head
  beside it: ok as well, 41 requests, 4 dropped. The link was good enough for either here.
- `harness crop --n 8`: 8 crops, no errors, no warnings, 68,690,581 bytes; 53 requests, 6 dropped and 1 cut
  short, one of them three times in a row, served at the harness's fourth and last attempt. The crops are of
  planes 17904 (four, c 0, label id 55), 4569 (three, c 1, id 14) and 9624 (one, c 0, ids 0 and 20: it lies
  across the image's edge on the canvas). `harness verify` finds only `crop.json has no licence` on each (the
  issue's record block carries no `license`).
- `harness describe --binding --planes 8`: ok, no errors, the planes and ids above; 94,333,274 bytes, 55
  requests, 1 dropped.
- **Refusals put into the client.** No request failed for the harness in those runs, so the snippet's own tries
  were exercised by making the harness's HTTP client raise `ProxyError: 502 Bad Gateway` for four sends in a row,
  every 7th, 9th or 11th send (the waits shortened to 0.1 and 0.2 s), under the real `io`, host and example
  binding: both arrays open and planes 0, 1, 400 and 12000 of each are read. Seven runs from empty workspaces:
  75 to 110 sends, 24 to 60 refused, 6 to 10 requests failed for the harness, each made again by the snippet (in
  the three runs that logged the tries: directories, the table and members, all served at the second try); the
  8 planes of every run equal those of a run without refusals. With four of every five sends refused the
  fifth try raises the `ProxyError`, from the table. One more run of the 9th-send kind ended in a `ProxyError`
  during open; its traceback was not kept whole. It ran in the minute of the crop job's three drops in a row,
  and with the waits shortened five tries last about a second, so a bad spell of the real link ends them:
  that is the likely cause and not a shown one. Five of the seven runs above are its repeats.
- On a local zip and table with an `io` that fails on demand (not part of the repository): `ProxyError`,
  `ConnectError`, `ReadTimeout`, `RemoteProtocolError`, `HTTPStatusError` 502 and 503 and `io`'s `OSError` for a
  short body, raised by `io.open`, by a read of the zip's directory and by `io.fetch`, are made again after 1
  and 4 failures (waits 2, 10, 30, 60 s) and raised at the fifth, at open and when a plane is read later;
  `HTTPStatusError` 403, 404 and 429, `BudgetExceeded`, `HostNotAllowed`, `FileNotFoundError`, `ValueError` and
  `KeyError` are raised at once, after one call. A server without ranges (`NeedsFetch`) still gets the zip
  staged, and a file that is no zip still raises the `ValueError` that says what the urls are.

What makes the proxy refuse a tunnel was not found, and whether the worker's job sees the rate of this round's
sandbox or a worse one is not known.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
