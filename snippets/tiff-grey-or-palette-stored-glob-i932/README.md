# tiff-grey-or-palette-stored-glob-i932

TIFF files that hold one plane of whole numbers each, grey or palette and both kinds mixed in one folder, one file
per z plane, read as the numbers they store. No colormap is applied and no list of values is needed.

## Why

A folder of label masks saved from ImageJ can hold two kinds of file for the same thing. A mask saved while a
colour lookup table was on is a **palette** TIFF (photometric PALETTE): a stored index per pixel, and a ColorMap
that says how a viewer shows each index. A mask saved without one is a plain **grey** TIFF (photometric
MINISBLACK). In both the stored number is the label id; the colours are only its look.

The two label folders of `zenodo-10572231-stardist-bf-neutrophils` mix the kinds file by file, and no snippet read
both in one array: `tiff-single-plane-glob-i540` refuses the palette files, `tiff-palette-stored-values-glob-i902`
refuses the grey ones and wants every stored value listed, which per-image instance ids do not allow. This snippet
returns the stored sample of a grey page and the stored index of a palette page in one integer array.

## What it reads

- **URLs.** Each url is a file, a zip member, or a glob over the members of a zip (`<zip url>::<folder>/*.tif`)
  or over an HTTP directory (`<dir url>/::*.tif`), `fnmatch` syntax. This snippet takes globs: each is expanded
  with `io.expand`, its files sorted by name, and the urls are concatenated in binding order. That is the order
  `tiff-single-plane-glob-i540` gives the same names without `suffix`, so a raw folder bound with it and a label
  folder bound with this snippet pair plane by plane where their file names are the same. A glob that matches
  nothing and a file named twice raise.
- **Files.** A TIFF with one page of one unsigned sample of 8 or 16 bits per pixel, either byte order, strips or
  tiles, compressed or not, which is
  - grey with 0 as black (`MINISBLACK`): the samples are returned as stored, or
  - a palette file (`PALETTE` with a ColorMap): the indices are returned as stored, and the colormap is not
    applied.

  Its series is `YX`, or has only axes of length 1 before `YX` (`ZYX (1, Y, X)`). Refused, with what tifffile
  reads in the file: several pages or series, RGB and other multi-sample pages, a grey scale whose 0 is white
  (`MINISWHITE`), signed, float and 32-bit samples, and a file that is not a TIFF.
- **A palette whose grey scale falls is refused.** The stored values of a palette file stand beside a grey file's
  samples where its colormap holds colours (the indices are names, as label ids are) or is a grey scale that does
  not fall as the stored value rises (the viewer shows the stored order). An inverting grey LUT (stored 0 shown
  white, 255 black) or a grey colormap that is not in order raises, with how the first and last stored value are
  shown: a number read off such a file elsewhere may be a displayed grey, not a stored value, and
  `tiff-palette-stored-values-glob-i902` reads such files with the stored values chosen from a listing.
- **One shape and dtype.** The array's `y`, `x` and dtype are the first file's. A file of another height, width
  or dtype raises when it is read, naming both files; nothing is padded, cropped or converted. Grey and palette
  files may follow each other in any order.
- **Array.** Always `zyx`, also for one file; uint8 or uint16 as stored, in native byte order. z is the order of
  the files: a stack of independent images, not depth.
- **Voxel size.** `voxel_size_nm` holds `y` and `x` where the first file carries an ImageJ calibration
  (XResolution and YResolution in pixels per ImageJ `unit`: nm, um, micron, µm, mm, cm), else it is `None` and
  the size comes from the record. A file read later that states another size than the first raises; one that
  states none is read (masks often lose the calibration their images have). z is the file index, which no file
  gives a length.
- **Access** is `plane`: one file is one z plane. `open_array` lists the files and reads the first file's header;
  no pixel is decoded. `read` reads, of each file it needs, the header and the rows of the region: by range where
  the pixels are stored raw in one run, else the strips or tiles the region meets. A whole plane is the whole
  file and is asked for in one piece. A deflated zip member is staged whole by `io.fetch`, as the zip format
  makes it. The last file read stays open.

## What the values mean is the binding's to say

The snippet returns stored numbers and does not look at what they are. Whether they are instance ids, class ids
or a binary mask is the binding's `segmentation_type`, chosen from the record and from what
`harness describe --binding` measures on a few planes (ids per plane, components per id). Ids that are per image,
as here, are not the same object from one plane to the next: z is a stack of independent images.

## How the params are chosen

No param needs `harness describe`'s format parsers; there is one, and it comes from the listing.

- **urls:** one glob per array that matches the files of one folder and nothing else (`harness list <zip url>`
  shows the members).
- **`count`:** the number of files the glob stands for in a complete listing. Open fails on another number, and
  states the number found and the first file names.

Nothing has to be said about which files are grey and which are palette: each file's header says it when the
file is read, and a file that is neither raises with what it holds.

## Known limits

- One plane per file. A multi-page file or ImageJ hyperstack is not read.
- Unsigned 8- or 16-bit samples only: the types a palette file can have, so that the two kinds can share an
  array. Grey files of signed, float or 32-bit samples are `tiff-single-plane-glob-i540`'s.
- Planes are in name order as `io.expand` sorts them, which is not numeric order where the numbers in the names
  are not zero-padded (`-00011` before `-0002`, as in the tested record). That shifts nothing as long as the raw
  is bound with a snippet that orders the same names the same way; no pairing by name is checked between arrays,
  so `count` on both and equal file names are what the pairing rests on.
- Files are checked when they are read, not at open: a file of another size, type or kind, or a palette with a
  falling grey scale, raises at the first read that needs it.
- Palettes of 1, 2 or 4 bits are not read.
- A grey file is read as stored whatever ImageJ LUT its metadata may carry: only a ColorMap of a PALETTE page is
  looked at, to refuse a falling grey scale.

## Tested on

`zenodo-10572231-stardist-bf-neutrophils`: the two label folders of `StarDist_BF_Neutrophils_dataset.zip`
(stored members), `Training_data/Training_targets` (36 files) and
`Quality_control_data/Neutrophils_QC_targets` (4 files), bound as two instance label arrays of shape
[36, 1022, 1024] and [4, 1022, 1024], uint8, beside the raw folders read with `tiff-single-plane-glob-i540`.
Every file is a big-endian ImageJ TIFF of one uncompressed page, 1022 x 1024 uint8, without a calibration
(`voxel_size_nm` is `None`). Of the 40, 37 are palette files with a colour colormap and 3 are grey:
`neu_n3_p3_7150_9400_training_subset-00014.tif` and `...-0006.tif` in `Training_targets` (planes 23 and 33 in
name order) and `...-00017.tif` in `Neutrophils_QC_targets` (plane 2).

- `harness smoke` passes, and `harness describe --binding --planes 6`, which failed on the grey plane 33 with the
  palette snippet, measures all its planes: 79 to 255 ids on a plane, at most 2 components per id.
- All 40 files were read through the snippet once, a 256 x 256 region and then the whole plane, and each read
  equals tifffile's own decode of the member staged whole. The file names of each label folder are those of its
  raw folder, in the same order.
- What the planes hold: 70 to 255 nonzero ids each, numbered from 1 without gaps on 38 planes (on two the largest
  id is one above the count), one 4-connected component per id for all but 0 to 4 ids on the palette planes.
  The two grey training planes each hold 255 ids, the most uint8 has, 15 of them with two components; a palette
  QC plane holds 255 ids of one component each. Whether those two files had more than 255 cells before they were
  saved as 8 bits was not determined: the snippet returns what is stored.
