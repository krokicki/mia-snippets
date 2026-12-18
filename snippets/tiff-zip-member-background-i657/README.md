# tiff-zip-member-background-i657

Reads one TIFF stack (multi-page or single page; plain, ImageJ or OME) that is one member of a zip
(`<zip url>::<member>`), with the TIFF's own axes: a z-stack is `zyx`. Exactly one URL per array, no globs.

Why it exists: `zenodo-17234278-spruce-wood-enzymatic-hydrolysis-4d` is one zip of 24.4 GB with 450 deflated
TIFF stacks, 225 intensity stacks of about 105 MB each (deflated) and their 225 label stacks, on a host that
limits requests. Its label stacks store everything that is not a cell wall as id 1 and hold no 0.

- `tiff-zip-member-i566` reads a member by fetching that member alone, but has no way to say which id is the
  background, and it fetches each member when it opens it: a binding of all 450 members fetches the zip.
- `tiff-zip-staged-stack-krokicki-40` has `background`, but stages the whole zip.

This snippet has `background`, fetches one member at a time, and for these files not before the member is read.

## What it reads

- **Access.** Three cases, decided per file at open:
  - *A deflated member whose first page carries tifffile's description `{"shape": [...]}`* (a stack that
    `tifffile.imwrite` wrote, as here): `access: file`. The open reads the zip's directory and inflates only the
    member's first bytes, through `io.open(<zip url>)`: shape, dtype and voxel size come from the first page.
    That is the zip's tail once per job and one or two 1 MiB blocks per array (1.2 MiB on average here), one
    request each. The member is staged whole with `io.fetch(<zip url>::<member>)` at its first `read`, and the
    whole file is then compared with what the open presented (below).
  - *Any other deflated member* (ImageJ, OME, a TIFF without that description, a first page that lies more than
    1 MiB into the member): `access: file`, staged whole at open, as `tiff-zip-member-i566` does.
  - *A stored member*, or a member that an earlier `harness fetch` left in the dataset cache of a job without
    network: `access: plane`, read in place through `io.open(<zip url>::<member>)`.
- **Why the first page is enough, and what if it is not.** tifffile writes a stack's full shape into the first
  page's second ImageDescription and reads it back from there. The pages follow one by one, each IFD before its
  data, so nothing after the first page can be reached without inflating what lies before it. At the first
  `read` the staged file is opened with tifffile, which reads every IFD; if its `series[0]` does not have the
  axes, shape and dtype the open presented, the read raises and names both. A description that states more
  planes than the file has pages raises there too.
- **Axes.** tifffile's `series[0].axes`, mapped to `czyx`: `Z`/`Q`/`I` → `z`, `C`/`S` → `c`, `Y`, `X`. Size-1
  axes other than y/x are dropped; the native order is kept (an RGB `YXS` stack is `zyxc`). A plain multi-page
  TIFF's pages are taken as z. Any other axis (`T`, ...) or two letters that map to the same axis raise, naming
  the file's axes, shape and dtype and asking for `params.axes`.
- **dtype.** The file's.
- **Voxel size.** OME `PhysicalSize{X,Y,Z}` (with units); or a unit and a plane spacing with `X/YResolution`
  taken as pixels per that unit, from ImageJ's metadata or from an ImageDescription of `key=value` words. The
  files here say `unit=micrometer`, `spacing=0.300000`, `software=tissueviewer`, `type=intensity` (one word a
  line) and `XResolution = YResolution = 4294967295/2669238851`: z 300.0, y and x 621.48 nm (the record: 300 and
  621.5). The `ResolutionUnit` tag is not looked at (it says inch here, as tifffile writes it by default).
  Without a unit that is a length (nm, um/µm/micron/micrometer, mm): `None`.
- **Reading.** A page of two dimensions stored as plain rows (uncompressed, one run of bytes) is read at its
  offset, only the rows from the first to the last asked for. Every other page (compressed, tiled, with
  samples) is decoded whole by tifffile and the region cut from it.
