# tiff-flex-fields-glob-i1103

Reads a set of **Opera Flex files** (`.flex`, Evotec / PerkinElmer Opera high-content microscopes), one well per
file, chosen by `<dir url>/::<glob>` over an HTTP directory index or listed one by one, as one array in which
**every field of every file is one plane with its channels**:

- `zcyx`, `z` = files x fields, `c` = the channels of a field; `zyx` when the files have one channel;
- `z` runs through the files in the order of the urls (each glob's matches sorted by name, the urls in binding
  order) and, within a file, through its fields by ascending field number: plane `z` is field `z % F` (from 0) of
  file `z // F`, with `F` fields a file;
- `c` runs through the channels by ascending exposure number, then camera name (`Camera_1` before `Camera_2`).

`z` is a stack of independent fields, not depth, so `voxel_size_nm` has `y` and `x` only.

## What a Flex file says, and what is read from it

A Flex file is a TIFF with one page per image of the well and no ImageJ or OME metadata; tifffile reports its
pages as an unnamed axis (`IYX`). What the pages are stands only in the **Flex XML** of the first IFD (TIFF tag
65200), which has one `<Image>` element per page:

| in `<Image>` | read as |
|---|---|
| `BufferNo` (attribute) | the TIFF page, from 0 |
| `Sublayout` | the field (position in the well), from 1 |
| `Stack` | the plane of a z stack; the files read have one |
| `ExposureNo`, `CameraRef` | the channel: one exposure through one camera |
| `ImageResolutionY`, `ImageResolutionX` (`Unit="m"`) | the pixel size in the sample, as `voxel_size_nm` |
| `ImageFactor` (and `Factor` of the page's `<Array>`) | must be 1: the counts are the stored values |

The snippet parses this XML in every file it opens and takes each (field, channel) from the page the XML names.
It assumes no page order: a file written channel after channel reads the same as one written field after field,
and files of one array may differ in order. The `<Arrays>` list at the head of the XML names each page
(`Exp1Cam1`, `Exp1Cam2`); those names must tell the same channels apart as exposure and camera do, and they are
what an error calls the channels.

A file is refused, with **the fields and channels its XML names**, when the XML is not one page per field and
channel: a field that lacks a channel, a page named twice, several planes a field, names that contradict the
cameras, a factor other than 1, differing pixel sizes, or no Flex XML at all. For example:

```
.../x.flex: the Flex XML names 5 images: fields 1, 2, 3 (Sublayout) and channels Exp1Cam1 (exposure 1,
Camera_1), Exp1Cam2 (exposure 1, Camera_2), but not every channel at every field: no page for field 3 Exp1Cam2
(1 missing). tiff-flex-fields-glob-i1103 reads files with one page per field and channel
```

## Params

None. There is nothing to choose: fields, channels, their pages and the pixel size are the file's own statements.
What the binding chooses is which files make one array, by its urls (below).

## One array is files that agree

`open_array` lists the files and opens the first; the shape is its fields, channels and page size times the number
of files. Every other file is held against the first when a read first touches it: the same field numbers, the same
channels, the same yx shape, dtype and pixel size (to 0.1 %). A file that differs raises, naming itself, what it
has and what the first file has, and says to bind the files that differ as another array. Nothing is padded or
cropped to fit.

So files of another size go into their own array, by a narrower glob or by plain urls. To find out whether a set
is uniform, read the first IFD and XML of each file (they lie in its first 32 kB here) or open a few through this
snippet: its error states the sizes.

## The files it was written for

IDR idr0007 (Srikumar et al., SUMO chain mutant yeast, GFP-ORF localisation), an Opera with a 60x water objective:
`https://ftp.ebi.ac.uk/pub/databases/IDR/idr0007-srikumar-sumo/20150522-original-jcb/{wt,smt3allr,prosmt3allr}/Plate{1..4}/`,
96 `.flex` files a folder. The first 32 kB of **all 1,152 files** were fetched and their first IFD and Flex XML
read:

- every file: Flex 1.8.1.0, one `<Well>`, 6 `<Image>` elements, `BufferNo` 0..5 = field 1 `Camera_1`, field 1
  `Camera_2`, field 2 `Camera_1`, ... (field after field, the two cameras of a field next to each other), one
  `Stack` plane, `ExposureNo` 1, factor 1, `ImageResolutionX/Y` 1.076e-007 m, binning 1; `<Arrays>` names the
  pages `Exp1Cam1`, `Exp1Cam2` in the same alternation;
- every file: `Camera1` behind filter 520/35 and `Camera2` behind 600/40, lasers 488 and 561 nm. So `c` 0 is the
  GFP image and `c` 1 the mCherry image;
- uint16, uncompressed, one strip a page, little-endian classic TIFF, each page's IFD directly before its pixels;
- **the page size differs by strain**: `wt` 1001 x 1346, `smt3allr` 1006 x 1347, `prosmt3allr` 1003 x 1346 (y, x),
  the same in all 384 files of a strain. Hence one array per strain: `(1152, 2, 1001, 1346)`,
  `(1152, 2, 1006, 1347)` and `(1152, 2, 1003, 1346)`, 3,456 fields in all;
- the 9-digit file name is the well: `RRRCCC000.flex` has `<WellCoordinate Row="RRR" Col="CCC">` in every file
  (rows 1, 3, .. 15 and columns 1, 3, .. 23 of a 384-well plate).

Checked against two files fetched whole and decoded with tifffile (`wt/Plate1/001001000.flex`,
`smt3allr/Plate3/009003000.flex`): every field and channel the snippet returns equals the page the XML names for
it, whole and by windows, steps, negative steps and single indices.

## What a read costs

Uncompressed strips are read by range: of each page only the rows a region covers (`access` is `chunk`). A
compressed or tiled page is decoded whole by tifffile (`access` `plane`), and a deflated zip member is staged whole
(`access` `file`); neither occurs in the files above and both were tried on synthetic files only.

A TIFF's IFDs are a chain, and in these files each IFD lies before its page, 2.7 MB after the one before. The
snippet follows the chain only as far as the last page a read needs, and the harness fetches in blocks of 1 MiB:
opening an array costs the first block of its first file (1 MiB, and the directory listings), and a 256 x 256 crop
of both channels of a file not yet open costs 5 to 8 MiB of its 16 MB (measured on `wt`: 5.2 MB at a file's first
field, 7.3 MB at its second, 7.8 MB at its third): the file's first block, the blocks the two windows of 256 rows
lie in, and one block for each IFD on the way.

## Limits

- One plane a field. A file with a z stack per field (`Stack` 1..n) is refused with the planes it names; an Array
  could hold either the fields or the depth along z, and these files have no depth.
- Time series (Opera kinetics) are not told apart by this snippet: an `<Image>` carries no time index, so two
  images of one field, plane, exposure and camera are refused as a page named twice.
- A factor other than 1 is refused: the counts would be the stored values times the factor, which is no longer the
  file's dtype.
- Pages the XML does not name are not read, and their IFDs are not followed.
- Only the first file is opened by `open_array`; a file that differs from it is found when it is read.
- The well, plate and strain of a plane are not part of the array: they are the file's name and folder, in the
  order above.
