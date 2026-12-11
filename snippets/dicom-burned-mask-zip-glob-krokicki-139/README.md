# dicom-burned-mask-zip-glob-krokicki-139

A label only. Reads a set of **DICOM files that are copies of the raw slices with a label burned into the
pixels** as one binary mask array, one file per z plane. Such a file stores no mask: it is the raw slice again,
with the marked pixels overwritten by one or two fixed grey values (here a fill and a line around it), the way
a segmentation tool exports "the image with the region drawn on it". No catalog snippet reads DICOM, and a
reader that returned the stored pixels would return the picture, not the label.

- **The rule.** A pixel is `1` where the DICOM file's stored value differs from the same pixel of its raw slice,
  and `0` elsewhere (`uint8`). The raw slices are the single-page grey TIFF files `raw_urls` names; the snippet
  reads both files of a plane and compares them. The marks are returned as stored: nothing is filled, closed
  or cleaned.
- **Why the raw slice and not the values alone.** The burned-in values are ordinary grey values. In the example
  the raw stack itself holds one of them on 1,372 pixels in 769 of its 1,350 planes, scattered through bright
  tissue; a rule "pixels equal to the values" would mark those. Comparing with the raw slice marks exactly the
  pixels that were changed.
- **The check that makes the rule safe: `values`.** Every pixel that differs must hold one of the values the
  binding lists. A DICOM file that is another slice, a rescaled or filtered copy, or marked with a value nobody
  looked at differs in pixels holding other values, and `read` raises and names the values it found with their
  pixel counts, instead of returning the difference as a mask. `values` changes no pixel of the mask.
