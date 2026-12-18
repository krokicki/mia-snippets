# dicom-slice-stack-zip-i863

Reads a **stack of single-frame grey DICOM files, one file per z plane**, as one array: the image as the files
store it, or, with `values`, a label made of the stored values the binding names. The catalog's only other
DICOM snippet (`dicom-burned-mask-zip-glob-krokicki-139`) derives a mask by comparing each DICOM file with a
raw TIFF slice; this one reads what the DICOM files hold, for the raw and for masks stored as masks.

- **URLs.** Each is a plain file, a zip member `<zip url>::<member>`, a zip member glob `<zip url>::<pattern>`
  or a glob over an HTTP directory index `<dir url>/::<pattern>` (`fnmatch` syntax; `*` also crosses `/`),
  expanded with `io.expand`. A zip glob that matches nothing, and a member that is not there, raise and list
  the zip's folders with their file counts, spelled as the zip's index spells them.
- **Plane order.** The urls in the order the binding gives them; a glob's matches in the order of the numbers in
  their names (`img_2` before `img_10`; with zero-padded numbers that is the order by name). The file names are
  all that orders the planes: no file is opened to sort them.
- **Values.** Without params, the stored values in the files' own integer dtype (8, 16 or 32 bits, unsigned or
  signed by PixelRepresentation). RescaleSlope and RescaleIntercept, a window, BitsStored and MONOCHROME1's
  inverted display are not applied, and the pixels stay in the files' row and column order whatever
  ImageOrientationPatient says: a raw and a mask written on one grid stay pixel on pixel.
- **A label (`values`).** Each listed stored value becomes its 1-based place in the list, stored 0 stays 0, and
  the array is `uint8` (`uint16` for more than 255 values). A pixel holding any other value raises at `read`
  and names the values of the region read with their pixel counts, so a class nobody looked at is not passed
  on as background.
