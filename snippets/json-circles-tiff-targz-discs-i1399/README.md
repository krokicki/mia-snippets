# json-circles-tiff-targz-discs-i1399

A label only. Reads the circle files of a gzip-compressed tar archive that keeps, beside every image
`<folder>/<stem>.tif`, a `<folder>/<stem>.json` with that image's circles, and draws each circle as a filled
disc on the image's pixel grid, as per-image instance ids. The images themselves are read by
`tiff-targz-page-glob-krokicki-128`; this snippet takes the same url and the same `members`, so plane `k` of the
label is the circle file of plane `k` of that raw.

Written for Zenodo record 20639196 (synthetic "punch hole" images and real dPCR droplet images for circle
detection). The JSON label readers that existed take zip members or an HTTP directory; a tar.gz has no members
to `io`.

## The format

```
./dataset_dPCR_processed_origin_zenodo/022d48ee-...-27438cb3c7e1.json     the circles
./dataset_dPCR_processed_origin_zenodo/022d48ee-...-27438cb3c7e1.tif      the image, 2208 x 2752 uint8
```

```json
{"domain": {"width": 1.0, "height": 0.8023255813953488},
 "camera": {"model": "local mean intensity", "resolution": [2752, 2208], "noise": 0.0},
 "circles": [{"centre": {"x": 0.24709302325581395, "y": 0.6758720930232558}, "radius": 0.04796511627906977,
              "uncertainties": {"x": NaN, "y": NaN, "r": NaN}, "RMSE": NaN}, ...],
 "summary": {"mean_radius": 0.0478669076052797, "std_radius": 0.00037221099790273363}}
```

`domain` is the size of the image area in the units of the circles, `camera.resolution` is `[width, height]` in
pixels, and a circle is a centre and a radius in domain units. `uncertainties`, `RMSE`, `summary` and the other
`camera` keys are not used (the real sets write `NaN` there, which is read).

## What it returns

- **URL.** One url: the archive's plain url, as the raw's reader takes it. A zip-style `url::glob` raises.
- **Planes.** The TIFF members that `params.members` matches (default: every member named `.tif` or `.tiff`),
  one per `z` plane, in the order of `tiff-targz-page-glob-krokicki-128`: by full member name, runs of digits
  compared as numbers. `z` is dropped when there is one member. The array is `zyx` (`yx`), `uint16`, on the grid
  of the first TIFF: ImageLength x ImageWidth of its first directory.
- **Pairing.** The circles of a TIFF are those of the member with the same name ending in `.json` instead of
  `.tif` / `.tiff` (same folder, same stem).
- **Units to pixels.** One domain unit is `f = image width / domain.width` pixels, the width being the TIFF's
  own (2752 / 1.0 in the example); no constant is built in. `x` runs along the columns from the left edge. `y`
  runs **up from the bottom edge**: a centre lies at column `x * f` and row `(domain.height - y) * f`, where
  pixel (row `r`, column `c`) covers `[c, c + 1) x [r, r + 1)`, so its centre is `(c + 0.5, r + 0.5)`. The files
  do not state the direction of `y`; it is measured (below).
- **Values.** A pixel of a disc holds the 1-based position of its circle in the file's `circles` list. Ids
  restart in every plane. 0 is no circle.
- **Disc.** A pixel belongs to a disc when its centre is no further from the circle's centre than the radius.
  A disc that passes the image border is cut there.
- **Overlaps.** A pixel that lies in several discs goes to the one with the least *power*, its distance to the
  centre squared less the radius squared (the earlier circle when equal). Two crossing discs are thereby cut
  along the straight line through the two points where their circles cross, and each keeps its side: the flat
  wall between two droplets pressed together. The result does not depend on the order of the list.
- **Region reads.** `read` draws the region it is asked for from the circles that reach into it; a pixel's value
  depends on the pixel alone, so a region is the same pixels as that cut of the whole plane. A box of several
  planes is drawn plane by plane.
- **Access.** `plane`. `open_array` inflates the archive once, front to back, by range reads through `io.open`
  (an archive that cannot be read by range is staged whole with `io.fetch`). Of the inflated stream it keeps
  the circles of the JSON members and reads each chosen TIFF's header and first directory; nothing else is
  held and no pixel is decoded. A read then fetches nothing. An array opened again in the same job with the
  same params does not inflate the archive again. The compressed bytes are the ones the raw's reader fetches,
  so a job that reads both pays for the archive once.
- **Voxel size.** `None`: the TIFFs carry no resolution and the domain is normalised. (DATASETS.md gives 1 pixel
  = 0.44019 um for the real dPCR images only.)

## Params and how each is chosen

Neither needs `harness describe`: both are the raw's.

| param | how it is chosen |
|---|---|
| `members` | the value the raw's binding gives `tiff-targz-page-glob-krokicki-128`, e.g. `'*.tif'`: a glob over the full member names (`fnmatch`, case-sensitive, `*` also crosses `/`) that picks the **TIFF** members, or one member's full name. Default: every `.tif` / `.tiff` member. A glob that matches nothing raises with the archive's files listed by folder, `.tif` and `.json` apart. |
| `count` | only where the raw sets it, to the same number: the first `count` matches in archive order are the planes. |

## What it does with a file that does not fit

All of it is checked at open, so smoke reports it, each as a `ValueError` naming the archive and the member:

- **A chosen TIFF without a `.json` beside it** raises with the count, the first names and the archive's files by
  folder: an empty plane would say that the image holds no circle. Narrow `members`, for the raw as well.
- **A JSON that is not such a file** (not JSON, no `domain` with a positive width and height, no list
  `circles`) raises and says which keys it holds. A JSON beside a TIFF that no plane needs does not fail the open.
