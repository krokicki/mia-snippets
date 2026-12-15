# jpeg-zip-glob-centroid-txt-points-i466

Reads a set of **JPEG images** that are members of a zip, one image per z plane, and, as its label form, the
**point table that lies beside each image**: a tab-separated text file named after the image, one point per
row. Written for Zenodo 18567387 (stomata centroids of three plant species), whose zip holds per image
`<image>.jpg` and `<image>Lcentroids.txt`, in two table layouts:

```
 	X	Y                 Tradescantia, Callisia: ImageJ's Results text. A header line, a first
1	409.500	20.500        column that numbers the rows, CRLF lines, fractional pixel coordinates
2	1200.500	23.500

51	1877                  Ctenanthe: no header line, two whole numbers per row, x then y
83	1575
```

The label is a points table, not a mask: it says where each stoma's centre is, not which pixels it covers.
`jpeg-zip-glob` reads the same images (same urls, same `glob`, same plane order) but has no label form and
stops at an image of another size; `jpeg-zip-glob-points-csv` wants one CSV for the whole zip.

## Image form: `urls: [<zip url>]`, `params.glob`

- **URLs.** Each url names one zip: a plain `<zip url>`, or `<outer zip url>::<inner zip member>` for a zip
  inside another. Several urls are concatenated in binding order; a zip named twice raises. The url is the
  zip and the images are chosen by a param, so that the harness's own `fetch` and `stage` take the zip in a few
  large requests instead of one per image.
- **`glob`** (required). An `fnmatch` pattern over the zip's member names (`*` also crosses `/`). Every match
  is one z plane, sorted by member name as strings. A pattern that matches nothing raises with the zip's file
  counts by folder and extension. End the pattern so that it takes the images only: in the example a marker
  image `<name>L.jpg` lies beside each `<name>.jpg`, and `*[0-9].jpg` / `*10x.jpg` leave it out.
- **`exclude`** (optional). A second pattern; a match of `glob` that also matches it is left out. It exists
  for an image that has not the size of the others (below).
- **Array.** `zcyx` for colour JPEGs (c 0..2 = R, G, B as libjpeg converts them), `zyx` for grey ones, `uint8`.
  z is the image, also when there is only one; it is a stack of independent images, not depth.
- **One size per array.** `open_array` reads the frame header of the first image only (height, width,
  samples; nothing is decoded). An image whose height, width or sample count differs raises when its plane is
  read, naming the file, both sizes and the remedy: leave it out with `exclude` and bind it as a further array.
  The sizes of the others are not read at open because that is one request per image, which a host that
  limits requests makes slow (see *Known limits*).
- **Access** is `plane`: a region costs decoding its whole image; the last decoded image is kept. A zip that
  `io.open` reads by range is read that way (its directory at open, an image's bytes when its plane is read,
  in `io`'s 1 MiB blocks); a deflated inner zip is staged whole with `io.fetch`.
- **Voxel size** is `None`: a JPEG's density is a print size, and the tables state none.

## Label form: the same `urls`, `glob` and `exclude`, plus `params.points`

- **`points`** names each image's table: a file name in the image's own folder, with `{stem}` for the image's
  file name without its extension. `{stem}Lcentroids.txt` gives `tzn2.0Lcentroids.txt` for `tzn2.0.jpg` and
  `cala24h2.110xLcentroids.txt` for `cala24h2.110x.jpg`. Every image must have its table: one without raises
  at open, listing the names looked for and what else the folder holds, from which the template is corrected.
- **Planes.** The images of `glob` and `exclude` in the same order as the image form, so plane k of the label
  is the annotation of plane k of a raw bound with the same `urls`, `glob` and `exclude`. The label is `zyx`
  `uint16` with the first image's height and width. When a plane is read, its own image's frame header is read
  too and must have that size (the same error as in the image form).
- **Table.** UTF-8 text, fields separated by tabs, blank lines skipped. The first line decides the layout: if
  every field of it is a number, the table has no header and exactly two columns, x then y; otherwise it is a
  header that must name the columns `X` and `Y` once each, and the other columns (the row number, `Area`,
  `Mean`, ...) are not read. A row without a finite number in both columns, or with another number of fields
  than the header, raises with its line. A table without rows is an image without points.
- **Placement.** A point at `(x, y)` marks pixel `(row, column) = (floor(y), floor(x))`: x runs right and y
  down from the upper left corner, pixel `(i, j)` covers x in `[j, j + 1)` and y in `[i, i + 1)` (ImageJ's
  convention, in which the centre of the first pixel is 0.5). A point outside the image raises at read with
  the count and the first such point: the table is then not in this image's pixels.
- **Values.** The pixel that holds a point is the point's 1-based number among its table's rows; every other
  pixel is 0. Numbers start again in every plane. 0 is "no point here", not background. Of two points in one
  pixel the earlier row is kept. At most 65,535 points per plane.
- **`radius`** (default 0) also marks every pixel whose centre is within that many pixels of a point's pixel (a
  disc 2r + 1 across, cut at the border), for a consumer that needs more than one pixel per point; a pixel in
  reach of several points takes the nearest. The tables state no size: a disc is a drawing aid, not a stoma.

