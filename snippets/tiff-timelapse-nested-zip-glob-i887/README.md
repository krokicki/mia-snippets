# tiff-timelapse-nested-zip-glob-i887

Reads **single-channel TIFF stacks that have a time axis**, where the TIFFs are members of a zip that is itself a
member of another zip, and presents one file, or every file a glob matches, as one `zyx` array of planes.

Written for `zenodo-10076346-cafi-microscopy-timelapse` (CAFI, Zenodo 10076346): `CAFI_DATA_2.0.zip` holds eight
deflated zips, and each of those holds 4 to 684 deflated TIFFs: ImageJ hyperstacks of up to 3.9 GB (`TZYX`), ImageJ
time series and z stacks (`TYX`, `ZYX`), and Bio-Formats OME-TIFFs (`TYX`). `tiff-nested-zip-member-krokicki-241`
reaches such a file but refuses a time axis, takes one file an array, and reads a stack that ImageJ wrote into one
IFD not at all; `tiff-zip-member-timepoint` takes no nested zip.

## Binding

- **URL.** One url, the zip that holds the TIFFs: `<outer zip url>::<inner zip member>`, or a plain zip url. The
  TIFFs are named by `params.member`, never in the url (`io` splits a url at its first `::` only).
- **`member`** (always needed). The full name of one TIFF in that zip, or an fnmatch glob over the zip's member
  names (`*` also crosses `/`): `T_dim/*.tif`. A glob takes every matching file, sorted by name; macOS sidecars
  (`__MACOSX/`, `._*`) are never taken. Left out, or matching nothing, the error lists the zip's TIFF files with
  their sizes, by folder with a count and an example when there are more than 40: that is where the names come
  from.
- **`t`** (optional). One time point, counted from 0, kept of every file. Left out, every time point is in the
  array. A `t` outside a file is refused with what the files have (`49 time point(s), 150 plane(s) each (ImageJ
  frames=49 slices=150): 2 files, e.g. ...; t can be 0 to 48`), so the choices come from that error.
- **`ignore_voxel_size`** (optional). `true` reports `voxel_size_nm` as None. For a header calibration known to
  be wrong: ImageJ's `unit=micron` with a resolution of 1 pixel per unit that nobody set (the lattice light-sheet
  files here: the paper says 103 nm), or a pixel size kept through a resize.

No param needs `harness describe`: `member` is chosen from the snippet's own error, `t` from its error or from
the shape (see below), and the voxel size is in the opened array.

## The array

Every file is `time points x planes x y x x` by its own header:

| file | time points T | planes Z |
|---|---|---|
| ImageJ (`ImageJ=` description) | `frames` | `slices`; `images` when the description has neither |
| OME-TIFF and others, through tifffile's series 0 | its `T` axis | its other axis before y, x (`Z`, or pages the file does not name) |
| one page | 1 | 1 |

The array is `zyx (N, ny, nx)`: the planes of the files end to end. Files follow each other in name order; inside
a file the planes are time point by time point, z fastest, so plane `p` of a file is its time point `p // Z`,
plane `p % Z`. With `t`, a file gives the `Z` planes of that time point only. `N` is the sum over the files of
`T * Z` (of `Z` with `t`).

- **Every plane of the array is one whole plane of one file.** y and x are the file's own; nothing is padded or
  tiled. The files of one array share a page size and dtype; a glob that mixes them is refused with the kinds and
  an example of each, so that the glob can be narrowed (one array per kind). Files of different lengths are fine.
- **What z means depends on the binding.** One `TZYX` file with `t` is a true z stack. Without `t`, a `TYX` file
  gives its frames as planes (z is time), and a `TZYX` file gives its time points one after the other: planes
  `k * Z - 1` and `k * Z` are the top of one time point and the bottom of the next. With a glob, the last plane
  of a file is followed by the first of the next file. A crop of one plane is always right; a crop with depth
  along z is depth in the specimen only for one file with `t`. Say in the binding's reasons which it is.
