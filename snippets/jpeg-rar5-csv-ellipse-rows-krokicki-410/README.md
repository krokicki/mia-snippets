# jpeg-rar5-csv-ellipse-rows-krokicki-410

Reads the JPEG images inside a **RAR 5 archive** as one array, one image per z plane, and the **rotated
ellipses** that a CSV table in the same archive gives for those images, filled on the same planes.

- **Images** (`glob` alone): every member the glob matches is one z plane, sorted by member name. Grey JPEGs
  read as `zyx`, RGB ones as `zcyx` with R, G, B as `c`; dtype as decoded (`uint8`).
- **Ellipses** (`glob` and `tables`): `zyx`, `uint16`, the planes of the image array bound with the same
  `glob`. A table has one row per ellipse under the header

  ```
  img_file_name,detection_threshold,cx,cy,width,height,angle,class
  20_Karine_WB_curva_EGF_SALVO_A1_1_2023y01m13d_10h44m,1.0,724.92169,1024.25183,12.84098,18.51635,11.23368,LowDamage
  ```

  `img_file_name` is the file name of a JPEG **without its extension** (with it is read too), `cx`, `cy` the
  column and row of the ellipse's **centre** in that image's pixels, `width` and `height` the **full lengths**
  of its two axes in pixels, and `angle` the direction of the **`width` axis in degrees, from the image's x
  axis (columns, rightwards) towards its y axis (rows, downwards)**: clockwise as the image is shown. The
  `height` axis is at right angles to it. This is the rotated rectangle that OpenCV's `fitEllipse` returns and
  `cv2.ellipse` draws. The **ellipse is filled**, not the rectangle around it.

It was written for `zenodo-10993596-glioblastoma-nuclei-ebb-brightfield` (Cell Nuclei EBB Dataset):
`cell_nuclei_ebb_dataset.rar`, 9.1 GB, with 17,455 grey JPEGs of 1040 x 1408 in `cell_nuclei_ebb_dataset/imgs/`
and four CSV files in `cell_nuclei_ebb_dataset/`. `annotations.csv` (62.5 MB unpacked, 387,245 rows) is the
table of ellipses: nuclei found automatically on a fluorescence channel that is not in the dataset. The other
three (`dataset_description.csv`, `dataset_splits.csv`, `lines_and_treatment_info.csv`) are per-image and
per-well metadata (cell line, treatment, split), not labels, and are not read.

## Params

None of them needs `harness describe`: the errors of `harness smoke` give the choices.

- **`glob`** (needed by every array): an `fnmatch` pattern over the full member names (case-sensitive, `*` also
  crosses `/`), e.g. `cell_nuclei_ebb_dataset/imgs/*.jpg`. Bind the array without it, or with a guess that
  matches nothing, and the error lists the archive's folders with the kind and number of their files, as
  patterns to copy: `'cell_nuclei_ebb_dataset/*.csv' (4 files), 'cell_nuclei_ebb_dataset/imgs/*.jpg' (17455
  files)`. The url is the archive's plain url, never `<url>::<member>` (a zip member address).
- **`tables`** (ellipse arrays, and what makes an array one): a pattern, as `glob`, over the member names of
  the CSV table, e.g. `cell_nuclei_ebb_dataset/annotations.csv`. A pattern that matches a file which is not
  such a table raises with that file's header. The rows of all matching tables are read at open, the tables in
  member name order. Give the ellipse array the `glob` of the image array it pairs with.
- **`ellipses`** (required with `tables`): `instance` fills each ellipse with its 1-based number among the rows
  of its image, in table order; ids restart in every plane. `semantic` fills it with the id of the row's
  `class`. Bind without it and the error gives the values of the `class` and `detection_threshold` columns
  with their row counts, which is what the choice rests on. For this dataset:
  `column 'class': 'HighDamage' (64484 rows), 'LowDamage' (322761 rows); column 'detection_threshold': '1.0'
  (387245 rows)`. Neither column is described in the Zenodo record; `detection_threshold` is one constant and
  is not used.
