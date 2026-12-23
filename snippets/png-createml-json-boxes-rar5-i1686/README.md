# png-createml-json-boxes-rar5-i1686

Reads a box-annotated image set from **one RAR 5 archive at a plain URL**: PNG images, and for each image a JSON
file of its boxes in the same archive, as LabelImg exports them in its **CreateML** format. One array is either

- **the images** (no `boxes` param): one image per z plane, decoded with `imagecodecs`; an RGB PNG's samples
  are the c axis (`zcyx`, c = R, G, B), a grey PNG has none (`zyx`); `uint8` or `uint16` as the PNGs are; or
- **their boxes** (`boxes: instance | semantic`): for each of the same images, the boxes of its JSON filled on
  that image's grid (`zyx`, `uint16`, 0 = background).

Both take the same globs, so the images and their boxes are the same planes in the same order.

## The JSON files

What the files of the example hold (all 500 were read), and the only layout this snippet reads:

```json
[{"image": "L9_M2_C2.png", "verified": false, "annotations": [
    {"label": "Parasito", "coordinates": {"x": 708.93, "y": 1300.89, "width": 78.08, "height": 82.22}},
    {"label": "Parasito", "coordinates": {"x": 1541.26, "y": 1621.96, "width": 81.0, "height": 90.0}}]}]
```

- The file is a list of entries with the keys `image` and `annotations` (and `verified`, which is not used).
  LabelImg may keep several images in one file; the entry read is the one whose `image` is the **file name of
  the PNG the JSON is paired with**. None, or more than one, raises with the names the entries have.
- An annotation has exactly `label` (a string) and `coordinates`, and those exactly `x`, `y`, `width`, `height`:
  the **centre** of the box and its **size, in pixels** of the image, x to the right and y down from the top
  left corner (floats; LabelImg writes fractions of a pixel). Any other set of keys raises **with the keys the
  file has**; so do a number that is not finite, a box without area, and coordinates that are all at most 1
  (fractions of the image, which this snippet does not read).
- A file whose `annotations` list is empty is an **all-background plane**.
- The JSON states no image size: the planes' shape comes from the PNGs (`shape`).

## Params

- **URL.** One url, the archive. Its members are chosen by params, not by `::<member>` (a zip address, which
  raises).
- **`images`** and **`annotations`** (both needed by every array): `fnmatch` patterns over the full member
  names (case-sensitive, `*` also crosses `/`) for the PNGs and for the JSONs. Chosen from the archive's
  listing; left out, or matching nothing, the error lists the archive's folders by file extension as globs
  with counts (`'Base_Datos_Imagenes/EPVIEW_LC_S/L*/M*/*.png' (500 files in 100 folders)`).
  **Pairing:** a JSON belongs to the image of the same path below the folder each glob names (the glob up to
  its first wildcard, cut at the last `/`), without the extension: `.../Etiquetado_LC_T/L1/M1/L1_M1_C1.json`
  is the boxes of `.../EPVIEW_LC_S/L1/M1/L1_M1_C1.png`. The two globs must hold the same paths; otherwise open
  raises with the files that have no partner and how each side pairs. Nothing is paired by position.
  **Order:** the planes are the images in the natural order of their member names, runs of digits as numbers
  (`L2` before `L10`): the order `png-rar5-glob-i525` gives the same glob.
- **`shape: [height, width]`**: the size of every matched PNG. With it no header is read at open (an array of
  images reads its first image's, which says grey or RGB and the bit depth); each image is checked against it
  when its plane is read, of the images or of the boxes, and one of another size raises there. **Without it**
  open reads the header of every matched PNG (33 bytes each, nothing decoded) and opens at their size, or,
  where they differ, raises with every size and its file count. So `shape` is chosen from the record or from an
  open without it, and a binding states it to spare later jobs the headers (see Cost).
- **`boxes`**: `instance` fills each box with its **1-based number in its file's `annotations`** (ids restart in
  every plane), `semantic` with the **1-based position of its label's entry in `classes`**.
- **`classes`** (required with `boxes`): the labels whose boxes the array holds, as the `label` strings of the
  files. An entry may be a list of labels that share one id (`[Sobrelapado, Sobrelapados]`: two spellings of
  one class).
- **`ignore`**: the labels whose boxes are left out. **Every label the matched files use must be in `classes`
  or in `ignore`**, so no box is left out unseen. A box of an ignored label keeps its number: with
  `boxes: instance` the ids of a plane may have gaps.
  How they are chosen: open the array with `boxes` and no `classes`. The error lists every label the matched
  JSONs use, with its box count and the number of files that use it: `'Parasito' (7905 in 500), 'Desconocido'
  (1127 in 365), 'Sobrelapado' (397 in 210), 'Macrofago' (37 in 34), 'Sobrelapados' (2 in 1); 0 files have no
  box`. The same list comes with a label that is in neither param, in both, or that no file uses (labels are
  matched as written). What a label means is the record's to say.

No param needs `harness describe`: each is chosen from the archive's listing or from this snippet's own errors.

## How a box is filled

Pixel i spans i to i + 1, and a box covers the pixels **whose centres lie in it**: columns
`floor(x - width/2 + 0.5)` up to, not including, `floor(x + width/2 + 0.5)`, rows likewise, then cut to the
image. A box that keeps no pixel raises at open. Boxes are filled largest first (by `width * height`), so where
two overlap the smaller one is on top; file order breaks ties, the later box on top.

