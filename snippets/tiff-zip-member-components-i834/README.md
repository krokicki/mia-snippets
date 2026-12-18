# tiff-zip-member-components-i834

Reads one TIFF stack (multi-page or single page) with `tifffile`, from a zip member (`<zip url>::<member>`) or a
plain URL, fetching only that file. Without params the values are returned as stored, so it reads raw stacks.
With `components: true` a label volume is returned as one instance id per 3D connected component of one stored
value. Exactly one URL per array; no globs.

Why it exists (issue #834): in `s-biad1518-3d-nuclei-ground-truth` most `*_gt.tif` volumes hold only the values
1 to 6. The annotators reused a few values so that nuclei which touch differ, and one nucleus is one connected
component of one value: read as stored, one id is dozens of nuclei. `tiff-zip-member-background-i679` reads these
files but has no way to split a value, and `nrrd-zip-member-i717`, which has `components`, reads NRRD only. This
snippet is the first's TIFF reader with the second's `components`.

## What it reads

- **Access.** A stored zip member, or a plain file on a server that honours Range, is opened with `io.open`
  (`access: plane`): the TIFF header, the IFDs and the rows a read asks for are fetched. A deflated member
  raises `NeedsFetch`, and the snippet stages that member with `io.fetch(<zip url>::<member>)` (`access: file`):
  the zip's directory and the member's own compressed bytes, nothing else of the zip. With `components` the file
  is staged with `io.fetch` in every case (`access: file`): the components are those of the whole volume.
  `open_array` reads headers only (for a staged file that means the member is fetched at open).
- **Axes.** tifffile's `series[0].axes`, mapped to `czyx`: `Z`/`Q`/`I` → `z` (the pages of a plain multi-page
  TIFF are z), `C`/`S` → `c`, `Y`, `X`. Size-1 axes other than y/x are dropped and the file's order is kept (an
  RGB stack is `zyxc`). Any other axis (`T`, ...) fails at open, naming the file's axes and shape and asking for
  `axes`.
- **dtype.** The file's; `uint32` with `components`.
- **Voxel size**, as the file states it: OME `PhysicalSize{X,Y,Z}` with their units, or the `key=value` lines of
  the first page's first ImageDescription, as ImageJ writes its calibration: `unit` (nm, um/µm/micron/micrometer,
  mm) is the unit of `XResolution`/`YResolution`, read as pixels per that unit, and `spacing` the distance
  between planes. A file that names no length unit (`pixel`, or no `unit` line) has `voxel_size_nm: null`. A
  MetaSeries description (XML) is not looked into.
- **Reads.** Without `components`, a read takes the planes its region names. A page stored as plain rows one
  after another (uncompressed, not tiled, strips contiguous) is read from the first row asked for to the last, by
  offset; any other page is decoded whole by tifffile and cut. With `components`, the first read decodes every
  page, finds the components and keeps the volume; every read is then a copy of the region asked for.

## Params

All optional.

