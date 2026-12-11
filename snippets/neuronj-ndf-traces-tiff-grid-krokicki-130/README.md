# neuronj-ndf-traces-tiff-grid-krokicki-130

A label only. Draws the tracings of a **NeuronJ data file** (`.ndf`) onto the grid of the **single-page TIFF**
they were traced on, as a `yx` instance label: one id per tracing, 0 everywhere else. Written for the corneal
subbasal nerve plexus mosaics of figshare collection 3950197, where a mosaic `<subject><eye>_m<n>.tif` (grey,
uint8, 543 x 475 to 4519 x 5667 pixels) has its manual nerve tracing in `<subject><eye>_m<n>.ndf`.

NeuronJ (an ImageJ plugin) saves the tracings of `<image>.tif` as `<image>.ndf`, a text file of one value a
line:

```
// NeuronJ Data File - DO NOT CHANGE
1.4.2                              the NeuronJ version that wrote the file
// Parameters                      8 numbers, NeuronJ's settings; not read
// Type names and colors           11 types: a name line and a colour number line each (Default, Axon, ...)
// Cluster names                   11 names (Default, Cluster 01, ...)
// Tracing N1                      one block per tracing
1                                    its id
0                                    its type, a number into the 11 types
0                                    its cluster, a number into the 11 clusters
Default                              its label, free text
// Segment 1 of Tracing N1         a tracing is a chain of segments
224                                  x of the segment's first vertex
123                                  y of the segment's first vertex
229                                  x of the second, ...
124
// Segment 2 of Tracing N1
244
...
// End of NeuronJ Data File
```

A tracing is a centre line, not an area: the label says which pixels a traced nerve's centre line passes
through, not how wide the nerve is, and 0 means "no tracing here", not "no nerve".

## Urls

Exactly two, told apart by their first bytes, so in either order; plain urls, no globs:

- **one single-page TIFF**, the image the label pairs with (TIFF magic in its first 4 bytes). It is read for
  its height and width only (`ImageLength`, `ImageWidth` of its one page), never a pixel. The `.ndf` does not
  state the size of its image, so the label cannot be made without it. Give the url of the raw array.
- **one `.ndf`** (text whose first line starts `// NeuronJ Data File`).

One pair is one array: images differ in size, so several traced images are several raw and label entries of a
binding, each label with its own TIFF. The error of a wrong set says how each url was read.

Which `.ndf` belongs to which TIFF is in the file names (the same stem), which a url need not show (figshare
urls are numbers). The snippet checks what it can: **a vertex outside the grid refuses the pair**, with the
extent of the tracings and of the grid. It cannot tell a tracing of another image that happens to fit.

## What is drawn

- A vertex `(x, y)` is the pixel in column `x`, row `y`, both counted from 0. No param changes this. Neither
  file states it; it was measured on three mosaics (below).
- Every vertex holds the id of its tracing, and so does every pixel on the straight line between two
  successive vertices of one segment: one pixel at each step along the line's longer axis, the nearest to the
  line on the other axis (a pixel exactly midway between two goes to the higher coordinate, so a line drawn
  from either end marks the same pixels). The line is one pixel wide and 8-connected: its pixels touch by
  an edge or by a corner. NeuronJ stores a vertex every few pixels (at most 5 apart in every file seen), so the
  lines are short and the polyline follows the nerve.
- Segments are not joined to each other. In the files seen every segment starts on the last vertex of the
  segment before it (0 exceptions in 96,923 segments), so a tracing is one connected line; a file that leaves
  a gap between two segments gets the gap.
- The id is the tracing's own, the number after `N` (`// Tracing N34` is 34). The numbers have gaps: the
  tested file has 25 tracings numbered 1 to 34. uint16; an id outside 1..65535, one given twice, or one that
  differs from its `// Tracing N<k>` line is refused.
- Where two tracings share a pixel **the higher id keeps it**. A branch starts on the nerve it leaves and
  nerves cross, so a tracing can be cut in two there, or lie wholly under higher ones. In every ninth file of
  the dataset (20 files, 6,184 tracings) 1.3 % of the marked pixels are claimed by more than one tracing and
  1,115 tracings are in more than one 8-connected piece; with the lower id on top it would be 1,020, and 47
  tracings instead of 6 would hold no pixel at all. Over 181 files 66 of 50,677 tracings hold no pixel. Use the
  label as "which nerve is here", not to count nerves.