## Choosing the params

None needs another tool. `glob` comes from the zip's listing (`harness list <zip url>`; a pattern that matches
nothing lists the folders). `points` is how a table's name is made from its image's; a wrong template lists the
folder. Leave `exclude` out at first: if an image differs in size, the read of its plane names it and the
pattern to give. `radius` is a rendering choice; leave it out for a points table.

## Known limits

- **Sizes are checked at read, not at open.** `harness smoke` reads plane 0 only, so it does not meet an image
  of another size further on; `harness crop` and `stage` do. Reading every header at open was tried and
  dropped: the images are deflated members, a header costs one 1 MiB block of the zip, and Zenodo answered
  about five such requests a minute (HTTP 429 in between), which made opening the example's arrays take more
  than ten minutes.
- A headerless table is taken as `x, y`. If it were `row, column`, points would raise as outside wherever the
  image is not square, as they would in the example; on square images the files cannot tell.
- Whether a headerless table counts pixels from 0 or from 1 is not stated by the files. It is read as from 0,
  like the tables with a header; for the example's Ctenanthe images that is at most one pixel of 2560.
- Only tab-separated text. Comma- or space-separated tables, quoted fields and Excel workbooks raise.
- Pairing is by name only, in the image's folder. One table per image.
- 8-bit grey or three-sample JPEGs; 12-bit and four-sample (CMYK) files are refused.
- Nested zips, several urls, grey JPEGs, `radius` at the border and the malformed-table errors were run on
  synthetic zips, not on real data.

## Tested on

`zenodo-18567387-stomata-centroids-three-species` (examples/): `StomataImagesCentroidsDataset.zip`, 114 MB, 171
deflated members: 69 images, 69 tables and 33 marker images `<name>L.jpg` that the globs leave out.

- **Sizes.** The 36 Ctenanthe images are 1920 x 2560, the 15 Callisia and 17 of the 18 Tradescantia images
  1038 x 1388. `Light (Trandescantia)/natural/tzn5.jpg` is 1034 x 1336 (and so is its marker image), which the
  record does not say; it is bound as an array of its own.
- **Every plane was read** (from the zip in the raw cache): all 69 images equal `imagecodecs`' decode of the
  member, whole and on regions; all 18,094 points (Ctenanthe 2,134, 36 to 90 an image; Tradescantia 7,310, 292
  to 486; Callisia 8,650, 451 to 677) are alone in their pixel with their row number, none outside its image.
  `tzn1Lcentroids.txt` has 301 points: the record's 302 rows count the header line.
- **Frame.** The marker image `<name>L.jpg` of Tradescantia and Callisia is white with a black dot per stoma
  and has its image's size: its mean under the points of its table is 0.6 to 1.5 of 255 (checked on `tzn1`,
  `tzn2.0`, `tzn5`, `callisia1`, `CO2H1`), against 240 to 253 over the image, with x or y mirrored, or moved
  40 px; one pixel to either side is as dark, so the dots are a few pixels wide and the pixel `floor` gives is
  inside them. Ctenanthe has no marker images: rings drawn at its points on `cala24h2.110x.jpg` and
  `cala4h3.210x.jpg` lie on the stomata, and its first column reaches 2548 on images 1920 high, so it is x.
- **Harness.** `smoke` ok from an empty cache: 8,253,275 bytes; warnings only (the record gives the labels no
  dtype). `crop --n 8` made 8 crops, four placed on an annotation; `preview` drew them. `verify` on the
  issue's record block reports only `crop.json has no licence` for each crop: that block has no `license`.
- The Ctenanthe images carry a burned-in scale bar (`100 µm`, red, lower right), which is part of the raw.
  It measures about 290 px, which agrees with the 347 nm per pixel the Zenodo page states for that species;
  the record leaves `voxel_size_nm` null because the species differ, and the files state none.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