- **Pairing and order.** A DICOM file pairs with the raw file that has the same number in its name: the last
  run of digits before the extension, compared as a number (`endo_mask_rabbit0657.dcm` and
  `Vagus_Lugol_14_Rabbit_200902_1_0657.tiff` are both 657). Every number must have both files, and no two files
  of one kind the same number; otherwise `open_array` raises and names the numbers. The planes are in the order
  of the raw files as `raw_urls` lists them (a glob's matches sorted by name, several urls in the order given),
  which is the order `tiff-zip-glob-rgb` gives a raw array bound with the same urls. So label plane z is the
  mask of raw plane z even where the two name lists would sort differently.
- **URLs** (the binding's and `raw_urls`). Each is a plain file, a zip member `<zip url>::<member>`, a zip
  member glob `<zip url>::<pattern>` or a glob over an HTTP directory index `<dir url>/::<pattern>` (`fnmatch`
  syntax; `*` also crosses `/`), expanded with `io.expand`. A zip glob that matches nothing raises and lists
  the zip's folders with their file counts.
- **DICOM, parsed here.** No DICOM package is on the allowlist, so the snippet reads the format itself, with
  `struct` and numpy: a Part 10 file (128-byte preamble, `DICM`), the file meta group, then the data set in
  implicit VR little endian (1.2.840.10008.1.2) or explicit VR little endian (1.2.840.10008.1.2.1). Sequences,
  of defined or undefined length and nested, are skipped whole, so the pixel data of an icon inside one is not
  taken for the image's. It needs Rows, Columns and BitsAllocated (8, 16 or 32), one sample per pixel,
  MONOCHROME1 or MONOCHROME2, one frame, and pixel data of at least rows x columns values; PixelRepresentation
  says unsigned or signed. Anything else raises and says what the file holds: another transfer syntax
  (compressed, deflated, big endian), a multi-frame or colour file, a DICOM file without an image, a file cut
  short, a file that is not DICOM.
- **Stored values.** The comparison is of the values as stored. RescaleSlope and RescaleIntercept, a window,
  BitsStored and the patient orientation (ImageOrientationPatient, ImagePositionPatient) are not applied: a
  copy of the raw slice has the raw's values in the raw's pixel order, and a file where that is not so differs
  everywhere and raises. The DICOM file and the TIFF must have the same height, width and dtype.
- **Axes.** `zyx`, or `yx` with one file, as `tiff-zip-glob-rgb` does for the raw. **dtype** `uint8`, values
  0 and 1. **Voxel size:** `None`. The mask lies on its raw's grid, and the raw's snippet reports what the raw
  says. PixelSpacing is not read: in the example it is `1\1` (mm), a writer's default on a 6 µm scan.
- **Access.** `plane`: a plane is one DICOM file and one TIFF, each read whole (`io.open`; a deflated member
  or a server without Range raises `NeedsFetch` and is staged with `io.fetch`). `open_array` lists the files
  and reads the first DICOM file for its header; `read` fetches the two files of each plane it is asked for,
  and the last plane's mask is kept, so the crops of one plane cost one comparison. In a job that has read the
  raw plane already, the harness's cache serves the TIFF again without a request.

## Params

Both must be set; they are not `required` in `snippet.yaml` so that the snippet's own error, which says what
the files offer, is the one the binding's author sees. Neither needs `harness describe`.

- `raw_urls`: the urls of the raw slices, written as the binding's raw array writes them. Without it
  `open_array` raises, says what it is for and lists the folders of the zip with their file counts, which is
  where the raw slices are found.
- `values`: the stored values the label is burned in with, a list of whole numbers. Without it (or with
  something that is not such a list) `open_array` compares the first, the middle and the last plane with their
  raw slices and raises with what it found, for the example:
  `plane 0 (endo_mask_rabbit0000.dcm against Vagus_Lugol_14_Rabbit_200902_1_0000.tiff): 514 of 132825 pixels
  differ, holding 46135 (514 px); plane 675 (...): 3005 of 132825 pixels differ, holding 26825 (2705 px), 46135
  (300 px); plane 1349 (...): 375 of 132825 pixels differ, holding 46135 (375 px)`. A label burned in shows as a
  few values on many pixels; a plane that differs in most of its pixels with many values is not a copy of its
  raw slice. A plane need not hold every listed value. A value met later that is not listed raises at `read`
  with the same kind of list; the binding's `reasons` say what each value marks.

## Known limits

- The raw slices must be single-page grey TIFF files, and each DICOM file an exact copy of one outside the
  marks. A label burned into a copy that was also rescaled, windowed, cropped or converted is refused.
- A marked pixel whose raw value already was the burned-in value cannot be told from an unmarked one and is
  `0`. In the example the raw holds one of the two values on about one pixel per plane, so this can cost a
  mask a single pixel in an occasional plane; such a pixel cannot be found from the files.
- One class. The mask says where the file was changed, not with which value; `segmentation_type: binary`. A
  binding cannot choose the fill without the outline.
- The mask is what the file marks. Where the tool drew only an outline, the mask is an outline (two planes of
  the example, below); the snippet does not fill it.
- Every read of a plane fetches and decodes two whole files; rows are not read by range even where a member
  is stored. Fine for one small file per slice (266 kB here), not for large planes.
- Pairing is by the last number in the file name only. Two series in one folder whose numbers overlap, or
  names without a number, raise; the snippet does not read InstanceNumber or ImagePositionPatient to pair.
- Explicit VR, stored members, plain urls, 8-bit and signed files, nested sequences and the refusals were
  exercised on files written for the test, over a local range server; the real files are implicit VR,
  16-bit unsigned, deflated members of one zip.

## Example

`examples/zenodo-21006413-rabbit-vagus-nerve-microct.yaml`: a micro-CT stack of a rabbit cervical vagus nerve
(Zenodo 21006413), 1,350 single-page uint16 TIFFs of 385 x 345 in one zip, and 1,350 "mask" DICOM files
(GDCM-written Secondary Capture, Modality OT, implicit VR little endian, 385 rows x 345 columns of uint16;
BurnedInAnnotation says `NO`). The raw is read by `tiff-zip-glob-rgb` as `zyx` (1350, 385, 345), the label by
this snippet as `zyx` (1350, 385, 345) `uint8`. The dataset's README calls the masks a binary segmentation,
nerve versus background, and does not say how they are stored.

While testing, all 1,350 planes were read through the snippet from the real zip:

- Every DICOM file equals the raw slice of the same number outside its marks, and the pixels that differ hold
  26825 or 46135 and nothing else, in every plane. 1.94% of the volume is marked; no plane is empty (375 to
  3,803 marked pixels a plane, median 2,512).
- 26825 is a solid fill of the nerve's cross-section (about 2,200 pixels in the median plane) and 46135 a one-pixel line
  around it (207 to 533 pixels). Together they are the nerve region: in 1,275 planes the marks enclose no
  unmarked pixel, and in 73 they enclose 1 to 15. In at least 459 planes, the first of them plane 825, the
  marks are two or more separate regions (the nerve and its branch).
- **Planes 0 and 1349, the first and the last, are drawn differently**: they hold the line only (514 and 375
  pixels of 46135, no fill), a hand-drawn outline of each region with strokes across it, broken in places in
  plane 1349, enclosing 1,529 and 273 unmarked pixels. The snippet returns those lines as they are. A reviewer who wants the nerve as a region in
  every plane can drop the two planes from both globs; nothing in the files says the interior was meant.
- A file paired with the wrong slice is refused: the DICOM file of plane 100 against raw plane 99 differs in
  111,675 of 132,825 pixels holding 10,728 values.
- The DICOM headers carry ImageOrientationPatient `-1\0\0\-0\1\-0` and ImagePositionPatient `344\0\<slice>`,
  which would mirror the rows in patient space. The stored pixels are in the raw's order (they are equal to it
  pixel for pixel outside the marks), which is the order this snippet keeps.
- `harness crop --n 4`, `verify` and `preview` ran on the binding from a local copy of the zip: four crops,
  each with marks, the overlay's outline on the bright round nerve.

`harness smoke` warns that the label's dtype `uint8` is not the record's `uint16`: the record describes the
stored DICOM pixels, the snippet returns the mask derived from them.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
