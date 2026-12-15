# dm4-series-glob-i531

Reads a numbered series of Gatan DigitalMicrograph 4 files (`.dm4`), one grey 2D image per file, at plain
HTTP(S) URLs as one `zyx` array: the sections of a serial block-face SEM run as the microscope's software
(Gatan 3View / DigitalMicrograph) wrote them. A lone file is `yx`. The snippet parses the format itself, with
`struct` and numpy only.

Written for `empiar-11953-rpe1-mitotic-chromosomes-sbf-sem`, three of whose cells exist only as folders of
250 to 309 DM4 sections of 4096 x 4096 uint16, which no snippet read. The nearest reader, `tiff-series-glob`,
took the `4` of `.dm4` for every file's number and would not have decoded the files.

## What it reads

- **URLs.** Each is a plain file URL or a glob over an HTTP directory index, `<dir url>/::<glob>` (`fnmatch`
  syntax, resolved by `io.expand`; a directory glob lists one folder and does not descend into sub-folders).
  - The files of one glob are ordered by the numbers in their names, compared as numbers (`s_2.dm4` before
    `s_10.dm4`), with `%`-escapes decoded first, so the `20` of an escaped space is not read as a number.
  - The URLs are concatenated **in binding order**. z index = position in that list, not the file's number: a
    series that starts at 1 (`40_001.dm4`) has that file as plane 0, and a missing number is not a hole.
  - Order check: a file's number is the last run of digits of its name **before the extension** (`5N_012.dm4`
    is 12), and the numbers must increase along the whole list. A folder out of place, a file without a number
    or a file named twice fails at open.
  - Write the glob so that it matches only the sections; every match becomes a plane.
- **The file.** A DM4 file is a tree of named tags: a 16-byte header (version 4, the tree's length, the byte
  order of the tag data), then directories of entries, each with its kind, name and length. Because every entry
  states its length, the snippet steps over what it does not need (the pixel arrays, tags of a type it does not
  know) without reading it. The structure's own numbers are always big-endian; tag data and pixels are in the
  byte order the header states, and both orders are read.
- **Which image.** `/ImageList` usually has two entries: the image and an RGB thumbnail of it. The one read is
  the one the document shows, `/DocumentObjectList/[0]/ImageSource` -> `/ImageSourceList/[k]/ImageRef`; a file
  with a single image and no such tags is read as that image. `params.image` overrides.
- **The pixels.** `ImageData/Dimensions` is (x, y); `ImageData/Data` holds the pixels raw, rows from the top, x
  fastest; row `y` of the array is the file's row `y`, nothing is flipped. `ImageData/DataType` must be a grey
  type: 1 int16, 2 float32, 6 uint8, 7 int32, 9 int8, 10 uint16, 11 uint32, 12 float64. It is checked against
  the array's own element size, `PixelDepth` and the number of pixels; a file where they disagree is refused
  with what it holds. RGB, complex and packed types and images with more or fewer than 2 dimensions are refused,
  with the list of the file's images.
- **dtype** is the stored type in native byte order. Nothing is cast, scaled, binned or cropped.
- **Access** is `chunk`: `read` fetches, of each file it is asked for, the tag tree (three reads of at most
  64 KiB: the start of the file, the tags after the thumbnail and the tags after the pixels; the thumbnail and
  the pixels in between are stepped over) and the rows of the region, as one byte range. A 256 x 256 crop of a 4096 x 4096 uint16 section is 2 MB of rows.
  A file's tree is parsed once and kept. `open_array` reads the directory indexes and the first file's tree.
  A server that ignores Range raises `NeedsFetch` and the file is staged whole with `io.fetch`.
- **Files of a series** must have the first file's size and dtype; one that differs raises at `read`, naming
  the URL.
- **Voxel size**, from the first file:
  - x and y: `ImageData/Calibrations/Dimension/[0]` and `[1]`, `Scale` times `Units` (`µm`, `nm`, ...).
  - z: `ImageTags/Meta Data/Dimension info/2` (`Scale`, `Units`), where 3View records the cut thickness as the
    calibration of the dimension a single section does not have. Left out when the tag is absent.
  - `None` when x or y has no positive scale in a unit the snippet knows (an uncalibrated image has scale 1
    and an empty unit).
  - It is what the files state, not a measurement. In the tested dataset the stated pixel sizes (7.2, 6.8 and
    6.4 nm) times 5 are the 36, 34 and 32 nm of the authors' 5 x 5 binned volumes, whose folder names and
    ImageJ headers disagree among themselves (record notes); the binding does not override anything.

## Params

- `count` (optional): the number of files the URLs must stand for, from a complete listing. Open fails on
  another number and names the files found. Set it so that a changed listing or a glob that matches too much
  is noticed, and say where the number comes from in the binding's `reasons`.
- `image` (optional): position, from 0, of the image to read in each file's `ImageList`. How to choose it: it is
  only needed when the snippet says so. A file that does not say which image it shows, a number the file does
  not have, or an image that is not grey 2D raises an error that lists what the file holds, e.g.

  ```
  ValueError: .../5N_000.dm4: params.image is 5, and the file has 2 image(s): 0: 'Image Of Temp' 384 x 384 (x, y)
  RGB; 1: 'Temp' 4096 x 4096 (x, y) uint16, the one the document shows
  ```

