# tiff-zip-member-background-i679

Reads one TIFF stack (multi-page or single page) with `tifffile`, from a zip member (`<zip url>::<member>`) or a
plain URL, fetching only that file, and optionally returns the id a label file gives its background as 0
(`background`). Exactly one URL per array; no globs.

Why it exists: in `zenodo-14547356-spruce-wood-hydrolysis-timelapse-cell-tracking` every `segmentation_<t>.tif`
stores its background as id 1 and holds no 0, so read as stored the whole volume counts as labelled and the
background is one more "cell". The only snippet with `background`, `tiff-zip-staged-stack-krokicki-40`, stages
the whole zip first (16,974,280,589 B here; its smoke did not finish in 90 minutes), and the snippets that fetch
one member (`tiff-zip-member-i566`) have no such param and report no voxel size for these files. This one
fetches one member, takes `background`, and reads the calibration these files state.

## What it reads

- **Access.** A stored zip member, or a plain file on a server that honours Range, is opened with `io.open`
  (`access: plane`): the TIFF header, the IFDs and the rows a read asks for are fetched. A deflated member
  raises `NeedsFetch`, and the snippet stages that member with `io.fetch(<zip url>::<member>)` (`access: file`):
  the zip's directory and the member's own compressed bytes, nothing else of the zip. `open_array` reads headers
  only (for a deflated member that means the member is staged at open).
- **Axes.** tifffile's `series[0].axes`, mapped to `czyx`: `Z`/`Q`/`I` → `z` (the pages of a plain multi-page
  TIFF are z), `C`/`S` → `c`, `Y`, `X`. Size-1 axes other than y/x are dropped and the file's order is kept (an
  RGB stack is `zyxc`). Any other axis (`T`, ...) fails at open, naming the file's axes and shape and asking for
  `axes`.
- **dtype.** The file's.
- **Voxel size**, as the file states it:
  - OME `PhysicalSize{X,Y,Z}` with their units; or
  - the `key=value` lines of the first page's first ImageDescription: `unit` (nm, um/µm/micron/micrometer, mm)
    is the unit of `XResolution`/`YResolution`, read as pixels per that unit, and `spacing` is the distance
    between planes in it. That is how ImageJ writes its calibration, and how ImageJ reads it: the TIFF
    `ResolutionUnit` tag is not looked at. tissueviewer writes the same lines without ImageJ's first one
    (`unit=micrometer`, `spacing=0.300000`, `software=tissueviewer`, `type=segmented`), next to a
    `ResolutionUnit` of inch that the writing library put there by default; the description is what the author
    wrote, and here it agrees with the deposit's readme.txt (below).
  - A file that names no length unit (`pixel`, or no `unit` line) has `voxel_size_nm: null`: plain resolution
    tags describe print size.
- **Reads.** A read takes the planes its region names. A page stored as plain rows one after another
  (uncompressed, not tiled, strips contiguous) is read from the first row asked for to the last, by offset; any
  other page (compressed, tiled, strips apart, samples stored apart) is decoded whole by tifffile and cut.
- **`background`.** Applied to what a read returns, after the region is cut: every value equal to it becomes
  0, nothing else changes.

## Params

Both optional.

- `background`: the id an integer label file gives its background. Every voxel that holds it is returned as 0,
  which is what the harness takes for unlabelled; no other id is changed, and a 0 the file holds stays 0.
  **How to choose it:** set it only on evidence that the file has a background id that is not 0, and name the
  evidence in `reasons`:
  - the record says so (a class named background, or notes such as "1 is the most frequent value (background)"
    with a label `value_range` that starts above 0); or
  - `harness describe --binding` on the label bound without `background` measures it: `fraction_nonzero` 1.0
    on every plane, planes that hold a single id, and one id with many components where the others have about
    one. That id is the background. Bound with it, `fraction_nonzero` drops below 1 and `id_min` is the
    smallest object id.

  It fails at open, naming the file's dtype and the range it holds, when the file is not of an integer type or
  the id does not fit the dtype (`params.background 300 is not an id uint8 holds (0 to 255): ...`). It cannot
  tell at open whether the id occurs in the file: an id that does not occur changes nothing. Leave it out for
  raw images and for labels whose background is 0.
- `axes`: one `czyx` letter per axis of tifffile's series after the size-1 non-y/x axes are dropped, in
  tifffile's order. Use it only when the file's own axes are wrong or do not map (the pages of a plain
  multi-page TIFF are channels: `cyx`; an ImageJ time series whose frames are planes: `zyx`), and give the
  reason in the binding. A wrong number of letters, or axes that do not map without it, fail at open with the
  file's axes and shape.

A member the zip does not have fails at open with what the zip offers: the TIFFs of the member's folder, or,
when that folder holds none, every folder of the zip with its number of files and one name
(`no member of <zip> is named '.../segmentation_25.tif'; its folder .../Segmentations/ holds these TIFFs: ...`).
macOS `._<name>` members are left out of the list.

No param needs `harness describe`'s format parsers: `background` comes from the record or from
`describe --binding`'s measurement of the bound array, `axes` and member names from this snippet's errors.

## Known limits

