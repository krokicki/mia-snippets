# tiff-tiles-glob-int8-as-uint8-krokicki-300

Reads a set of single-page TIFF files and presents it as one array: one file per z plane, or no z axis for a
single file. A colour page's samples are a `c` axis (`zcyx`), a grey page is `zyx`.

It exists for a set of 8-bit images whose files do not all declare the same sample format. In
`zenodo-18027599-imamps-microplastics`, 5,998 of the 6,000 RGB photographs are the camera's own files
(little-endian, `uint8`) and two, `CLASE_1/MP1.tif` and `CLASE_1/MP2.tif`, are written differently (big-endian,
with the tags FillOrder, Orientation, PlanarConfiguration and SampleFormat that the others lack) and tag the same
kind of unsigned bytes as signed: SampleFormat 2, so a TIFF reader hands them out as `int8`, -128..127, with the
pale filter membrane wrapped to negative values. `image-tiles-glob-krokicki-9` and `tiff-jpeg-voc-zip-glob` raise on
such a file after an ordinary one. Its `dtype` param does not help: it converts values and rightly refuses -128
for `uint8`; here the values the tag gives are the wrong ones.

## Param

- **`int8_as: uint8`.** A file that declares 8-bit signed samples is presented as `uint8` by its stored bytes.
  No byte is changed (a declared -128 is 128, a declared -1 is 255), so this is a reading of what the file
  stores, not a rescaling (SPEC §2, pure readers). Files that declare `uint8` are read as they are, and the array
  is `uint8` whichever kind comes first. A file of any other dtype is not touched by the param.
- **Without it** every file is what it declares. A set of true `int8` files is an `int8` array. A file that
  declares another dtype than the first raises at `read` of its plane.

**How to choose it.** The snippet says so itself, no other tool is needed. When a file declaring `int8` meets
files declaring `uint8` in one array, `read` raises an error that begins with the choice and the evidence
(`harness describe --binding` keeps the first 300 characters of an error, and they fit):

```
CLASE_1.zip::CLASE_1/MP1.tif: declares int8, first file uint8. params.int8_as: one of ('uint8',) reads int8
files by their stored bytes. 256 rows of it as uint8: 40..254, mean step 2.38, 0.00% of steps over 127; as int8:
-128..127, mean step 6.21, 1.54% of steps over 127. A step is the difference between neighbours in a row. ...
```