- **`classes`** (required with `ellipses: semantic`): every value of the `class` column in class id order (id
  = position, from 1), as strings. Bind without it and the error lists the values with their row counts; a
  value the tables use that is not listed raises the same way. A listed value without rows is allowed.

## How an ellipse is painted

- A pixel is the point at its whole-number column and row (`cx` 10.0 is the middle of column 10, as OpenCV
  counts). It is filled when that point lies in or on the ellipse with the half axes `width / 2` along `angle`
  and `height / 2` across it. The pixel nearest the centre is always filled, so an ellipse thinner than a
  pixel is not lost.
- Background is 0. Where ellipses overlap the smaller one (by `width * height`) is on top; of two with the
  same area, the later row.
- An ellipse may reach past the image's edge: the part on the image is filled.
- `angle` may be any finite number of degrees (the dataset's are 0 to 180).

## How the convention was settled

The record says only: centre `cx`, `cy`, "lateral dimension" `width`, `height`, angle "in degrees, relative to
the horizontal". The rest was settled on this dataset:

- **The numbers.** In all 387,245 rows `width <= height` and `0 <= angle <= 180`, which is how OpenCV's
  `fitEllipse` writes an ellipse (the shorter axis first, and the angle is that axis's).
- **Full axes, not half axes.** The median nucleus is 21.8 x 31.0 px; filled as full axes the 150 densest
  images are 8.7% covered and 0.4% of that is covered twice. As half axes they would be 30.6% covered with
  12.6% of it covered twice: nuclei do not overlap like that.
- **Which axis the angle belongs to and which way it turns, on the labels.** Nuclei do not overlap, so the
  right reading is the one whose ellipses overlap least. On the 150 densest images (47,585 rows) the doubly
  covered share is 0.42% for this snippet's reading (`width` along `angle`, clockwise as shown), against 0.79%
  (`width` along `angle`, counter-clockwise), 0.75% (`height` along `angle`, counter-clockwise) and 1.09%
  (`height` along `angle`, clockwise).
- **The same, on the pixels.** In brightfield the nucleus itself is hardly seen, but a spread cell is
  elongated and its nucleus lies along it. On 44 images of several experiments (515 nuclei with `height / width`
  over 1.5 where the image texture within 28 px has a clear direction that is not within 15 degrees of an
  image axis) the median angle between the ellipse's long axis and the direction of the texture (structure
  tensor) is 12.7 degrees for this snippet's reading, with 74% within 30 degrees; it is 29.0, 61.0 and 77.3
  degrees for the other three readings. Ellipses drawn over the images sit on the cells, one per cell.
- **Ellipse, not rectangle.** The record calls the rows elliptical bounding boxes of nuclei, and the numbers
  are those of a fitted ellipse; the rectangle around one is 27% larger than it and would overlap its
  neighbours more.

## How rows, images and planes go together

- A row belongs to the image, among those `glob` matches, whose file name is the row's `img_file_name`, with
  or without the extension. If several images of the glob have that name (the same name in two folders), open
  raises: narrow `glob` to one folder.
- Open raises, listing them, when rows name files that are not among the images, and when **images have no
  row**. A table has one row per ellipse, so nothing in it says that an image without rows was annotated: such
  an image is not read as an empty plane. In this dataset every one of the 17,455 images has rows (1 to 735;
  `dataset_description.csv` gives the same count per image as `cell_count`), so the question does not arise.
- All images of an array have one size, the first image's (it is decoded at open, also for an ellipse array:
  the table gives no image size). An image that decodes to another shape or dtype raises at `read`, naming
  the member. An ellipse plane is painted from the rows alone and does not unpack its image.
- A row raises, with its table and line, when a number is not a finite number, `width` or `height` is not
  positive, the ellipse has no part on the image, or it has no `img_file_name`. `class` is needed for
  `ellipses: semantic` only; other columns are ignored.

## The RAR 5 archive

No RAR decoder is on the harness allowlist or in the standard library, so `snippet.py` reads the container and
unpacks the compression itself, in Python (the reader of `jpeg-rar5-csv-box-rows-krokicki-213`, copied:
snippets share no code):

