# ome-tiff-staged-i576

Reads one OME-TIFF at a plain URL, **staged whole with `io.fetch`** and read from the local copy with
`tifffile`: the first image of the file with its channels and z planes, one grey page per plane. Exactly one URL
per array, no glob, no zip member.

Why it exists: the OME-TIFFs of `s-biad2843-mouse-embryo-imc-he-stpt` are stripped ADOBE_DEFLATE BigTIFFs
written by `tifffile.py`, one IFD per page, each lying between the pages' data. A reader that opens the URL
with `io.open` (`tiff-channels-glob`, `tiff-zip-member-i566`, `tiff-zip-member-timepoint`,
`tiff-pages-partner-glob-i507`) walks that chain by range requests before it knows the shape, about one 1 MiB
request per page, and `ftp.ebi.ac.uk` answers each in seconds and drops some: the 326 MB ROI of this dataset
took 258 s by range, and the larger files ended in `RemoteProtocolError`, `ProxyError: 502 Bad Gateway` or a
`corrupted tag list` at a new offset each try. The one reader that always stages, `tiff-pages-staged-i383`,
stacks pages as z and refuses a file with channels. Staged whole here, the same 326 MB file arrives in 43 s.

- **Staging.** `open_array` calls `io.fetch`, which asks for the file in 8 MiB pieces, four at a time, and
  tries each piece four times, 1, 4 and 16 s apart. When the staging still fails **in transit** (a dropped or cut
  connection, a timeout, a 5xx such as a proxy's 502, a 429), the snippet stages again after 15 s, then 60 s,
  then 120 s: four stagings in all, and the fourth's failure is raised. Any other failure (the byte cap, a host
  that is not allowed, a 404) is raised at once. A staging that failed keeps nothing: the next one asks for the
  whole file again.
- **Axes** are the file's, as tifffile's OME series 0 gives them from the OME-XML (`DimensionOrder`, `SizeC`,
  `SizeZ`, `SizeT`, `TiffData`), in the file's order: `cyx` for a channel stack (an IMC ROI: `SizeC` 48 or 50),
  `zcyx` for z planes of channels (`DimensionOrder="XYCZT"`, the STPT file: `SizeZ` 30, `SizeC` 4), `czyx`,
  `zyx`, `yx`. An axis of size 1 is not an axis. There is no `axes` override.
- **Channels.** `c` is the file's channel order. `exclude_channels` leaves channels out (below); the channels
  that stay keep their order, and the index `c` of the array then counts only those. When one channel stays
  the array has no `c` axis.
- **dtype and values** as stored; nothing is converted.
- **Voxel size** from the OME-XML's `PhysicalSizeX/Y/Z` and their units (nm, µm, mm; µm when no unit is
  given), for the spatial axes the array has. `None` when the file states none.
- **Reads.** Only the pages a read's `c` and `z` select are touched, and of a page stored in strips only the
  strips that hold the rows asked for are decoded (tifffile's own segment decoder: uncompressed, LZW, deflate,
  predictors, either byte order); columns are cut after decoding. A tiled page is decoded whole and then cut.
  Each page is read with all its tags once and compared with the first (shape, dtype, compression, predictor).
- **Reduced copies.** A page's SubIFDs (the deposit's files keep 4 to 8 reduced copies of each page) are not
  read: the array is full resolution.
- **Access** is always `file`: the whole file is in the dataset cache after `open_array`, and a later job that
  shares the cache opens it with no bytes fetched.

## Params

- `exclude_channels` (list, optional): the channels left out. Each entry is an OME channel `Name`, exactly as
  the file spells it, or a 0-based index in file order (a YAML integer; a name made of digits is quoted, an
  index is not). **How it is chosen:** an entry that is no channel of the file raises an error that lists every
  channel of the file with its index and name, so an open with `exclude_channels: ['?']` shows what the file
  offers (through `harness smoke`, costing the staging of that file):

  ```
  ValueError: <url>: params.exclude_channels entry '?' is not a channel of the file; the file's 50 channel(s),
  0-based, in file order:
    0: X
    1: Y
    2: Z
    3: 80ArAr
    ...
    46: 191Ir_DNA_1
  ```

  Leave out what is not a picture of the sample. An imaging mass cytometry export (the `.txt`/`.mcd` columns
  turned into pages) keeps each pixel's coordinates as its first three channels, named `X`, `Y`, `Z`; bind such
  a file with `exclude_channels: [X, Y, Z]`. A name that several channels share raises and asks for their
  indices; an unnamed channel is listed as `(unnamed)` and is excluded by index. Excluding every channel
  raises. `harness describe` is not needed for any of this.