- **Axes.** `zyx`, or `yx` with one file.
- **Voxel size**, from the files, in nm. `y` and `x`: PixelSpacing (mm between rows, mm between columns). `z`:
  the distance between the first and the last file's ImagePositionPatient along the planes' normal (the cross
  product of ImageOrientationPatient's two directions), divided among the planes between them. **Not
  SliceThickness**: that is how thick a slice is, not how far apart the files are, and in the example it is a
  quarter of the spacing. An axis the files do not state is left out (`None` when none is stated).
- **Every plane lies where the voxel size puts it.** `read` checks each plane's own ImagePositionPatient
  against its place in the order: more than a tenth of the plane spacing off raises. A file missing from the
  series, files of two series under one glob, or names that do not sort as the planes lie are refused instead
  of read as evenly spaced planes. Stacks whose files carry no position are read without the check and report
  no `z` size.
- **Access.** A file that can be read by range (a stored zip member, a plain url) costs the first 64 KiB for
  its header and the rows of the box: `chunk`. A deflated zip member, or a file on a server without Range,
  raises `NeedsFetch` and is staged whole with `io.fetch`, once, and the rows are then read from the staged
  file: `plane`. `open_array` lists the files and reads the header of the first and of the last file (for a
  deflated member, the file); it reads no other file.
- **DICOM, parsed here.** No DICOM package is on the allowlist, so the snippet reads the format itself with
  `struct` and numpy: a Part 10 file (128-byte preamble, `DICM`), the file meta group, then the data set in
  implicit VR little endian (1.2.840.10008.1.2) or explicit VR little endian (1.2.840.10008.1.2.1). Sequences,
  of defined or undefined length and nested, are skipped whole, so the pixel data of an icon inside one is not
  taken for the image's. It needs Rows, Columns and BitsAllocated (8, 16 or 32), one sample per pixel,
  MONOCHROME1 or MONOCHROME2, one frame, and pixel data of at least rows x columns values. Anything else
  raises and says what the file holds: another transfer syntax (compressed, deflated, big endian), a
  multi-frame or colour file, a DICOM file without an image, a file whose pixel data is cut short (with the
  number of whole rows it has), a plane of another size or dtype than the first, a file that is not DICOM.

## Params

- `values` (a label only; leave it out for the raw): the stored values that are the label's classes, a list of
  distinct whole numbers above 0, e.g. `[786]`. The binding's `reasons` say what each marks. To learn what the
  files hold, **set `values: []`**: a list that does not fit (empty, a value twice, not whole numbers, outside
  the dtype) raises at open and lists the values of the first, the middle and the last plane with their pixel
  counts, for the example:
  `plane 0 (mask_813_01_0000.dcm) holds 0 (8166359 px), 786 (36137 px); plane 34 (mask_813_01_0034.dcm) holds
  0 (8168901 px), 786 (33595 px); plane 67 (mask_813_01_0067.dcm) holds 0 (8166095 px), 786 (36401 px)`.
  A label shows as a few values on many pixels; an image as hundreds of values. A plane need not hold every
  listed value; a value met later that is not listed raises at `read` with the same kind of list. `harness
  describe` is not needed for it.

## Known limits

- One file is one plane. Multi-frame (enhanced) DICOM, colour, palette, compressed and big-endian files are
  refused.
- The order is by file name. InstanceNumber is not read, and ImagePositionPatient only checks the order: a
  series whose names do not sort as its planes lie is refused, not sorted.
- Evenly spaced planes only. A series with a gap or with varying spacing raises at the plane that is off; the
  binding leaves files out, or splits the series, with globs.
- A cut-short file inside a stack is found when its plane is read (or at open, if it is the first or the last
  file): a zip's index knows the files' sizes, but `io.list` gives a snippet their names only.
- PixelSpacing is taken as written. A writer's default (`1\1`) on files without a real calibration would be
  reported as 1 mm.
- Raw and label are paired by position in the two arrays, not by name: the binding gives both the same planes
  (the harness checks the shapes are equal). A label read with this snippet does not look at the raw.
- Stored zip members, plain urls, an HTTP directory glob, explicit VR, 8 and 32-bit and signed files, nested
  sequences, headers longer than 64 KiB, a missing plane, tilted planes and the refusals were exercised on
  files written for the test, over a local range server (15 tests); the real files are implicit VR, 16-bit
  unsigned, deflated members of one zip.

## Example

`examples/zenodo-21007683-human-vagus-nerve-microct-segmentation.yaml`: micro-CT of a human cervical vagus
nerve (Zenodo 21007683), one 12.4 GB zip of 3,602 DICOM files (GDCM-written, Modality CT, implicit VR little
endian, 2864 rows x 2864 columns of uint16, deflated members): five segments of the nerve, each a folder of
image files `source/<seg>/img/img_<seg>_01_NNNN.dcm` and a folder of mask files
`derivative/<seg>/mask/mask_<seg>_01_NNNN.dcm` (433 planes for segments 795 to 798, 69 for 813). The binding
reads segment 813, planes 0000 to 0067, raw and label, both `zyx` (68, 2864, 2864).

What the files showed while testing, all read from the real zip:

- **The files are every fourth slice of the scan, so z is 25.72 µm, not 6.43 µm.** From one file to the next
  InstanceNumber falls by 4 (1729, 1725, ... in every segment) and ImagePositionPatient moves 0.02572 mm in z,
  while SliceThickness says 0.00643 mm and PixelSpacing `0.00643\0.00643`. The arrays report
  `{z: 25720, y: 6430, x: 6430}` nm. The record gives 6430 nm for z, taken from SliceThickness.
- **One mask file is cut short.** `derivative/813/mask/mask_813_01_0068.dcm`, the last plane of segment 813,
  is 6,291,494 bytes: its header says 2864 x 2864 and its pixel data is 6,289,854 bytes, 1,098 whole rows,
  all 0. By the sizes in the zip's index it is the only DICOM member that is not a whole image. The snippet
  refuses it at open (it is the last file of the glob) and says so; the binding leaves plane 0068 out of raw
  and label with two globs each (`..._00[0-5]?.dcm`, `..._006[0-7].dcm`).
- **A mask file holds 0 and one other value, and the value is the segment's, not a class's.** All 68 mask
  planes of segment 813 hold 0 and 786 (32,521 to 36,590 pixels of 786 a plane, 0.40 to 0.45%; no plane is
  empty). Seven planes spread through each other segment (0000, 0072, ... 0432) hold 0 and one value each:
  2069 in 795, 1230 in 796, 1418 in 797, 1404 in 798. So the masks are one class per segment under a number
  that changes with the segment, and `values: [<the segment's number>]` gives id 1 for it in every segment.
  The other 426 mask planes of segments 795 to 798 were not read; a plane that holds something else raises.
- **What the value marks.** The README names "epineurium, endoneurium, and background classes", but no file
  holds two classes. Drawn over their raw planes (segment 813 plane 30, segment 795 plane 216), the marked
  pixels are the filled cross-sections of the bright, rounded fascicles; the tissue around and between them is
  unmarked. The binding calls the class endoneurium on that reading; nothing in the files names it. The
  epineurium is in the zip only as a surface mesh (`derivative/epineurium.stl`), which this snippet does not
  read.
- **Raw and mask are on one grid.** A mask file carries the InstanceNumber, ImagePositionPatient and
  PixelSpacing of the image file with its number, and the raw and mask folders of every segment hold the same
  numbers. In a 256 x 256 box of plane 30 the raw's mean is 424 under the mask and 136 outside it.
  ImageOrientationPatient is `-1\0\0\-0\-1\-0` in both; the pixels are returned in the files' order.
- **Stored values.** Raw planes hold 0 to about 650 (uint16); RescaleIntercept is -1024 (Hounsfield units),
  not applied.
- **Cost.** Every member is deflated, so a plane is one file fetched whole: about 6.8 MB for a raw plane
  (16.4 MB inflated), about 20 kB for a mask plane. `harness smoke` on the example fetched 14.2 MB (the first
  and last file of the raw and of the label, the zip's index).
- `harness crop --n 4`, `verify` and `preview` ran on the example: four crops, two of them placed on the
  label, the overlay's outline on the bright fascicle. `verify` reported only `crop.json has no licence`, which
  is the test record (the issue's Record block has no licence field), not the crops.

`harness smoke` warns that the label's dtype `uint8` is not the record's `uint16`: the record describes the
stored values, the snippet returns ids.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