- **A circle without a finite centre `x`, `y` and radius, or with a radius of 0 or less** raises with its number
  and what it holds; a circle is never left out.
- **`camera.resolution` that is not the TIFF's width and height** raises: the circles were written for other
  pixels. A file without `camera.resolution` is read.
- **A domain whose width and height do not scale alike** (`width / domain.width` and `height / domain.height`
  more than 0.1 % apart) raises: a circle of the domain would be an ellipse on the image.
- **A circle that lies wholly outside the image** raises: the units are not the domain's. One that reaches in
  is drawn and cut.
- **TIFFs of different sizes**, **a member name that occurs twice**, **a `members` match that is not named
  `.tif` / `.tiff`**, a member that is not a TIFF, an archive that is not gzip or not a tar, or is cut short:
  each raises.

## Known limits

- The direction of `y` (up) and the origin (the image's bottom-left corner) are measured on this record, not read
  from the files; a set that writes the same keys with `y` down would be drawn mirrored. There is no param for it.
- The real sets' circles seem to lie about half a pixel up and left of the droplets as the `processed` images
  show them: moving the label one pixel right or down leaves its Dice with the image as it is, one pixel left
  or up lowers it (below). The `origin` centres and radii are whole numbers of pixels, so they were probably
  counted from pixel centres. Coordinates are used as written; the synthetic sets show no such offset.
- A disc is the annotated circle, not a segmentation. Neighbouring droplets are cut by a straight line where
  their circles cross.
- A disc that lies wholly inside a larger one may get few pixels or none under the power rule, and a circle
  smaller than a pixel (radius under 0.71) may hold no pixel centre; its id is then absent from the plane.
  Neither occurs in the record (no circle contains another; the smallest radius is 5.8 pixels).
- The grid is the first directory of each TIFF; the raw's `page` and `dtype` params have no meaning here.
- The whole archive is inflated at open, whichever planes are read (a tar.gz has no index): 300 MB of inflated
  stream per archive of the record, about a second, 2.3 to 84 MB of compressed bytes. With `count`, the scan
  ends at the count-th TIFF once its JSON was seen.
- At most 65,535 circles per image, and JSON members of at most 64 MiB.
- No class output: a file has one kind of object.

## Example

`examples/zenodo-20639196-dpcr-droplet-circle-detection.yaml`: `dataset_dPCR_processed_origin_zenodo.tar.gz`,
the one archive whose url the record states (50 processed real dPCR images, 3,538 circles). All ten archives of
the record were downloaded and read through this snippet with `members: '*.tif'` while testing:

- **Layout.** Every archive: one folder, 50 TIFFs and 50 JSONs, every TIFF paired. All 500 TIFFs are 2208 x
  2752 (the first of each archive: uint8, uncompressed, its directory at byte 8); all 500 JSONs state domain
  1.0 x 0.8023255813953488 and resolution [2752, 2208]. 33,173 circles, 30 to 165 per image, radii 5.8 to 248
  pixels (median 116 to 140 by archive). No value is missing or non-finite, no centre lies outside its image,
  445 discs of the real sets pass the border.
- **Order.** In each archive the planes are the members in the order `tiff-targz-page-glob-krokicki-128` gives
  them with the same `members` (compared name by name).
- **The drawing.** Three planes of each archive, read whole, equal pixel for pixel a drawing written
  independently (every pixel against every circle), and every circle has pixels in them. 1,200 region reads
  (offsets, steps, reversed slices, single rows and columns, negative indices) equal the same cuts of the plane.
- **Overlaps.** The synthetic circles touch and never cross. In the real sets neighbours cross by a median of 4.8
  to 6.3 pixels (33 at most), in 7,199 to 8,479 pairs per archive; 0.6 to 1.0 % of the labelled pixels lie in two
  discs (three planes each). No circle lies inside another.
- **Placement, synthetic** (`b_train`, `b_test`, `c_test`; three planes each, as for the sets below): Dice of label > 0 with image > mid-grey 0.9999 as
  drawn; 0.53 to 0.64 with the label mirrored in y, in x or rotated by 180 degrees; 0.9952 to 0.9959 moved by
  one pixel in any of the four directions, alike in all four, so the half-pixel convention is the files'. Blurred
  sets: 0.9914 to 0.9986 as drawn, about 0.6 mirrored.
- **Placement, real processed**: Dice 0.9975 (origin) and 0.9973 (regression) as drawn, 0.79 to 0.82 mirrored;
  0.9973 to 0.9975 one pixel down or right, 0.9940 to 0.9945 one pixel up or left (the half pixel of the known
  limits).
- **Placement, real raw** (grey 17 to 50, the droplets bright with a dark rim): the mean grey of the image less
  that on the disc outlines is 7.4 (origin) and 6.4 (regression) as drawn and -0.2 to -0.7 mirrored in y, in x
  or rotated; as drawn is the highest on each of 13 planes per archive. An overlay shows each outline on the
  rim of a droplet.
- **Other files**, on archives built for the test: BigTIFF, big-endian, compressed, multi-page, OME and ImageJ
  TIFFs, a TIFF with its directory behind the pixels, a JSON behind its TIFF, an archive of two gzip streams, a
  server without Range (at open and at the first read), and each error above.
- **Harness.** `harness smoke` passes on the example (raw and label `[50, 2208, 2752]`, 2,261,741 bytes
  fetched); `harness describe --binding` finds one 4-connected component for every id on its five planes;
  `harness crop --n 4` writes four crops; the overlay looked at lies on the droplets' edges.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding cannot name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
