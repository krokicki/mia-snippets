# npz-instance-masks-zip-glob-krokicki-114

Reads **instance masks kept as NumPy `.npz` files**, one file per image, that are members of a zip, and presents
the masks of one class as one array of instance ids: one file per z plane. It was written for the CHiMP detector
datasets, where `jpeg-zip-glob` reads the micrographs of the same zip.

A file is what `np.savez` or `np.savez_compressed` writes: a zip of `.npy` arrays. This snippet reads two of them:

| key | what it is |
| --- | --- |
| `masks` | a stack `(instances, height, width)`, boolean or integer, one binary mask per object (nonzero = the object) |
| `class_labels` | one string per instance, e.g. `crystal` or `drop` |

A file without objects holds two empty arrays (`np.array([])`, shape `(0,)`), and is a plane of zeros.

- **URLs.** Each URL names one zip that holds the files: a plain `<zip url>`, or `<outer zip url>::<inner zip
  member>` for a zip nested in another. An outer member glob (`<outer zip url>::*/masks.zip`) is expanded with
  `io.expand` and stands for every inner zip it matches. Several URLs are concatenated in binding order.
- **`glob`** (required) picks the files inside each zip: an `fnmatch` pattern over member names (`*` also crosses
  `/`), matches sorted by name within a zip. It is a param and not a second `::` part of the URL for the reason
  `jpeg-zip-glob` gives: a binding URL names a file the harness can fetch. Choose it from the zip's listing
  (`harness list <zip url>`), anchored at the folder of the masks. A pattern without a match raises with the
  zip's folders and extensions and how many members each has, e.g. `VMXi_Detector_Datset/masks/*.npz (237)`.
- **`class`** names the class to read, as `class_labels` spells it. Every array needs it. It is not marked
  required in `snippet.yaml` so that a binding without it reaches the snippet: that, and a class that no file
  holds, raise with what the files offer, e.g. `'crystal' (2068 instances in 177 files), 'drop' (290 instances in
  289 files); 60 files hold no instance`. Nothing else is needed to choose it. One array is one class; two classes
  of the same files are two `labels` entries with the same urls and `glob`.
- **Ids.** Mask `k` of a file's stack (counted from 0) has the id `k + 1`, whatever its class, so an id names
  the same object in the arrays of every class and `id - 1` indexes the file's `masks` and `class_labels`. An
  array holds the ids of its class only; the others are missing from it, so ids are not consecutive. 0 is
  background. Ids are unique within a plane, not across planes. `uint16`; a file with more than 65535 instances
  raises.
- **Overlap.** Where masks of the class overlap, the one covering fewer pixels is on top (of two that cover as
  many, the later in the stack). A small object lying on a large one stays whole, and the large one keeps the rest
  of its pixels. Every pixel that some mask of the class covers is nonzero.
- **Axes.** `zyx`, or `yx` for one file. The z axis is a stack of independent images in name order, not depth.
  A mask's rows are `y` and its columns `x`.
- **Pairing with a raw.** Plane k is the k-th file in sorted name order, which is how `jpeg-zip-glob` and the
  other glob snippets order the images. The binding's author checks that the two globs match the same stems in
  the same order.
- **Open.** `open_array` reads each zip's directory and then the files in order up to the first one that holds
  the class: their `class_labels` and the `.npy` header of `masks`, no mask. That file's height and width are the
  array's. When no file holds the class, all were read, and the error lists their classes.
- **Read.** `read` reads the files of the z planes it is asked for. A file's `masks` is one deflate stream with
  no index, so the masks before a wanted one are inflated too; the ones after the last wanted one are not. The
  masks are merged one at a time (one mask in memory, not the stack), the whole plane is merged whatever the
  region, and the last plane merged is kept, so further patches of it cost nothing. Each file is checked against
  the array: masks of another height and width raise.