## What is read, and when

- **Listing**: from the copies of the headers RAR keeps at the archive's end (the quick open record, one range
  read; 2.3 MB for the example's 1,303 headers) or, without them, by walking the archive header to header.
- **At open of an array of boxes**: every matched JSON, in archive order (the example's 500 are 283 KB packed,
  beside each other), unpacked, checked against its CRC32 and parsed; `classes` and `ignore` are checked
  against all of them. The arrays of one binding share the listing and the parsed files.
- **At read**: an image is its member whole (a PNG is one deflate stream), checked against its CRC32 and
  against `shape`; the plane decoded last is kept. A plane of boxes is drawn from what open parsed and, with
  `shape`, costs its image's header: one 1 MiB block of the archive, already there when the image's plane was
  read in the same job. `access` is `plane` for both.
- **RAR 5** is unpacked here, since no RAR decoder is on the allowlist: stored members as they are, compressed
  ones (methods 1 to 5, compression version 0) through an LZ77 and Huffman decoder with the delta, x86 and ARM
  filters, the code of `jpeg-voc-boxes-rar5-i1144`. Refused, with the reason: encrypted archives or members,
  multi-volume archives, members packed solid, RAR 7 dictionaries, RAR 1.5 to 4 archives.
- A host that serves no ranges has the archive staged whole with `io.fetch`.
- **Voxel size**: `None`. The JSONs give none and a PNG's `pHYs` (here 96 dpi, a default) is not a calibration.

## Cost

`io` reads a remote file in 1 MiB blocks. With `shape`, opening an image array and a box array of the example
costs 2.4 MB (listing, JSONs, the first PNG header), and `harness smoke` 7.6 MB in all (plane 0 is a 5.9 MB
PNG). Without `shape`, each PNG header costs the block it lies in: 523 MB and 458 s for the example's 500
images (Zenodo limits requests; the blocks are asked for 256 headers at a time through `io.read_many`, adjacent
blocks in one request, and one at a time on a harness without it). A job whose byte cap is smaller than that
ends with `BudgetExceeded`; state `shape`.

## Known limits

- **One height and width.** Images of differing sizes are not placed on a canvas: open without `shape` raises
  with the sizes, and the globs must then choose the files of one size, one array per size. With a wrong
  `shape` the error comes from the read that meets the image, not from open.
- **The labels are boxes, not masks**: where a box was drawn, not the object's outline, and overlapping boxes
  hide each other (the smaller on top). Whether a binding may call that `instance` or `semantic` is a human's
  decision. Instance ids are numbers per file and restart in every plane.
- A box that reaches past its image is cut to it without a report (none of the example's does).
- Only the CreateML layout above. LabelMe, COCO, VOC-in-JSON and CreateML files in fractions raise, naming the
  keys found. A label is not trimmed or case-folded.
- PNG only: 8- or 16-bit grey or RGB. Palette, alpha and 1/2/4-bit PNGs raise, naming the kind; grey and RGB
  images cannot share an array. More than 65,535 boxes in a file, or entries in `classes`, raise.
- Tested on real data on one archive: stored RGB PNG members and JSON members packed with method 3, listed
  from a quick open record. The walk without that record, compressed image members, the filters and the
  `io.fetch` fallback are the unchanged code of `jpeg-voc-boxes-rar5-i1144` and `png-rar5-glob-i525` and were
  not exercised again here; grey and 16-bit PNGs, a harness without `read_many` and images of differing sizes
  were not met either. The JSON refusals were exercised on synthetic files.

## Example

`examples/zenodo-10850712-leishmania-smears-bbox.yaml`: `Base_Datos_Imagenes.rar` at zenodo.org (2.9 GB), 500
Giemsa-stained smear fields as stored 8-bit RGB PNGs of 1944 x 2592 under `EPVIEW_LC_S/L<n>/M<m>/` and one JSON
each under `Etiquetado_LC_T/L<n>/M<m>/`. Bound as one `zcyx` raw (500, 3, 1944, 2592) and one `boxes: instance`
label of the 7,905 `Parasito` boxes.

Measured and read while testing (2026-12-20, byte cap 5 GB a job):

- **Headers.** An open without `shape` read all 500 PNG headers: every one 1944 x 2592, 8-bit RGB.
- **JSONs.** All 500 unpack to their CRC32 and parse: one entry each, whose `image` is the paired PNG's file
  name; 9,468 boxes, 1 to 82 a file, no file without a box; centres within the image, widths 32 to 790 and
  heights 33 to 737 pixels; no box reaches past its image, none is without area.
- **Planes.** Every plane of three box arrays (instance of `Parasito`, instance of all five labels, semantic
  of four classes) equals a separate rasterisation of the JSON files (pixel centres tested against the box
  edges, written apart from the snippet): 1,500 planes, no difference. 2.4% of the pixels lie in a box and no
  box is hidden whole by the others. Image planes 0, 251 and 499 equal those `png-rar5-glob-i525` reads, and
  the two snippets order the 500 members alike.
- **By eye.** Box outlines drawn on plane 0 (`L1/M1/L1_M1_C1.png`) frame its amastigotes, so `x`, `y` are the
  centre of a box, not a corner.
