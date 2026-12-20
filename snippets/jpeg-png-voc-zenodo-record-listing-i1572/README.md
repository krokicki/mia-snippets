# jpeg-png-voc-zenodo-record-listing-i1572

Reads the loose JPEG and PNG images of a Zenodo record as one array, one image per z plane, and the Pascal VOC
XML boxes that belong to them as a label array on the same planes. It is for a deposit of hundreds of single
files: Zenodo serves no directory index (`https://zenodo.org/records/<id>/files/` answers 404), so no glob url
can stand for them, and a binding cannot name them one by one from a record that gives them as patterns.

## The url

One url, the record's JSON as Zenodo's API gives it: `https://zenodo.org/api/records/<id>`. Its `files` list
names every file of the deposit (`key`) and the url of its bytes (`links.self`,
`https://zenodo.org/api/records/<id>/files/<key>/content`). The snippet fetches it once, whole (`io.fetch`; the
host answers it with 200 and ignores Range), and reads every file from the url the listing gives for it. All of
it is on the record's host, `zenodo.org`.

A raw array and its label arrays take the same url.

## Params and how each is chosen

None of them needs `harness describe`: what a param may be is in the error the snippet raises without it.

- **`files`** (every array): an `fnmatch` pattern, case-sensitive, over the listing's file names. It chooses
  the **images**; the planes are its matches sorted by stem (the name without its extension, as text), those
  that `size` and `without_xml` leave. Bound without it, or with a pattern that matches nothing, the error lists
  what the record names: the names grouped by shape (each run of digits written `#`), with the number of files
  and the first and last name of each group,

  ```
  '#.#.jpg' (321: '1000000.000.jpg' to '1000038.453.jpg'); '#.#.xml' (321: ...); '#_#.jpg' (101: '2_583.jpg' to
  '2_683.jpg'); '#_#.xml' (101: '2_587.xml' to '2_687.xml'); ...
  ```

  A label array takes its raw's pattern, not a pattern for the XMLs. A pattern that matches an image and its
  XML (`2_*`) raises.
- **`size`** `[height, width]`: needed where the chosen images are of more than one size. The array is then the
  images whose XML states that `<size>`; one array per size. Open reads the XML of every chosen image, so the
  snippet knows the sizes itself: a `size` that no XML states (or `size: [1, 1]` to ask) is answered with all of
  them,

  ```
  params.size [1, 1] is the <size> of no XML. The <size> (as [height, width]) of the XMLs of the images that
  params.files '*.jpg' chooses: [384, 512] (279 file(s), the first 1000000.114.jpg); [720, 1280] (108 file(s),
  the first 1000000.000.jpg); [512, 640] (24 ...); [2160, 3840] (7 ...); [324, 508] (1 ...)
  ```

  Left out, the array is all chosen images and no XML is read for their sizes: the first file gives the shape,
  and a file of another size raises when its plane is read, naming itself, its size and this param. Leave it out
  only where the images are known to be of one size.
- **`without_xml`**: how many of the chosen images have no `<stem>.xml` in the listing. They are left out of
  the array (raw and labels alike, so the planes agree). A label array, and any array with `size`, raises when
  the number is another, says the number to set and names the images. A raw array with neither `size` nor
  `without_xml` asks for no XML and takes every chosen image.
- **`count`**: the number of planes the array must have, after `size` and `without_xml`. `smoke`'s `shapes`
  gives it, and so does the error of a wrong count. With it a record whose listing changed fails at open instead
  of shifting z. Raw and labels take the same.
- **`boxes`** (label arrays): `instance` or `semantic`, see below. Leave it out for the images.
- **`classes`** (label arrays, needed with `boxes`): the object `<name>`s in class id order. With `size`, a
  missing list or an unlisted name raises at open with every name that the XMLs of the chosen images use, of
  every size, and their object counts, so one list gives the arrays of all sizes the same ids. Without `size`
  the error gives the names of the first XML, and a later XML with an unlisted name raises when its plane is
  read. Add a name after the ones the list has, so their ids stay.

Raw and labels of one array take the same url, `files`, `size`, `without_xml` and `count`.

## Images

A file is decoded by what its first bytes say it is, never by its name: PNG data in a file named `.jpg` is read
as the PNG it is, and JPEGs and PNGs may be mixed in one array.

- **JPEG**: 8 bits, one component (grey) or three (decoded by libjpeg to RGB).
- **PNG**: 8 or 16 bits, grey or RGB. An alpha sample (colour types 4 and 6) is dropped where it is opaque in
  every pixel of the file; a file with any other alpha value raises, since what it shows depends on what it is
  laid over.
- An RGB file is three `c` planes, `zcyx` with c = R, G, B; a grey file is `zyx`. The values are the stored
  ones; nothing is scaled, converted to grey or resampled.
- `dtype` is the first file's (`uint8`, or `uint16` for a 16-bit PNG). `voxel_size_nm` is `None`: a PNG's
  `pHYs` and a JPEG's density are print sizes.