- `components` (`true` or `false`; absent is `false`). With `true` the array is not the stored values but an
  instance id per **connected component of one stored nonzero value**: voxels are joined through their faces (6
  neighbours in z, y, x; diagonal contact does not join), over the whole volume, so a nucleus keeps one id
  through its planes. A single-plane file is joined in y and x. Ids are 1..n in the order of each component's
  first voxel (z, then y, then x), `uint32`; 0 stays 0.

  **How to choose it:** bind the label without the param and run `harness describe --binding`. A handful of ids
  with many components each on a plane and no id with one (here 4 ids, a median of 12.5 to 16 components per id)
  over objects of one size is this case: set `components: true` and run it again; most ids are then one component
  per plane. Where every id already is one object the param only renumbers the ids. Never set it on class ids
  (semantic labels, where an id's many components are many objects of one class): it would cut a class into
  pieces and lose which class each was.

  It reads nothing but the file. Two objects painted with one value that share a voxel face come out as one
  instance, an object painted in two values as two, and a stray voxel of paint is an instance of its own. Nothing
  is filtered: a reader does not clean.

  Refused at open, with the file's axes, shape and dtype, on a float file and on an array with an axis `c`. Any
  value other than `true` or `false` is refused.
- `background`: the id an integer label file gives its background, where that is not 0. Every voxel that holds
  it is returned as 0; with `components` it is taken out before the components are found. Choose it as
  `tiff-zip-member-background-i679` says: `describe --binding` without it measures `fraction_nonzero` 1.0 on every
  plane and one id with many components. Fails at open, naming the dtype and its range, on a file that is not of
  an integer type or an id the dtype cannot hold. Not used in this dataset, whose background is 0.
- `axes`: one `czyx` letter per axis of tifffile's series after the size-1 non-y/x axes are dropped, in
  tifffile's order. Only where the file's own axes are wrong or do not map (pages that are channels: `cyx`; an
  ImageJ time series whose frames are planes: `zyx`). A wrong number of letters, or axes that do not map without
  it, fail at open with the file's axes and shape. Not used in this dataset.

A member the zip does not have fails at open with what the zip offers: the TIFFs of the member's folder, or,
when that folder holds none, every folder of the zip with its number of files and one name. macOS `._<name>`
members are left out of the list. No param needs `harness describe`'s format parsers: `components` and
`background` come from `describe --binding`'s measurement of the bound array, `axes` and member names from this
snippet's errors.

## The dataset's files

`ground_truth_and_synthetic.zip` (514,390,458 B, 762 files): 61 TIFFs of annotated microscopy and 700 under
`*/synthetic/`. Every member is deflated. `readme.txt`: each subdirectory holds a microscopy subvolume and its
manually annotated subvolume, the latter with the suffix `_gt`.

| files | TIFF | array |
|---|---|---|
| 31 `*_gt.tif` | ImageJ stack, big-endian, uint16, one uncompressed strip a page; tifffile axes `ZYX` | `zyx`, 19 to 128 planes of 128 x 128 (`Rat_liver_1_gt.tif`: 32 x 512 x 512) |
| 21 raws (BABB, Diabetic_Biopsy, Kidney_Cortex) | MetaSeries, little-endian, uint8, two strips a page; `IYX` | `zyx`, the label's shape |
| 8 raws (Cleared_mouse_intestine, Nephrectomy) | plain multi-page, uint8; `QYX` | the same |
| 1 raw (Scale-cleared) | ImageJ stack, uint8; `ZYX` | the same |

What the 31 label volumes hold, measured on each whole volume (the components by this snippet's function, which
equals a plain flood fill over faces on all 30 volumes of 128 x 128 planes):

- **28 hold 3 to 6 values** (the 27 bound here and `Rat_liver_1_gt.tif`), each value over many nuclei. In the 27,
  the stored values make 4581 face-connected components, 57 to 339 a volume, where the labelled voxels taken as
  one mask make 1679: the values keep nuclei that touch apart. The median component of a volume is 119 to 2422
  voxels in 25 of them, by the size of its nuclei.
- **Stray paint.** 824 of the 4581 components are under 30 voxels, at most 0.82 % of a volume's labelled voxels.
  Most are in seven volumes (the four of BABB-cleared_kidney_1, two of Kidney_Cortex_Human_Spectral_1, one of
  Kidney_Human_Nephrectomy_1); in `BABB-cleared_kidney_1-383-350_gt.tif` they are 175 of 339 components, 121 of
  them single voxels, and 156 of the 175 lie against a nucleus of another value: specks of one value at the
  seam of two nuclei. Each is an instance of its own, and the median component of that volume (12 voxels) and of
  `Kidney_Cortex_Human_Spectral_1-1600-2400_gt.tif` (8 voxels) is such a speck.
- **Three hold many ids** (`Cleared_mouse_intestine_1_400_300_120`, `_400_850_57`, `_430_315_74`: 108, 112 and 63
  values). Every one of those values is a single face-connected component in 3D, so `components` renumbers them
  and changes nothing else; the several components per id that `describe --binding` counts on a plane are one
  nucleus cut by the plane.
- **`Cleared_mouse_intestine_1_430_315_74_gt.tif` is not bound.** Its value 2 covers 72,879 voxels, 46 % of the
  labelled ones, as one face-connected component that runs through many nuclei of the epithelium (the other 62
  values have a median of 997 voxels). Neither the stored values nor their components are instance ids there.
- **Whether two touching nuclei ever share a value** is not said anywhere in the deposit, and a reader cannot
  see it: such a pair is one instance. In the planes looked at (below) no joined pair was found, which does not
  show that there is none. The components furthest above their volume's median are in Kidney_Human_Nephrectomy_1 (3379
  voxels where the median is 159, 3318 where it is 330): on the planes drawn they are blobs several nuclei wide
  that the stored values already paint as one piece of one value.

Voxel size: no raw states one (the MetaSeries raws have `spatial-calibration-units` empty and a calibration of
1), so the raw arrays have `voxel_size_nm: null`, as the record. 27 of the 31 labels do state one in ImageJ's
lines, which no raw confirms: 16 say `unit=micron`, `spacing=1000.0000000000001` and 999/1000000 pixels per
micron (a voxel of 1 mm), 11 say `unit=micron` and 1 pixel per micron with no spacing. The snippet reports these
on the label arrays as the files state them; the harness takes a crop's voxel size from its raw.