- The type, cluster and label of a tracing, and the file's parameters, are read past and not used: every one
  of the 51,156 tracings of the dataset is type 0 (`Default`), cluster 0, label `Default`. A file that uses
  types (Axon, Dendrite, ...) is drawn the same way, one id per tracing; this snippet has no semantic mode.
- A tracing without a segment and a segment without a vertex draw nothing (the dataset has neither). A file
  without any vertex is refused: leave an image without tracings out of the labels.

## The array

| | |
|---|---|
| axes | `yx` |
| shape | height, width of the TIFF's page |
| dtype | uint16 |
| voxel size | none: the `.ndf` holds pixel coordinates and no pixel size, and the label takes none from the TIFF |
| access | `plane`: the tracings are read at open, so a read costs no bytes |

`open_array` reads the TIFF's page directory and the whole `.ndf` (the largest of the dataset is 398 kB) and
works out the marked pixels; `read` paints the region it is asked for.

## Params

None. Nothing has to be looked up in `harness describe`: the snippet takes what it needs from the two files and
its errors say what a file holds (NeuronJ version, number of tracings, their ids and types, the extent of the
vertices against the grid).

## Refused

- urls that are not exactly one TIFF and one text file; a TIFF with more than one page; a text file that is
  not a NeuronJ data file (its first line is shown).
- a file that is not laid out as above: a missing section, other than 11 types and 11 clusters, a tracing
  header without its four lines, a coordinate that is not a whole number, a segment with an odd number of
  coordinate lines, a segment headed for another tracing, a file that does not end with
  `// End of NeuronJ Data File` (cut short) or has text after it. The line number is in the error.
- a vertex outside the grid; a file without a vertex.

## Tested on

`figshare-c3950197-corneal-sbp-mosaics-nerve-tracing`: mosaic `4OD_m8.tif` (uint8, 475 x 1051) and
`4OD_m8.ndf` (NeuronJ 1.4.2; 25 tracings with ids 1 to 34, 105 segments, 1,036 vertices, x 224..1023,
y 6..426).

- `harness smoke` passes: raw and label are both `[475, 1051]`. The label holds the 25 ids on 4,402 pixels
  (0.9 % of the plane).
- The mapping, measured on the mosaic: its mean grey value under the label is 161.4, against 122.7 over the
  imaged area (nerves are bright). With the label moved by one pixel it is 159.6 / 158.9 (x -/+) and
  152.3 / 153.1 (y -/+), by two pixels 155.0 / 154.1 and 137.6 / 138.9, mirrored in x 126.8, in y 126.0. No
  marked pixel lies on the mosaic's empty border (value 0).
- The same on two more mosaics of the collection, fetched whole with their `.ndf` (not bound):
  `4OS_m1` (2777 x 2849, 208 tracings) 157.8 under the label, 152.2 / 151.6 one pixel aside in x and
  152.4 / 152.3 in y, 82.8 and 99.3 mirrored; `35OS_m1` (3662 x 3470, 893 tracings, the largest `.ndf`) 167.0,
  158.0 / 157.7 in x and 163.3 / 163.1 in y, 88.1 and 92.5 mirrored. On all three the unmoved label is the
  brightest of the 25 positions within two pixels.
- The drawing equals an independent pixel-by-pixel rasteriser on this file, and region reads equal slices of
  the whole plane.
- 21 of the 25 tracings are one 8-connected piece; ids 3, 10, 11 and 16 are cut where a higher id crosses
  them. `harness describe --binding` counts 4-connected components, and a diagonal one-pixel line is many of
  those (median 40 per id here): that is the line's connectivity, not a sign of semantic ids.

All 182 `.ndf` files of the collection were parsed (not through the harness): all are version 1.4.2 with the
same parameters, type and cluster names; 51,156 tracings (ids up to 1,087 in a file), 96,923 segments,
2,359,272 vertices. For 181 of them the first header of the mosaic of the same name was read too: each states
an uncompressed grey uint8 image, 543 to 4519 wide and 475 to 5667 high, that holds every vertex of its
tracing. The remaining one (`75OS_m1.tif`) redirects to `s3-eu-west-1.amazonaws.com`, not to the host the
others are served from, and was not read.

## Limits

- One image and its `.ndf` per array; no z, no glob.
- Only `.ndf` files of version 1.4.2 have been seen. Other versions are read by the same section lines and
  refused where they do not fit; the per-tracing text exports of NeuronJ (`<image>.N<k>.txt`) are another
  format, read by `jpeg-neuronj-traces-zip-glob`.
- The grid comes from a TIFF. An image in another format needs another snippet.
- Tested over plain HTTP urls only.