- **Axes come from the file, not the folder.** In the example dataset some files of `T_dim/` say `slices` (a
  z stack by the header) and the augmented copies of the hyperstacks have frames and slices exchanged
  (`frames=150 slices=49` beside `frames=49 slices=150`; the pixels agree with each header). The run of planes
  is the same either way; `t` counts what the header calls frames.
- **Values and dtype** are the stored ones, any integer or float sample type, returned in native byte order. A
  palette (ImageJ writes a display LUT as `PhotometricInterpretation` 3) is not applied: the pixels are the
  intensities. Files with channels (ImageJ `channels` > 1, a `C` axis, RGB) are refused: this snippet reads one
  channel.
- **`voxel_size_nm`.** From ImageJ's `unit` with `XResolution`/`YResolution` and `spacing`, or OME
  `PhysicalSize*`; a plain TIFF's resolution tags are a print size and give nothing. An axis is reported when
  every file of the array states it and they agree; z only from files that have z planes, so never for frames
  laid along z. None otherwise, and with `ignore_voxel_size`.

## How it reads

- **The inner zip.** `io.open` when it can be read by range (a stored inner zip, a plain zip url); a deflated
  inner zip raises `NeedsFetch` and is staged whole with `io.fetch`, which inflates and CRC-checks it and keeps
  it in the dataset cache. That is the whole network cost: the size of the inner zip (0.3 to 3.3 GB here).
- **A deflated TIFF in it** is read in place, as a seekable file that holds neither the packed nor the inflated
  bytes: the stream is inflated forwards in 1 MiB blocks, a copy of the inflater's state is kept every 4 MiB (or
  1/512 of the file) of the first pass, and a later read starts from the copy before the bytes it needs. The
  first read of a plane far into a file inflates up to it once (1.9 GB in under 3 s here); after that a plane costs
  at most one step. The streams of the 8 files read last stay open. A pass that reaches a member's end checks
  its length and CRC. Stored members are read at their offset.
- **An ImageJ stack is read as ImageJ reads it**: from the first IFD and the description. Its planes follow each
  other from the first strip, uncompressed, so plane `k` is at `first strip + k * plane bytes`, and a read takes
  the rows it is asked for. The snippet checks that the planes fit in the file and that the next IFD, if there is
  one, comes after them. The other IFDs are not read: ImageJ writes them behind the pixels, and reaching them
  would inflate the file. This also reads a stack over 4 GB, which ImageJ writes with one IFD.
- **Every other file** goes through tifffile's series 0 (OME-XML, which Bio-Formats puts at the end of the file,
  and the IFD chain): opening inflates such a file once. Uncompressed pages of one run are read by row range,
  compressed pages (LZW in the example) are decoded a page at a time, and the last page stays in memory.
- **Opening** reads the zip directory and each chosen file's header: about 2 ms a file for ImageJ files (684
  files in 1.1 s), a pass over the file for the others (10 OME-TIFFs of 48 MB in 8 s). No pixel is decoded.
- **`access`** is `file` for a staged inner zip; for a zip read by range it is `plane` when every member is
  stored and uncompressed, else `chunk`.

## Limits

- One channel only; one page size and dtype per array.
- A deflated inner zip is fetched whole even for one small TIFF: its directory is at its end, behind the deflate
  stream of the outer zip. Zips of 1.7 to 3.3 GB take several minutes from Zenodo, and a binding of several inner
  zips adds them up against the job's byte cap.
- A series whose pages lie in other files (multi-file OME-TIFF), or with several axes besides time before y and
  x, is refused with tifffile's axes and shape.
- The plane of a `chunk` or `file` array that lies far into a deflated file costs the inflation up to it on its
  first read (no network).

## Tested on

`examples/zenodo-10076346-cafi-microscopy-timelapse.yaml`: one time point of a 1.9 GB `TZYX` hyperstack of
`6_Car-T_Data.zip`, the frames of the globs `512_Test_data/*.tif` (`3_D.Discoideum_Data.zip`) and `T_dim/*.tif`
(`2_Flu_lyso_Data.zip`), and one OME-TIFF time series of `4_Synth_Data.zip`. Planes were compared with the bytes
`zipfile` extracts and with `tifffile.asarray` of the extracted file.