No param needs `harness describe` to be chosen; `harness describe` says `unknown` for a DM4 file.

## Why there is no binning param

The issue asked for an integer xy binning param, so that the cells' Amira label lattices (819 x 819, one fifth
of 4096 with the remainder dropped) pair with the sections. This snippet does not have one: a reader never
resamples (SPEC §2), and averaging 5 x 5 pixels is resampling the raw. It returns the sections as stored.
Pairing those labels is the labels' reader's work: placing each lattice voxel on the 5 x 5 raw pixels it covers
changes no value and is exactly undone by taking every fifth pixel, which is how `czi-plane-tiff-grid` puts a
reduced TIFF on a CZI's grid. `amiramesh-lattice-krokicki-111` has no such placement, so the three cells' labels
are left out of the example binding and their raws are bound alone. Before such a label reader is bound, two
things have to be established that the files do not state: where the binning started (pixel 0, or centred on
the 4096), and which of Metaphase 1's 250 sections its 249-plane lattices lack.

## Known limits

- DM4 only. A DM3 file (version 3, 4-byte lengths, no entry lengths) is refused by name.
- One 2D grey image per file. A 3D stack in one file, RGB, complex and packed complex images are refused.
- Only little-endian files with uint16 pixels were met in real data. The other grey types and big-endian tag
  data were read from files written for the test, which follow this snippet's reading of the format.
- A gap in the numbering is accepted without notice (z is the position). `count` checks the number of files,
  not which numbers they carry: compare it with first and last number before pairing anything by plane index.
- The voxel size is the first file's; later files are not compared with it. Each file's pixel size and type are.
- The listing is read once, at open. A file that disappears afterwards is an HTTP 404 from `io` at `read`.
- No recursive glob. Only HTTP directory indexes were tested; a `<zip>::<glob>` URL expands through the same
  `io.expand` call but has not been tried, and a deflated member would be staged whole.
- Tag names are decoded as Latin-1 and strings as UTF-16; neither is used beyond the names listed above.

## Example

`examples/empiar-11953-rpe1-mitotic-chromosomes-sbf-sem.yaml`: EMPIAR-11953, serial block-face SEM of mitotic
RPE1 cells. The draft binding of the issue (ten cells as TIFF with `tiff-series-glob`, ten Amira labels with
`amiramesh-lattice-krokicki-111`) plus the three DM4 cells as raws 10 to 12:

| raw | folder | files | array | voxel size stated (z, y, x nm) |
|---|---|---|---|---|
| 10 | `Anaphase 4/5N (Original Files)/` | `5N_000.dm4` .. `5N_308.dm4` | 309 x 4096 x 4096 uint16 | 80, 7.2, 7.2 |
| 11 | `Metaphase 1 5X5 (40min_Cell1)/40min-Cell1 (Original files)/` | `40_001.dm4` .. `40_250.dm4` | 250 x 4096 x 4096 uint16 | 80, 6.8, 6.8 |
| 12 | `Prometaphase 3/50min (Origina files)/` | `50_000.dm4` .. `50_280.dm4` | 281 x 4096 x 4096 uint16 | 80, 6.4, 6.4 |

Each file is 34,164,546 bytes (the Anaphase 4 ones): a 384 x 384 RGB thumbnail at byte 5,336, the section's
33,554,432 bytes of pixels at byte 596,324 and 14 KB of acquisition tags after them (DigiScan, microscope,
`Meta Data`).

Checked on the real files (through `ftp.ebi.ac.uk`):

- `harness smoke` on the example binding: ok; raws 10 to 12 `[309, 4096, 4096]`, `[250, 4096, 4096]`,
  `[281, 4096, 4096]`, the ten TIFF raws and ten labels as in the draft; no errors, the only warnings the
  labels' dtype (uint8, where the record says unknown); 28.9 MB fetched.
- `harness crop --n 8`: 8 crops made, none rejected, all from raws 10 to 12 (they hold 84 % of the binding's
  pixels), 64.9 MB fetched; each `crop.json` carries the file's voxel size.
- Whole planes 0 and 150 of Anaphase 4 read and looked at: a mitotic cell filling the field, membranes,
  mitochondria and the chromosome arms sharp, no shear and no byte-order noise; plane 150 has p1 / p50 / p99
  27587 / 29354 / 30634 of 65535. Regions of those planes read through `read` (a 256 x 256 box, the last rows,
  negative steps, single rows and pixels, empty ranges) equal the same slices of the whole plane.
- The centre of the middle plane of Metaphase 1 and Prometaphase 3: p1 / p50 / p99 25952 / 27204 / 28196 and
  31715 / 33179 / 34317.
- Files written for the test (not real DM4 writers' output): 12-file series of every grey type in both byte
  orders read back equal; unpadded numbers (`cell 4_1.dm4`, `_3`, `_11`) come in number order; a file with two
  images and no `ImageSource`, a shown RGB image, three dimensions, a `Data` array that contradicts `DataType`,
  a DM3 header, a cut file, a series with a file of another size, a name without a number, a glob that matches
  nothing and a wrong `count` or `image` each raise the errors described above.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