- **A member the zip does not have** raises with the files of the folder the url names, or, when the zip has no
  such folder, with the zip's folders and their file counts. A member that is not a TIFF raises tifffile's error.

## Params

Both optional. Neither needs `harness describe`'s format parsers: the record and this snippet's errors are enough.

- `background`: for an integer **label** file whose background is not 0. Set it to the id the file gives
  everything that is not an object, from the record (`classes`, or its notes: here "1 is the most frequent
  value", and no 0 in the value range 1..75). Every voxel holding that id is returned as 0, which is what the
  harness takes for unlabelled (aimed crops, the `labelled` filter, the instance PNG). No other value is changed,
  ids are not renumbered, and a 0 the file itself holds stays 0. Fails at open, naming the file's axes, shape and
  dtype, on a file that is not of an integer type or cannot hold the id. The snippet does not check that the id
  occurs. `harness describe --binding` shows the result: with the right id `fraction_nonzero` falls below 1 and
  `id_min` is above it. Leave it out for raw images.
- `axes`: one `czyx` letter per axis of tifffile's series after the size-1 non-y/x axes are dropped, in
  tifffile's order. Only when the file's own axes are wrong or do not map (pages that are channels: `axes: cyx`),
  with the reason in the binding. A wrong number of letters fails at open with the file's axes and shape.

## Binding a zip of many stacks

One array per member, each label with `pairs_with` its raw; a time series is one raw per time point. For this
dataset that is 225 raws and 225 labels. Opening them all costs the 450 first blocks, about 0.55 GB and 450 to
550 requests, not the 24.4 GB; a crop or stage job then fetches the members it reads (105 MB for a raw, 0.2 to
1.8 MB for a label here). On a day when the host answers most requests with 429, as zenodo.org did during the
test (6 opens took 207 s, the harness waiting as the host asked), 450 opens take hours: a binding of fewer
series is then the faster test. The example binds three pairs.

## Tested on

`zenodo-17234278-spruce-wood-enzymatic-hydrolysis-4d`: `Spruce_images_0_15_30_FPU.zip`, 24,423,748,454 B, 482
entries, 450 of them `.tif`, all deflated. The example binds three of the 225 pairs, one of each treatment:
`Ctrl_1_0h` (the record's sample), `Hydr_15FPU_2_12h` and `Hydr_30FPU_3_24h`, labels with `background: 1`.

- All six arrays open as `zyx (400, 512, 512)`, raw uint16 and label uint8, `access: file`, voxel size z 300.0,
  y and x 621.48 nm; the six opens fetched 7,656,294 B (the zip's tail and seven blocks).
- `harness smoke`: `ok: true`, no warnings, no errors, shapes `[400, 512, 512]` for the three raws and the three
  labels, 123,264,395 B fetched (the opens and the `Ctrl_1_0h` pair), 6 minutes.
- Read whole through the snippet and compared with `tifffile.imread` of the staged member: the raws `Ctrl_1_0h`
  and `Hydr_30FPU_3_24h` are equal to it, and so are a 256 x 256 box of plane 200 and, on the labels, a strided
  and reversed box. Each of the three labels without params is equal to the stored stack, and with
  `background: 1` holds 0 exactly where the file holds 1 and the stored id everywhere else. Every file has 400
  pages.

  | label | stored ids | 0 in file | share of id 1 | planes that are id 1 alone | with `background: 1` |
  |---|---|---|---|---|---|
  | `Ctrl_1_0h` | 74, 1..75 | none | 91.40 % | 207 of 400 | 8.60 % nonzero, 73 ids from 2 |
  | `Hydr_15FPU_2_12h` | 78, 1..90 | none | 96.79 % | 281 of 400 | 3.21 % nonzero, 77 ids from 2 |
  | `Hydr_30FPU_3_24h` | 62, 1..87 | none | 99.83 % | 111 of 400 | 0.17 % nonzero, 61 ids from 2 |

  The raw's mean where the label is not 1 against where it is 1: 503.9 / 181.0 (`Ctrl_1_0h`) and 458.6 / 188.5
  (`Hydr_30FPU_3_24h`): the ids lie on the bright walls, and id 1 on the dark rest.
- `harness describe --binding`: ok, no warnings. `Ctrl_1_0h` label: planes 40, 120 and 360 are empty
  (`fraction_nonzero` 0.0), plane 200 has 0.224 with 73 ids (2..75) and plane 280 has 0.189 with 67 ids (2..74);
  with `tiff-zip-member-i566` the match measured 1.0 on all five. An id has several 4-connected pieces on a
  plane (median 6 at plane 200, 12 of 73 ids in one piece): a wall id is the thresholded wall voxels of one
  cell, which a section cuts into pieces. That is the file's content, not this reader's.
- The labels lie on their raws, measured on `Ctrl_1_0h` and `Hydr_15FPU_2_12h` read whole: the raw's mean inside
  the labels over its mean outside is 2.784 and 2.712 as read; 1.270 and 0.899 with the label's planes reversed,
  1.763 and 1.364 with its rows reversed, 1.702 and 1.369 with its columns reversed; and it falls with every
  shift of the label by 1, 2 or 4 planes and by 1 or 2 rows or columns. The labelled planes are 44..327 and
  210..328, where the raw is brightest (the 40 um section); the planes outside it are id 1 alone in the file.
- `harness crop --n 4`: 4 crops made, none rejected for content, 5 draws rejected as unlabelled, 2 placed on an
  annotation; all four fell in `Hydr_15FPU_2_12h` (planes 199, 229, 307, 321) with 0, 1814, 573 and 29 labelled
  pixels. `harness preview` draws them on the walls. `harness verify` finds one thing on each crop, `crop.json
  has no licence`: the record block of the issue carries no licence, which is not this snippet's to give.
- An url that names `Ctrl_1_99h.tif` raises with the 25 files of its `Intensity_images/` folder.

Not from real data, on zips written for the purpose and served by the harness's range server, through the
harness's loader and `io` (12 tests): a deflated stack written as the dataset's (two descriptions, the same
resolution) opened from its start and staged at the first read, with ints, negative ints, stepped, reversed and
empty slices equal to the array written; four 12.6 MB members of a 50 MB zip opened for under 6 MiB, one read
fetching that member alone, and the same member read in place (`access: plane`, 0 bytes) by a later job without
the host; a stored member read by range (a 256 x 256 box for under 2 MiB); deflated ImageJ, OME, zlib-compressed,
big-endian and undescribed stacks with their voxel sizes; an RGB stack, a single page, `axes` on a stack of two
outer axes; `background` on a float file and with an id out of range; an Orientation tag; a missing member with
and without its folder; a member that is not a TIFF; a first page that states one plane more than the file has.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.

## Known limits

- A deflated member is staged whole, however large, when it is read (or opened, for a file that is not a
  tifffile-written stack). Only the open is cheap.
- The first page stands for the file until the first read. A file whose first page states another array than
  the file holds opens, and fails at its first read.
- An open asks for one or two blocks of the zip per array even when the member is already in the dataset
  cache of a job that has the host; a job without the host reads the cached member and asks for nothing.
- A stored member that is a plain multi-page stack is opened as tifffile opens it, reading every IFD, which
  touches most of its blocks: the cheap open is for deflated members.
- `background` maps one id. A file with several ids that are not objects needs another reader.
- The TIFF Orientation tag is not applied: a file whose tag says its rows or columns are stored in another
  order (values 2 to 8) is refused at open, naming `tiff-zip-member-i566`, which applies it.
- A stack with one IFD for all its planes (ImageJ over 4 GiB) is refused; `tiff-zip-member-i566` reads it.
- No `channel`, `z_first`/`z_last`, `y_first`/`y_last` or `dtype` params; no time axis; only `series[0]`.
- The `key=value` voxel size trusts the description's `unit` for `X/YResolution`, as ImageJ does for its own
  files. Units other than nm/µm/mm are treated as unknown.
- One member per array: no glob, and no pairing of members by name. The binding lists each pair.