**An array has one shape, so one array holds the images of one size**, chosen by `size`. With `size` every
image is checked against the `<size>` of its XML when its plane is read (the first at open), and one that
differs raises: the planes are chosen and the boxes placed by `<size>`. Without `size` the shape is the first
file's (its header; nothing is decoded at open), and a file whose height, width, number of samples or sample
type differs raises when its plane is read:

```
c652aa73d1f3827c5510ba38d886681.jpg (plane 321): 8-bit RGB with alpha PNG data of 324x508 (height x width) with 3
sample(s) of uint8, but the array's first file, 1000000.000.jpg, is 720x1280 with 3 of uint8. An array has one
shape. Where the images have XMLs, set params.size ...
```

## Boxes

With `boxes` the array is the label of the images that `files` chooses: the annotation of `<stem>.<ext>` is the
file `<stem>.xml` of the same listing; an image that has none is left out and counted by `without_xml`. An XML
that has no image is not a plane: nothing chooses it. An XML is a Pascal VOC `<annotation>` as labelImg writes it: `<size>` with `<width>` and `<height>`,
and per `<object>` a `<name>` and a `<bndbox>` of `xmin`, `ymin`, `xmax`, `ymax` in pixels.

- The plane is `zyx`, `uint16`, on the grid `<size>` states, 0 where no box is. An XML without objects is an
  all-background plane.
- `boxes: instance` fills each box with its 1-based object number in its file; ids restart in every plane.
  `boxes: semantic` fills it with the 1-based position of its `<name>` in `classes`.
- A box covers the pixels `[ymin, ymax) x [xmin, xmax)`: labelImg stores the corners of the drawn rectangle in
  0-based image coordinates, so the far corner is exclusive (as `tiff-jpeg-voc-zip-glob` and
  `png-voc-zip-sizes-i483` paint them).
- Boxes are painted largest first, so where two overlap the smaller one is on top (file order breaks ties). An
  overlapped pixel carries one value.
- A box that reaches past the image is cut to it; one that keeps no pixel, or has a corner that is not a whole
  number, raises. So does an XML with a `DOCTYPE` or entity declaration, or a root other than `<annotation>`.
- `<filename>`, `<path>`, `<folder>` and `<depth>` are not read: they describe the file the annotator had (here
  a `.png` on a desktop), not the deposit's.
- With `size` the label's shape is that size, and its raw checks each image against it. Without `size` the
  `<size>` of the first XML is the label array's shape and an XML with another `<size>` raises when its plane is
  read; the harness refuses a label whose shape is not its raw's, and each raw plane is checked against the raw's
  shape, so an XML whose `<size>` is not its image's size does not pass unnoticed.

**The labels are boxes, not masks.** The array says where a box was drawn, not where an object's outline is.

## What is read when

`access` is `plane`: a plane is one image file, fetched whole (`io.fetch`) when a region of it is read; the last
plane built is kept, so its three `c` planes decode the file once. `open_array` fetches the listing and

- with `size`: the XML of every chosen image (`io.read_many` where the harness has it, else one `io.fetch`
  after the other) and, for a raw, the first image, of which only the header is parsed. A label then reads
  nothing more: its planes are painted from the XMLs that open read;
- without `size`: the first file of the array only (the first image's header, or the first XML); a label
  fetches the XML of a plane when the plane is read.

A file costs two requests (its HEAD and its GET).

## Known limits

- **`size` costs two requests per chosen image at every open**, against Zenodo's rate limit, which every job at
  one address shares (133 requests a minute when this was written: some seven minutes for the 419 XMLs of the
  example's record, once per job; the arrays of a binding share what the job has read). The listing gives names
  and byte counts only, so there is no cheaper way to learn the sizes; where the images are of one size, leave
  `size` out and nothing but the first file is read at open.
- Without `size`, sizes and class names beyond the first file are checked at `read`, not at open.
- Sizes are taken from the XMLs, so an image without an XML cannot be chosen by `size`; bind such images as a raw
  array of their own, with a `files` that matches them alone and no `size`.
- z is the files sorted by stem as text. It is an order of names, not of acquisition and not a depth: the snippet
  presents no time axis, and a series whose frames must come in the order they were taken is not for it.
- The listing is taken as the whole deposit. A record whose `files` the API cuts short would lose planes; `count`
  pins what the binding saw.
- A restricted or embargoed record lists no files and raises.
- No palette PNG, no PNG of 1, 2 or 4 bits, no PNG with a `tRNS` transparency chunk, no 12-bit or four-component
  (CMYK) JPEG, no TIFF. Each raises and says what the file is.
- A JPEG with an Exif orientation of 2 to 8 raises: a viewer shows it turned, labelImg draws on the turned
  picture, and this snippet turns neither pixels nor boxes. A PNG's `eXIf` chunk is not read.
- More than 65,535 objects in one XML, or classes in the list, raise.

## Example

`examples/zenodo-7714497-celegans-microfluidic-yolo-boxes.yaml`: 423 frames of *C. elegans* in microfluidic
chips with labelImg boxes of two classes, as 846 loose files of one Zenodo record. All 423 images are named
`.jpg`; 322 of them hold PNG data, one of those with an alpha sample. The images are of five sizes, mixed within
one naming scheme, so the binding has five raws, one per `size`; four images have no XML (`without_xml: 4`).
