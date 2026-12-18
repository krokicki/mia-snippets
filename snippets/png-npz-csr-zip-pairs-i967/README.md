# png-npz-csr-zip-pairs-i967

Reads **PNG patches and the label maps kept for them as sparse matrices in NumPy `.npz` files**, paired by file
name: `<stem>.png` in one zip, `<stem>.npz` in another. One patch is one z plane.

It was written for STHELAR (S-BIAD2146), whose `labels.zip` holds one `.npz` per H&E patch of `images.zip`. Such
a file holds no image. It holds two SciPy CSR sparse matrices, each taken apart into four arrays under the
matrix's name:

```
inst_map_data  inst_map_indices  inst_map_indptr  inst_map_shape      nucleus instance ids
type_map_data  type_map_indices  type_map_indptr  type_map_shape      cell type of each nucleus
```

Row `r` of a matrix holds the values `data[indptr[r]:indptr[r + 1]]` at the columns
`indices[indptr[r]:indptr[r + 1]]`, and every pixel it does not store is 0. The snippet rebuilds the dense
(rows, columns) plane from the four arrays; rows are y and columns x. The `.npz` (a zip of `.npy` arrays) is read
with `zipfile` and `numpy.lib.format`, nothing is unpickled, and SciPy is not needed.

The two zips need not hold the same files. STHELAR's `images.zip` has 644,306 members and its `labels.zip`
587,555: four whole slides have no label file. An array given both zips holds only the names that both have, so
the raw is cut down to the patches that have a label, and a raw and a label given the same urls hold the same
patches in the same order.

## URLs

Every url names files of one of two kinds, told apart by the end of the file name (any case):

- `.png`: the patches;
- `.npz`: their label files.

A url is a zip member (`<zip url>::<member>`), a glob over a zip's members (`<zip url>::*.png`; `fnmatch` syntax,
`*` also crosses `/`), a glob over an HTTP directory index (`<dir url>/::*.npz`) or a plain url. The snippet takes
globs and expands them with `io.expand`. A file that ends in neither `.png` nor `.npz` raises, so end a glob in
the extension.

Files pair by **stem**: the file name without folders and without extension (`img/breast_s0_73.png` and
`breast_s0_73.npz` are one patch). Two files of one kind with the same stem raise.

- Urls of both kinds: the array holds the stems that have both a `.png` and an `.npz`. Give the raw and each of
  its labels the same urls. No shared stem at all raises with the first names of each side.
- Urls of one kind only: the array holds all the files named (patches without `matrix`, label files with it).

The planes are ordered by stem with digit runs counted as numbers (`breast_s0_73`, `breast_s0_74`,
`breast_s0_325`), so the patches of one slide follow each other by their number. To bind one slide, or one
patch, narrow the globs: `images.zip::breast_s0_*.png` with `labels.zip::breast_s0_*.npz`.

## Params, and how each is chosen

- **`matrix`**: the name of the sparse matrix to rebuild, the part of its arrays' names before `_data`,
  `_indices`, `_indptr` and `_shape`. With it the array is that matrix of the label files; without it, the
  patches. It needs no other tool: bind a label without it (urls of `.npz` files alone), or with any name the
  file does not have, and the error lists what the first file offers, for example

  ```
  params.matrix 'cell_map' is not a matrix of the file, which needs the arrays cell_map_data, cell_map_indices,
  cell_map_indptr, cell_map_shape; the file offers matrices (params.matrix): 'inst_map' (values int32 [40253],
  shape array int64 [2]), 'type_map' (values int32 [40253], shape array int64 [2])
  ```

  A matrix is a name for which all four arrays exist; the file's other arrays are listed after them. Two
  matrices of the same files are two `labels` entries. What the values mean the files do not say. For STHELAR:
  `inst_map` numbers the nuclei of a patch from 1 (`segmentation_type: instance`); `type_map` holds, on the same
  pixels, the cell type of each nucleus as the index of `annot_dicts_ct_1/cat2idx.json` plus 1, so 1 T_NK,
  2 B_Plasma, 3 Myeloid, 4 Blood_vessel, 5 Fibroblast_Myofibroblast, 6 Epithelial, 7 Specialized, 8 Melanocyte,
  9 Dead, and 0 background (`segmentation_type: semantic`).

## What it returns

- **Patches** (no `matrix`): `zcyx` with c = R, G, B for RGB files, `zyx` for grey files; uint8 or uint16 as the
  files store them, values unchanged. A single file is `cyx` or `yx`.
- **A matrix**: `zyx` (a single file `yx`) of the dtype of the matrix's stored values, which must be an integer
  or boolean type (STHELAR: int32). The height and width are the matrix's `shape` array.
- **z is a run of independent patches**, not depth: neighbours along z are not neighbours in the tissue.
- **voxel_size_nm** `None`: neither file states a pixel size.
- **access** `plane`: every plane is one file, fetched whole (`io.fetch`; the members of both zips are
  deflated), and a region of a plane costs that file. The last plane decoded is kept, since the boxes of one
  plane are asked for one after the other.
- **Open** expands the urls, which reads each zip's directory (about 92 MB for STHELAR's two zips, once per
  job and cached), and reads the first file: the first 33 bytes of the first patch (by range where the member
  is stored, the whole member where it is deflated) or the `shape` array and the header of `data` of the first
  label file. No pixel is decoded. Every other file is trusted to have the first file's height, width and dtype
  and is checked when its plane is read.

## Checked at read, with the file named

- a patch that does not decode to the first file's shape and dtype;
- a label file whose matrix has another shape or dtype than the first file's, or lacks one of its four arrays
  (the error lists what that file offers);
- arrays that are not a CSR matrix: `indptr` not of rows + 1 entries starting at 0 and never falling, `indices`
  and `data` of different lengths or not as many as `indptr` ends with, a column outside the matrix;
- a pixel stored twice (SciPy would add the two values up, which makes no sense for ids);
- a negative stored value.

## Limits

- **CSR only.** The files do not name their format. A matrix whose `indptr` has columns + 1 entries (CSC) is
  refused; a square CSC matrix cannot be told from a CSR one and would be read transposed. STHELAR's matrices
  are CSR: they have the same nonzero pixels as the members of the same name in `masks_cell_ids_nuclei.zip`,
  which `scipy.sparse.save_npz` wrote with `format: csr`, and they lie on the nuclei of the PNG.
- A file written by `scipy.sparse.save_npz` itself (arrays `data`, `indices`, `indptr`, `shape`, `format`
  without a name in front, as in `masks_cell_ids_nuclei.zip`) is not read: its arrays are listed under "other
  arrays".
- PNG files of 8 or 16 bits, grey or RGB. Palette files and files with an alpha channel are refused at open by
  their header.
- A file that is not what its name says is found when its plane is read, not at open, unless it is the first.
  STHELAR's `images.zip` holds one such member, `breast_s0_._577.png`, which is not a PNG; it has no label
  file, so an array given both zips does not hold it, and an array of `images.zip` alone would raise at its
  plane.
- Opening an array sorts all the names the urls give: about 8 s for each array of STHELAR's 587,555 patches.
- All files of one array have one height and width. Patches of several sizes need one array per size.

## Tested on

`examples/s-biad2146-sthelar-he-cell-types.yaml`: all 587,555 labelled 256×256 patches of STHELAR's
`data_40x`, with `inst_map` and `type_map` as labels. Sixty random planes of the three arrays equal a separate
decoding of the same members, and the raw and the labels name the same stems plane for plane.