The numbers are the middle 256 rows of the file that declares `int8`, read both ways. A photograph is smooth. An
unsigned image tagged as signed wraps between 127 and -128 when it is read as declared, so the `int8` reading has
the larger mean step and steps over 127 where the `uint8` reading has few or none, and its range is the full
-128..127: then the tag is a mislabel and `int8_as: uint8` is right. Truly signed samples show the reverse; such
files are another array. The binding's `reasons` must give the evidence. When the `int8` file is the array's
first, the array opens as `int8` (smoke then warns that this is not the record's dtype) and the first `uint8`
file raises the same error, measured on the first file.

## What it reads

- **URLs.** Each URL is a plain file, a zip member `<zip url>::<member>`, a zip member glob
  `<zip url>::<pattern>` or a glob over an HTTP directory index `<dir url>/::<pattern>` (`fnmatch` syntax: `*`,
  `?`, `[...]`; `*` also crosses `/`). A glob is expanded with `io.expand` and sorted by name; several URLs are
  concatenated in binding order, and a file named twice raises. Several globs select a range of numbered names
  (`MP?.tif`, `MP??.tif`, `MP1???.tif`, `MP22[01]?.tif`), which is how files of two shapes in one folder are
  bound as two arrays.
- **Files.** One TIFF with one page: grey (`YX`), or with samples stored together (`YXS`) or as separate planes
  (`SYX`). Strips or tiles, of any compression that `tifffile` and `imagecodecs` decode, either byte order.
  A file with several pages or series raises (see `tiff-zip-member` for stacks), and so does one that is not a
  TIFF, the error giving its first bytes.
- **Axes.** `zyx` for grey pages, `zcyx` for pages with samples, `c` in the file's sample order (R, G, B). With
  one file the `z` axis is dropped (`yx`, `cyx`).
- **One array, one shape and dtype.** Every file must have the first file's shape and, after `int8_as`, its
  dtype. One that differs raises at `read` and says how: another shape names both shapes (bind the files of
  another shape as another array), `int8` against `uint8` gives the evidence above, any other pair of dtypes is
  named.
- **Values** are the stored samples as `tifffile` decodes them, unchanged. **dtype:** the first file's, or
  `uint8` for an `int8` file under `int8_as`. **Voxel size:** `None`; a plain TIFF's resolution tags describe
  print size, and the example's files have none.
- **Access.** `plane`: one file is one z plane. `open_array` opens the first file only and reads its header; the
  other files are opened when `read` asks for their planes. A stored member or a Range-capable plain URL is read
  through `io.open`, a deflated member (or a server without Range) is staged whole with `io.fetch`, because a
  deflated member cannot be read from its middle. From the open file, `read` takes only the strips or tiles
  that the rows and columns asked for lie in and decodes those: 256 rows of a 1528-row image stored one row per
  strip are 256 strips, which from a stored member came as 2 MiB of range reads (`io` reads in 1 MiB blocks) of a
  9.4 MB file in a test. The last file read stays open, so the three `c` planes of one image cost one open.

## Known limits

- `open_array` cannot tell that a later file differs from the first: the error comes at `read` of that plane.
  `harness smoke` reads plane 0 only; `harness describe --binding ... --planes N` and a crop job read more, and
  only a read of every plane shows every file.
- `int8_as` has one value. Signed samples that were written with an offset (stored = value + 128) are not this
  case and are not read as `uint8` here.
- The evidence in the error is two statistics of 256 rows. It tells a photograph's mislabel clearly (the example's
  two files: 2.38 against 6.21 and 1.68 against 2.65, with no step over 127 as `uint8`); an image of noise, or one
  whose values all stay on one side of 128, shows no difference, and then the bytes do not decide the question.
- A crop holds one `c` plane (the harness samples a plane per crop), so a colour image yields single-sample crops.
- Samples are exposed as stored: an RGBA file has 4 `c` planes, the alpha among them, and a palette image is its
  indices (`yx`), not colours. There is no param to pick or drop a sample.
- Each file is one plane, so this is for separate images or slices, not for multi-page stacks, and it reads no
  pyramid levels below the first.
- Over HTTP each deflated member is fetched whole when its plane is first read (about 5 to 7 MB each for the
  example's large images that were read), lazily per plane.

## Example

`examples/zenodo-18027599-imamps-microplastics.yaml`: 6,000 stereomicroscope photographs of filter membranes in
two zips of 14.5 and 15.1 GB on Zenodo, one folder per class, each image a deflated member. Four `zcyx` `uint8`
arrays, one per class folder and image size: (2046, 3, 1528, 2040) and (954, 3, 760, 1016) from `CLASE_0`,
(2226, 3, 1528, 2040) and (774, 3, 760, 1016) from `CLASE_1`. The third holds `MP1.tif` and `MP2.tif` and is bound
with `int8_as: uint8`; the binding's `reasons` give the evidence.

Tested while it was written: `harness smoke` on the example (ok, no warnings); `harness describe --binding` on it
and on the urls `MP3.tif`, `MP1.tif`, `MP2.tif` in that order, which without the param fails with the error above
and with it reads `MP1.tif` as 65..254, 56..254 and 49..254 per sample in its central window; every sample of
those three files read whole and by region through the snippet and compared with the bytes `tifffile` reads from
the staged file; `harness crop` on the example (8 crops) and on those three urls (9 crops, on `MP3.tif` and
`MP1.tif`). Strips of one and several rows, tiles, LZW with predictor, deflate, separate sample planes, big-endian,
16-bit, float, RGBA and palette files were read by region from synthetic files in deflated members, stored members
and plain URLs, and compared with the arrays they were written from. The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name
the commit that adds it); a binding written by the worker names a commit that contains the snippet.