## What it refuses, at open, with what the file has in the message

- a TIFF without OME-XML (`tiff-pages-staged-i383` stages a plain page stack), and one whose OME-XML tifffile
  does not read as an image held in this file (no `TiffData`, every plane placed in another file, or a
  `SizeY`/`SizeX` that is not the pages');
- a series with time points (`T` above 1) or another axis that is neither C nor Z: there is no param for them;
- pages with samples (RGB) or several planes to a page;
- a zip member or a glob url, or more than one url;
- a series of which some planes have no page in this file (OME-XML that places them in another file, or
  that states more planes than the file has pages): tifffile would read them as zeros;
- OME-XML whose first Image does not have series 0's `SizeY`/`SizeX` (series 0 is then another image, and
  the names and pixel sizes read here would not be its own).

## Known limits

- The whole file is fetched in `open_array`, before the shape is known, against the job's byte cap: the STPT
  file costs 7.3 GB, and a staging that is repeated costs the file again. A job whose cap is below the file's
  size gets `BudgetExceeded` from the harness.
- It cannot make a host reliable. Up to four stagings, at most 195 s of waiting between them, per file.
- Only the first image (series 0) of a file is read; a file with several images offers no choice among them.
- A strip is the smallest unit decoded: a page saved as one strip (the 100x100 ROIs) is decoded whole.
- Channel names are the XML's `Channel` `Name`; where the XML's Channel elements are not one per channel the
  channels count as unnamed and are excluded by index.
- Pixel sizes in units other than nm, µm and mm are treated as unknown.
- Two files bound with the same `exclude_channels` need not have the same channels: the two embryos of the
  example have different panels (below).

## Example

`examples/s-biad2843-mouse-embryo-imc-he-stpt.yaml`: BioStudies S-BIAD2843, imaging mass cytometry (IMC), H&E
and serial two-photon tomography (STPT) of two mouse embryos, plain files under
`https://ftp.ebi.ac.uk/biostudies/fire/S-BIAD/843/S-BIAD2843/Files/`.

The binding is **partial: 2 of the dataset's 31 arrays**, the two files issue 576 allows the snippet's test:

| raw | file | stored | array |
|---|---|---|---|
| 0 | `20250714_EMMET/IMC/ometiff/..._Q003.ome.tiff` | 393,013 B, 50 pages 100x100 float32, one deflate strip a page, 4 SubIFDs a page | `cyx [47, 100, 100]` float32, 1000 nm |
| 1 | `20230714_EMMA/IMC/ometiff/..._Q002.ome.tiff` | 326,539,339 B, 48 pages 2013x2522 float32, 81 deflate strips of 25 rows a page, 4 SubIFDs a page | `cyx [45, 2013, 2522]` float32, 1000 nm |

`harness smoke` on it, from `ftp.ebi.ac.uk` through the job's proxy, 43 s (EMMET Q003 was already in the
cache from a first look at its header, 393,013 B more on a cold cache):

```
{"ok": true, "shapes": {"raw": [[47, 100, 100], [45, 2013, 2522]], "labels": []}, "warnings": [], "errors": [],
 "bytes_fetched": 326539339}
```

Checked on the two staged files through this snippet:

- without params `cyx [50, 100, 100]` and `[48, 2013, 2522]`; the whole array equals what `tifffile` decodes
  of series 0, and so do 40 random 256x256 (100x100) patches of each and a strided, reversed sub-read; a
  256x256 patch of the large file reads in 2 ms, a second open takes 0.3 to 5.5 s (the IFD walk on the
  cache's file system) and fetches 0 bytes;
- channels 0-2 are named `X`, `Y`, `Z` in both and are coordinates: `X` is constant down each column (0-99,
  0-2521), `Y` along each row (0-99, 0-2012), `Z` runs 0-9999 and 0-5076785. With
  `exclude_channels: [X, Y, Z]`, and with `[0, 1, 2]`, the array equals file channels 3 onward;
- the two embryos have **different panels**: EMMET 50 channels (`80ArAr, 120Sn, 127I, 131Xe, 138Ba, 139La,
  140Ce, 141Pr_aSMA, ... 191Ir_DNA_1, 193Ir_DNA_2, 202Hg, 208Pb`), EMMA 48 (`80ArAr, 127I, 131Xe, 133Cs,
  138Ba, 139La, 141Pr_aSMA, ... 191Ir_DNA, 193Ir_DNA, 208Pb`). `c` does not mean one marker across them;
- `harness crop --n 4` wrote four crops, all drawn from the large ROI, at `c` 10, 31, 33 and 39 of the array
  (file channels 13, 34, 36, 42: `145Nd_pS6`, `167Er_NPHS2`, `169Tm_LYVE1`, `175Lu_eCadherin`). Of the three
  looked at, 10 and 31 show tissue (an edge of the section, a band of cells) and 39 sparse single counts, as
  a marker with little signal there does. `harness verify` found the PNGs, boxes and checksums in order, its
  one error, `crop.json has no licence`, being the test record's (the issue's Record block carries no
  licence).

**The rest of the dataset**, for the binding that follows (not fetched here, as the issue asks):

- the other 26 IMC ROIs (EMMA Q001, Q003-Q017; EMMET Q001, Q002, Q004-Q011), one raw each as in the issue's
  draft, with this snippet and `exclude_channels: [X, Y, Z]`: the same writer and layout, 66 MB to 0.9 GB each;
- the STPT file `20250714_EMMET/STPT/20250303_WGA_DAPI_eosin_Embryo_30x25um.ome.tiff` (7,321,211,053 B, about
  19 minutes to stage per the issue). Its first page was read by one range request (1.1 MB): BigTIFF by
  `tifffile.py 2024.5.22`, 6239x4979 uint16, deflate strips of 26 rows (240 a page), 8 SubIFDs a page, and
  OME-XML `DimensionOrder="XYCZT" SizeC="4" SizeZ="30" SizeT="1"`, `PhysicalSizeX/Y="2.24"` µm,
  `PhysicalSizeZ="20"` µm, `TiffData IFD="0" PlaneCount="120"`, channels **`WGA-A594`, `Eosin1`, `Eosin2`,
  `DAPI`** (the record's unnamed fourth channel is `DAPI`; the second and third are both eosin). This snippet
  will present it as `zcyx [30, 4, 6239, 4979]` with voxel size z 20000, y 2240, x 2240 nm, no params. That
  path was tested on files the test wrote in the same layout (below), not on the 7.3 GB file;
- the two SVS slides stay with `wsi-tiff-tiles-i200`.

Tested besides, through the real loader and `IO` over the harness's local range server (26 tests, not part
of the PR, which may add one directory): `cyx`, `zcyx` (3x4x64x64 uint16, stripped deflate, with and without
SubIFDs, written as the STPT file is), `czyx`, `zyx`, `yx` and a file with `SizeT`/`SizeZ` 1, each read back
equal to its data over int, slice, strided, reversed and empty selections; uncompressed, LZW and deflate with a
predictor, big-endian, one strip a page, tiled and classic-TIFF variants; that a read of rows 20-39 decodes
strips 1 and 2 of that page only; `exclude_channels` by name, index and both, one channel left, duplicate
and missing names, each bad entry with the channel list in its message; the refusals above except the last
(tifffile itself turns away the XML this test could write for it); planes named under the file's own UUID
with another file name (the staged copy has the cache's name) are read; a staging whose first request fails
four times with 503, twice over, opens on the third staging after waits of 15 s and 60 s; four pieces cut four
times each open on the second staging; a 503 that never ends is raised after four stagings; a 404 and
`BudgetExceeded` are raised at once.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
