# npz-image-zip-member-krokicki-120

Reads **one 2D image per array from a NumPy `.npz` archive**: one of the archive's arrays, and for a 3-D array
one position along its first axis. The `.npz` is a zip member (`<zip url>::<member>.npz`) or a plain URL.

An `.npz` is a zip that holds one `<key>.npy` member per array (`np.savez` stores them, `np.savez_compressed`
deflates them). Inside a deposit's zip it is a zip in a zip, which no catalog snippet reads:
`image-npy-zip-member` takes a bare 2-D `.npy` and refuses an `.npz` by its first bytes. Here the outer zip is
the harness's (`io.open`, `io.fetch`), the inner one is read with `zipfile`, each `.npy` header with
`numpy.lib.format` and the data as raw bytes. Nothing is unpickled, and `numpy.load` is not used.

It is written for sets that keep their images as one stack per file, shape (n, y, x), where n counts
**independent 2D images** and is not a depth. Such a stack is not handed on as a `zyx` volume: its images have
no z spacing (a stage would have no voxel size for z) and neighbours along n are not neighbours in the sample.
Each image is its own `yx` array, and a mask is paired with its image by the binding's `pairs_with`.

## Params, and how each is chosen

Neither needs any other tool: open the file with what you know, and the error says what the file offers.

- **`key`**: the array's name as `numpy.load` gives it (`arr_0` for the member `arr_0.npy`; `arr_0.npy` is taken
  too). Optional when the `.npz` holds one array. Left out on a file of several, or naming an array the file
  does not have, `open_array` raises with the file's arrays, for example
  `arrays (dtype, stored shape): imgs (float64 [5, 40, 30]), two (int32 [40, 30])`. An array that cannot be
  read is listed with the reason in place of its shape.
- **`index`**: for a 3-D array, which of its n images this array is, `0..n-1` along the first axis. Required
  for a 3-D array; left out or out of range, the error states the array and the indices it takes:
  `params.index is required; array 'arr_0' is float64 [32, 128, 128] (n, y, x), a stack of 32 images: index
  takes a whole number 0..31, the image's position along the first axis`. A 2-D array is one image and
  refuses an `index`. A mask takes the index of the image it pairs with.

**URLs.** Exactly one `.npz` per array: a zip member, a plain URL, or a glob that matches one file. A file of n
images is n binding entries with the same url and `index: 0` to `n-1`.

## What it returns

- **axes** `yx`, **shape** (y, x) of the array's last two dimensions.
- **dtype** the array's own: bool, integer or float, in native byte order (a big-endian file is byte-swapped,
  the values unchanged). **Values** are the stored ones; nothing is rescaled.
- **voxel_size_nm** `None`: `.npy` and `.npz` carry no metadata. The pixel size is the record's to give.
- **Open** reads the first 8 bytes, the inner zip's directory and every array's `.npy` header (a few hundred
  bytes each, wherever the member lies), plus a stored array's 30-byte local zip header. No value is read. A
  stored outer member or a Range-capable plain URL is read through `io.open`; a deflated outer member, or a
  server without Range, raises `NeedsFetch` and the `.npz` is staged whole with `io.fetch`, once for all the
  arrays bound to it.
- **Access**
  - `file`: the `.npz` was staged at open (a deflated outer member). Rows are then read from disk.
  - `chunk`: read by range, the array stored in the `.npz` (`np.savez`) in C order. `read` asks only for the
    rows the region covers: their position follows from the directory, the header length and `index`.
  - `plane`: read by range, and the array deflated in the `.npz` (`np.savez_compressed`) or in Fortran order.
    A deflated array is inflated from its start up to the last row asked for and nothing is kept. A
    Fortran-ordered array's image lies spread through the whole array, so all of it is read at the first
    `read` and the image is kept.

## Refused at open, with the reason and the file's arrays

- a file that is not a zip (the first bytes are shown; a bare `.npy` is named as `image-npy-zip-member`'s);
- an object array (it would need pickle), a structured or complex dtype;
- an array of any rank but 2 or 3, or with an empty dimension;
- a `.npy` format version other than 1.0 and 2.0;
- an array whose member is shorter or longer than its header's shape and dtype make it.

## Known limits

- **A 3-D array is always taken as (n, y, x).** The file does not say what its first axis is, and there is no
  param to say otherwise: a `(y, x, samples)` colour image, or a true `(z, y, x)` volume that should keep its
  z, is not this snippet's to read. A 4-D array is refused.
- **One image per binding entry.** The harness opens every array of a binding before it reads. That is cheap
  here, since a staged `.npz` is fetched once and each further open reads its directory from disk (the example's
  256 arrays open in about 8 s, 3.9 MB fetched), but a set of many thousand images makes a long binding.
- **Deflated arrays cost their beginning on every read.** Image k of an `np.savez_compressed` stack is reached
  by inflating images 0 to k-1; the snippet keeps no inflated copy.
- **A stored array's bytes are read by position**, so the inner zip's CRC of that member is not checked. Its
  length is checked against the header at open, and a staged outer member's CRC is checked by the harness.
- **Each `read` opens the file again**, which for a stored outer zip member read by range is one more small
  request (the member's local header) per read.
- Only the example's layout was read from a real host: deflated outer zip, arrays stored by `np.savez`, C
  order, little-endian, 3-D. Stored outer members and plain URLs, `np.savez_compressed`, Fortran order,
  big-endian, bool and 2-D arrays were read from files written for the purpose and compared with the arrays
  they were made from.

## Example

`examples/figshare-12153498-xray-microct-thalamocortical.yaml`: synchrotron X-ray microCT crops of a mouse
thalamocortical sample with manual masks of myelinated axons, blood vessels and cells. One 8.4 MB zip at
figshare; `analysis_notebooks/data/` holds `imgs_<region>.npz` and `masks_<region>.npz` for four regions (ctx,
str, trn, zi), every member deflated in the outer zip. Each `.npz` holds one array, `arr_0`, stored
(`np.savez`), `.npy` 1.0, C order, little-endian, (32, 128, 128). The binding has all 128 images as raws and
their 128 masks as labels. What was found:

| file | array | values |
| --- | --- | --- |
| `imgs_*.npz` | `float64`, 4,194,432 B | 0..1, every value a multiple of 1/255 (8-bit images rescaled) |
| `masks_ctx.npz`, `masks_zi.npz` | `int32`, 2,097,280 B | ids 0, 2, 3 in every mask |
| `masks_str.npz`, `masks_trn.npz` | `int32` | ids 0, 1, 2, 3 in every mask |

The 2 x 128 images read here equal `numpy.load(...)['arr_0'][index]` of the staged files value for value. None
of the 128 masks is empty; id 0 (unlabelled) covers 96 % of ctx, 78 % of str, 37 % of trn and 89 % of zi. On
eight test crops (`harness crop --n 8`, one whole 128x128 image each) the label outlines follow the cell
bodies, the vessels and the axon bundles of their images. The example binding's `snippets_commit` is the commit
before this snippet's own (a binding can't name the commit that adds it); a binding written by the worker names
a commit that contains the snippet.