- A deflated member is staged whole, however large (deflate has no way in but from its start). Here the
  members inflate to 105 MB and 210 MB.
- A server that cannot serve ranges of the zip cannot serve one member either: `io.fetch` of the member raises
  `NeedsFetch`, and the dataset needs a snippet that stages the zip (`tiff-zip-staged-stack-krokicki-40`).
- The TIFF Orientation tag is not applied. A file whose tag says its rows or columns are stored in another
  order than from the top left (values 2 to 8) is refused at open, so that it is not laid mirrored over its
  pair; such a file needs a snippet that applies the tag.
- A stack with one IFD for all its planes (ImageJ over 4 GiB) is refused at open.
- Only `series[0]`; pyramid levels and other series are ignored. No choice of one channel, no run of planes
  or rows.
- A generic multi-page TIFF makes tifffile walk every IFD at open (400 here, on the staged file).
- The description's calibration is trusted as ImageJ trusts it: a file with a `unit` line and resolution tags
  that mean something else gets a wrong voxel size. Units other than nm, µm and mm are treated as unknown.
- `background` maps one id. A file with several background ids, or one whose background id is also an object
  somewhere, is not handled.

## Example

`examples/zenodo-14547356-spruce-wood-hydrolysis-timelapse-cell-tracking.yaml`: Control series 1, time point 0
of `Spruce_time_lapses.zip` (16,974,280,589 B, 303 members): `Intensity_images/intensity_0.tif` as raw and
`Segmentations/segmentation_0.tif` as label with `background: 1`.

| member | deflated | TIFF | array |
|---|---|---|---|
| `intensity_0.tif` | 116,868,119 B of 209,781,770 | little-endian, 400 pages, one uncompressed strip a page, uint16; tifffile axes `QYX` | `zyx` [400, 512, 512], `access: file` |
| `segmentation_0.tif` | 1,802,605 B of 104,924,170 | the same, uint8 | `zyx` [400, 512, 512], `access: file` |

Both state `unit=micrometer`, `spacing=0.300000`, `software=tissueviewer` in the first ImageDescription, and
`XResolution` = `YResolution` = 4294967295/2669238851 (raw) and 13497779/8388608 (label) pixels per unit. The
arrays report `voxel_size_nm` y = x = 621.4806 (raw 621.4805999, label 621.4806154), z = 300.0. readme.txt gives
voxelSize = (0.6214806154405106, 0.6214806154405106, 0.3) um, and the record 621.48 / 621.48 / 300.0 nm.

`harness smoke` on the example binding, from an empty cache (2 min 32 s):

```json
{"ok": true, "shapes": {"raw": [[400, 512, 512]], "labels": [[400, 512, 512]]}, "warnings": [], "errors": [],
 "bytes_fetched": 119652770}
```

What else was checked on the real files, through this snippet and the harness's loader and `io`:

- Both arrays read whole and compared with `tifffile.imread` of the staged member: the raw equals the stored
  stack (min 126, max 4095, mean 228.4, the record's sample); the label without `background` equals the stored
  stack (values 1..83, no 0); the label with `background: 1` equals the stored stack with every 1 replaced by 0
  and nothing else changed. 1200 random regions of each (boxes several planes deep with steps, single planes,
  single rows and columns, reversed rows) equal the same index of the whole stack.
- With `background: 1`: 75 ids between 2 and 83, beside 0; 11.3 % of the voxels are labelled (88.7 % of the stored
  volume is id 1); 195 of the 400 planes are empty, z = 28, 314 and 371 among them. The raw's mean is 634.4
  inside the labels and 176.8 outside them: the labels lie on the bright cell walls, the background is the
  lumens and the empty planes above and below the section.
- `harness describe --binding --planes 7`: `fraction_nonzero` 0.0 at z = 28, 314, 371 (`ids` 0); 0.403 at
  z = 142 with 75 ids, `id_min` 2, `id_max` 83, median 1 component; 0.424 at z = 200 with 71 ids, `id_min` 2.
  Read as stored the same planes gave 1.0 everywhere, and id 1 had 97 and 83 components (the issue).
- `harness crop --n 8`: 8 crops made, none rejected for content, one draw rejected as unlabelled; `crop.json`
  carries the voxel size above. In the overlays the outlines lie on the cell walls. `harness verify` finds one
  thing on each crop, `crop.json has no licence`: the record block of the issue carries no licence, which is
  not this snippet's to give.
- A member that does not exist (`.../Segmentations/segmentation_25.tif`) fails with the 25 TIFFs of that
  folder; one in a folder that does not exist, with the zip's 13 folders.

Not from real data, on files written for the purpose and served by the harness's range server: stored and
deflated members and plain URLs; uncompressed, big-endian, zlib, several-strip and tiled pages; ImageJ, OME and
tissueviewer calibration, and files with none or with `unit=pixel`; `axes` on plain, time-series and RGB
stacks; `background` on uint8 and on a signed type, as 0, out of range, on a float file and as a non-integer;
ints, steps, reversed and empty slices; a 4 MiB page of a plain URL read by its rows (under 2 MiB fetched);
one member of a 12 MB zip fetched without the rest; the Orientation refusal; missing members.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