- **Access.** `plane`. A zip that `io.open` can read by range (a plain URL, a stored member of an outer zip) is
  read that way, through `io`'s 1 MiB blocks: small files that lie side by side in the zip come in one request
  for many. A deflated inner zip, or a server ignoring Range, raises `NeedsFetch` and the whole zip is staged
  with `io.fetch` at open.
- **Voxel size.** `None`; the files have no calibration.

## Known limits

- The keys are fixed: `masks` and `class_labels`. A file without one of them raises with the keys, dtypes and
  shapes it does hold; reading masks under other keys needs another snippet.
- `class_labels` must be strings (`U` or `S`). An object array (pickled) is refused: nothing is unpickled.
- `masks` must be C-ordered, `.npy` version 1.0 or 2.0. A Fortran-ordered stack raises at `read`: none was at
  hand, and its masks are not stored one after the other.
- Overlapping masks of one class cannot both keep all their pixels in one plane of ids; the larger loses the
  overlap. No param chooses another rule.
- An empty file says nothing about its size, so its plane is not checked against the array's.
- A file whose masks are many and large costs their inflation at every first read of its plane: the example's
  largest (435 masks of 1352 x 1688, 993 MB inflated from 32 kB) takes 1.4 s.
- A file is read into memory whole as the zip stores it (the `.npz`, not its inflated masks).
- A mistyped `class` costs reading every file before the error (the example: a folder's 1.2 or 1.8 MB).

## Example

`examples/zenodo-11110373-chimp-crystallisation-micrographs.yaml`: the CHiMP detector datasets, one zip
(206 MB, every member deflated) with two sets of sitting-drop crystallisation micrographs. Each set has
`images/<stem>.jpg`, read by `jpeg-zip-glob`, and `masks/<stem>.npz`; the binding reads `crystal` and `drop` of
each set, four label arrays. What the 587 `.npz` files hold (all read, through the snippet and with `np.load`):

| | VMXi_Detector_Datset | XChem_Detector_Dataset |
| --- | --- | --- |
| files, and their masks' height x width | 237, 1352 x 1688 | 350, 1024 x 1224 |
| files without objects (empty arrays) | 13 | 60 |
| `drop`: instances, files that hold one | 233, 224 | 290, 289 |
| `crystal`: instances, files that hold one | 2395, 130 | 2068, 177 |
| most instances in one file | 435 | 73 |
| files whose crystals overlap, pixels claimed twice | 72, 203,634 | 102, 101,135 |
| `.npz` sizes in the zip, all of them together | 190 B to 32 kB, 1.8 MB | 190 B to 10 kB, 1.2 MB |

All are `.npy` 1.0, C-ordered, `masks` boolean, `class_labels` `<U4` or `<U7`, drops before crystals in the
stack. No mask is empty and no two drops overlap.

- **Against `np.load`.** Every plane of the four arrays equals a merge made independently from `np.load`'s
  arrays (larger masks painted first), and its nonzero pixels are exactly the union of the class's masks.
- **Overlap.** With the smaller mask on top, all 4463 crystals keep pixels (954 lose some to a smaller one).
  Painted in stack order, 7 crystals of 4 VMXi files would be hidden completely.
- **Pairing.** In both sets the sorted `images/*.jpg` and `masks/*.npz` have the same stems in the same order.
  The shapes agree with the raw's (`[237, 3, 1352, 1688]` and `[350, 3, 1024, 1224]`), and neither is square, so
  rows and columns cannot be swapped. In the previews of four crops the crystal outlines lie on the crystals and
  the drop outline on the drop's edge.
- **Cost.** `harness smoke` of the binding (two raws, four labels) fetched 6.1 MB.

The snippet's reading of the format was also tested on `.npz` files written for the purpose, through the loader
and `io` over the harness's range server (stored and deflated members, `np.savez` and `np.savez_compressed`,
nested zips, integer masks, byte-string labels, empty files first, and each refusal above); those tests are not
part of the snippet directory. The example binding's `snippets_commit` is the commit before this snippet's own (a
binding can't name the commit that adds it); a binding written by the worker names a commit that contains the
snippet.