- **Listing.** The members are listed from the copies of the file headers that RAR keeps at the end of an
  archive (the quick open record the main header points to; this archive has one, so its 17,459 members are
  listed from 4.9 MB read at its two ends), and where there is none, or a header is not in it, by walking the
  archive from header to header. Every header is checked against its CRC32.
- **Members.** A member is read by one range read of its packed bytes and unpacked on its own; `read` unpacks
  the members of the planes it is asked for and nothing else (`access` is `plane`: a y/x region of an image
  costs its member, about 0.6 MB). Stored members (method 0; 1,420 here) and the RAR 5.0 compression (methods
  1 to 5; 16,039 members here are method 3) are read. **Every member unpacked is checked against the CRC32 in
  its header**, so a stream this reader gets wrong raises instead of returning wrong pixels.
- **Refused**, with an error that says which: a member packed *solid*, an encrypted member or encrypted
  headers, a volume of a multi-volume archive, a member without a CRC32, a link, the RAR 7 compression for
  dictionaries over 4 GiB, and RAR 1.5 to 4 archives.
- A host that serves no ranges gets the archive fetched whole (`io.fetch`), once.
- Unpacked image members are kept up to 64 MiB for the process; a table is parsed and not kept.

## What it costs

- Opening the image array: the listing and the first image, 7.0 MB and about 6 s.
- Opening an ellipse array: the listing, the first image and `annotations.csv` (12.9 MB packed, 62.5 MB
  unpacked in pure Python, then parsed): 19.6 MB and 11 to 20 s. Painting a plane takes about 2 ms.
- `harness smoke` on the example binding fetches 19.6 MB.

## What was tested

- On the real archive: all 17,455 planes of the `instance` array equal a second, independent painting of the
  387,245 rows (the rotated ellipse as a quadratic form, from the CSV read with `csv.DictReader`), and every
  row keeps at least one pixel (no ellipse is hidden under others). Every 25th plane of the `semantic` array
  (699 planes, classes `[LowDamage, HighDamage]`) equals the second painting too. 12 image planes equal the
  JPEG of that name decoded directly; region reads equal slices of the plane. The four CSV members and 44
  images unpacked pass their CRC32. `harness smoke`, `harness crop --n 4` and `harness preview` ran on the
  example binding (`harness verify` then finds only that the issue's record block carries no licence).
- On hand-made archives of stored members: axis and direction of `angle` (0, 45 and 90 degrees), names with
  and without extension, overlap order, an ellipse past the edge, one thinner than a pixel, grey and RGB
  images, a server without ranges, a table without `class`, and every error above.
- The delta, x86 and ARM filters of the RAR compression met no data here; the CRC32 check is what stands behind
  them.

## Limits

- One archive per array (one url); the table is in the archive of its images.
- `voxel_size_nm` is always `None`: neither the table nor a JPEG gives a pixel size.
- Whether `cx`, `cy` count from the middle of the first pixel (as this snippet reads them) or from its corner
  cannot be told from this dataset: the difference is half a pixel, and the fluorescence images the ellipses
  were fitted on are not published.
- The ellipses are fits to nuclei found automatically in another channel, not outlines drawn on these images:
  an `instance` array of them is one id per nucleus with an elliptical shape. Whether that may be published as
  instance segmentation is the binding's and the reviewer's call.
- The meaning of `class` (`LowDamage`, `HighDamage`) is not given by the record; `ellipses: semantic` fills
  with it, and a binding that uses it has to say what it stands for.
- The snippet cannot check that two arrays were bound with the same `glob`; the binding's `reasons` say so.
- Grey and three-sample JPEGs only (a CMYK JPEG raises).
- Unpacking is pure Python, about 5 MB of unpacked bytes per second. A stored image costs nothing to unpack, a
  compressed one 0.11 to 0.13 s (six measured); a crop job reads a handful of planes.
- Empty parts of these fields are flat grey: a crop from one shows the JPEG's 8 x 8 blocks once it is
  stretched, and holds no ellipse.