## Tested on

`examples/s-biad1518-3d-nuclei-ground-truth.yaml`: 29 raws with their labels, `components: true` on every label.
The Scale-cleared pair (raw, then a label of the values 1..4) and `Cleared_mouse_intestine_1_400_300_120` (a
label of 108 ids) come first, the order the issue asks for.

`harness smoke`, from an empty cache (9 min 11 s, most of it waiting on Zenodo's rate limit over 58 members):

```json
{"ok": true, "shapes": {"raw": [[64, 128, 128], [40, 128, 128], [128, 128, 128], [128, 128, 128],
 [128, 128, 128], [128, 128, 128], [40, 128, 128], [40, 128, 128], [35, 128, 128], [35, 128, 128], [35, 128, 128],
 [35, 128, 128], [35, 128, 128], [36, 128, 128], [36, 128, 128], [36, 128, 128], [36, 128, 128], [36, 128, 128],
 [36, 128, 128], [19, 128, 128], [19, 128, 128], [19, 128, 128], [19, 128, 128], [19, 128, 128], [19, 128, 128],
 [35, 128, 128], [35, 128, 128], [35, 128, 128], [35, 128, 128]], "labels": "the same 29 shapes"},
 "errors": [], "bytes_fetched": 15806003}
```

The label shapes and the warnings are shortened here: `labels` lists the raws' 29 shapes again, and there are
58 warnings, `record has no dtype for role 'raw'` or `'label'` for each array (the record's `technical` is
null). Run again on the final binding from the filled cache: the same, with `bytes_fetched` 0.

- `harness describe --binding --planes 5`: the Scale-cleared label, which read as stored has ids 1..4 with a
  median of 12.5 to 16 components each and no id of one component, now has 39 to 59 ids a plane, 32 to 55 of them
  of one component, median 1, at most 4. Over the 29 labels' 145 planes, 4496 of 4915 ids are one component; the
  rest are instances that a plane cuts into several pieces. The many-id label has 19 to 40 ids a plane, as before.
- Through the loader and `io`, all 29 pairs: each raw read whole equals `tifffile.imread` of the staged member;
  each label without the param equals the stored stack; each label with `components` is 0 exactly where the
  stored stack is, and every instance holds one stored value; 40 random regions of each array (ints, slices,
  steps) equal the same index of the whole. 4801 instances in all.
- `harness crop --n 8`: 8 crops made, none rejected for content, 5 draws rejected as unlabelled. `harness verify --size 128` finds one thing on each crop, `crop.json has no
  licence`: the record block of the issue carries none, which is not this snippet's to give. In the overlays of
  `harness preview` the outlines lie on the nuclei.
- Planes of six volumes drawn as raw, stored values and components side by side: where the stored picture has
  a few colours over all nuclei, the components give each nucleus its own, and the specks above show as dots at
  seams.
- A member that does not exist (`..._GT.tif`) fails with the two TIFFs of its folder; one in a folder that does
  not exist, with the zip's folders.
- Not from real data, on files written for the purpose and served by the harness's range server: `components`
  against a flood fill on random volumes of 4 values, as deflated and stored members, a plain URL, a single
  plane, a boolean mask, an empty volume, a volume of one value and signed values; a diagonal contact not
  joining; `background` taken out first; `axes` on a time series; the refusals (float file, axis `c`, a value
  that is not a boolean, an unknown axis in a region); a stored member read by range without the param and
  staged alone with it.

## Known limits

- `components` holds the whole volume in memory (`uint32`, and 64-bit working arrays while the components are
  found) and reads the whole file. Finding them took 0.07 to 0.10 s on the volumes of 128 x 128 x 128 and 0.24 s
  on `Rat_liver_1_gt.tif` (32 x 512 x 512, 13 % labelled). A volume too large for that is a `MemoryError`.
- `components` joins through faces only and reads no annotation beside the file: see above for what that makes
  of touching objects of one value and of stray paint.
- A deflated member is staged whole, however large. A server that cannot serve ranges of the zip cannot serve
  one member either.
- The TIFF Orientation tag is not applied; a file whose tag is 2 to 8 is refused at open. A stack with one IFD
  for all its planes (ImageJ over 4 GiB) is refused at open.
- Only `series[0]`; no choice of one channel, no run of planes or rows.
- The description's calibration is trusted as ImageJ trusts it, right or wrong (this dataset's labels, above).
  Units other than nm, µm and mm are treated as unknown.
- `background` maps one id.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
