# cellpose-seg-npy-zip-member-krokicki-340

Reads the instance id map of one Cellpose `_seg.npy` file as a label array: `yx` for a 2-D segmentation, `zyx`
for a 3-D one, values as stored (0 is background, n is the n-th cell). The file is a zip member
(`<zip url>::<member>`) or a plain URL. It reads **labels only**; the image beside the file is bound with an
image snippet (`tiff-zip-member-krokicki-17` in the example).

It exists because no catalog snippet reads a `_seg.npy`. The `.npy` readers (`image-npy-zip-member`,
`npy-planes-zip-glob-krokicki-179`) read arrays of numbers and refuse an object array, since its values are
pickled, and SPEC §5 forbids `pickle` and `allow_pickle`.

## The file

`np.save(<stem>_seg.npy, dict)`, as the Cellpose GUI and `cellpose.io.masks_flows_to_seg` write it: a `.npy`
file whose header says dtype object and shape `()`, followed by a pickle of that 0-d object array, whose one
object is a dict. In the files this was written for the dict holds `outlines`, `colors`, `masks`, `chan_choose`,
`filename`, `flows`, `ismanual`, `manual_changes`, `model_path`, `flow_threshold` and `cellprob_threshold`.
`masks` is the id map on the image grid; `outlines` holds the same ids on the outline pixels only.

**The pickle is never unpickled.** The snippet walks its opcodes as bytes and keeps what they say as inert
values:

- `None`, booleans, ints, floats, strings, lists, tuples and dicts are built as themselves;
- a bytes value (`BINBYTES`, `SHORT_BINBYTES`, `BINBYTES8`) is not read: its offset in the file and its length
  are kept, and the walk seeks past it. That is where an array's values are;
- a name the pickle would import (`GLOBAL`, `STACK_GLOBAL`) stays a pair of strings, and a call it would make
  (`REDUCE`, `NEWOBJ`, `NEWOBJ_EX`) or a state it would set (`BUILD`) is recorded as "this name, these
  arguments, this state". Nothing is imported, called or constructed, whatever the name is.

The entry asked for must then be exactly what `numpy.ndarray.__reduce__` gives for a plain array:
`numpy.core.multiarray._reconstruct` (or `numpy._core...`, as numpy 2 names it) of `numpy.ndarray`, with the
state `(1, shape, dtype, fortran order, bytes)`, the dtype being `numpy.dtype(<code>, False, True)` with the
state `(3, byte order, None, None, None, ...)`. Shape, dtype and order are read from that, and the values from
the file at the offset of the bytes. The other entries of the dict are walked and never interpreted, so what
they hold (flows, numpy scalars, objects of other classes) does not matter.

Opcodes read: `PROTO` (2 to 5), `FRAME`, `STOP`, `MARK`, `POP`, `NONE`, `NEWTRUE`, `NEWFALSE`, `BININT`,
`BININT1`, `BININT2`, `LONG1`, `BINFLOAT`, `BINUNICODE`, `SHORT_BINUNICODE`, `BINUNICODE8`, `BINBYTES`,
`SHORT_BINBYTES`, `BINBYTES8`, `EMPTY_DICT`, `EMPTY_LIST`, `EMPTY_TUPLE`, `TUPLE`, `TUPLE1`-`3`, `APPEND`,
`APPENDS`, `SETITEM`, `SETITEMS`, `BINPUT`, `LONG_BINPUT`, `MEMOIZE`, `BINGET`, `LONG_BINGET`, `GLOBAL`,
`STACK_GLOBAL`, `REDUCE`, `BUILD`, `NEWOBJ`, `NEWOBJ_EX`. Any other opcode raises, naming it and its byte
offset: the text opcodes of protocols 0 and 1, `INST`, `OBJ`, persistent ids, extensions, sets, Python 2
strings, out-of-band buffers. A truncated file, bytes after `STOP` and a malformed stack raise too.

## Params

- **url**: exactly one file, `<zip url>::<member>_seg.npy` or a plain URL. No glob: the files of a set are
  bound one per label entry, each paired with its image (they may differ in dtype, as here).
- **`key`** (optional, default `masks`): the entry of the dict to read. **How to choose it:** leave it out.
  `masks` is the entry every `_seg.npy` has and the one that is the label. Set it only for another id map of
  the same dict, e.g. `outlines`. The entry must be a 2-D or 3-D bool or integer array. When the file has no
  such key, or the entry is something else, the error lists every key of the dict with what it holds and names
  the ones that can be read, e.g.

  ```
  no entry 'mask' (params.key) in this file; the file's dict holds 'outlines' (uint16 (2048, 2048)), 'colors'
  (uint8 (108, 3)), 'masks' (uint16 (2048, 2048)), 'chan_choose' (list of 2), 'filename' (str), 'flows' (list
  of 5), 'ismanual' (bool (108,)), 'manual_changes' (list of 0), 'model_path' (str), 'flow_threshold' (0.4),
  'cellprob_threshold' (0.0); the entries that can be read as labels (2-D or 3-D bool or integer arrays) are
  'outlines', 'colors', 'masks'
  ```

  "Can be read" is about the entry's type only (`colors` is a small integer table, not a label); the label is
  the one on the image's grid, and smoke refuses a label whose shape is not its raw's.

No param needs `harness describe`: the default fits a Cellpose file, and the error above is the listing.

## What is returned

- **Axes** `yx` for a 2-D entry, `zyx` for a 3-D one (Cellpose's order for a 3-D segmentation).
- **dtype** as stored (`uint16` or `uint32` in the example; Cellpose picks the smallest that holds the ids), in
  the native byte order. Values are not changed: ids are whatever the file holds.
- **Voxel size** `None`: a `_seg.npy` states none.
- **Access.** A deflated zip member cannot be read in part, so it is staged whole with `io.fetch` and the array
  reports `file`; a region then costs nothing more. A stored member or a plain URL is read by range and reports
  `chunk`: `open_array` walks the opcodes (the 1 MiB blocks that hold them; array values are seeked past), and
  `read` reads the rows of the region it is asked for. A Fortran-ordered entry is read whole (`file`).
- **Checks at open**: the `.npy` header (magic, version, dtype object, shape `()`), the whole pickle stream, the
  dict, the entry's description, and that the bytes the pickle holds for it are `shape x itemsize` long.

## Known limits

- One file per array; no glob, no stack of files.
- Only the entry itself is checked. Whether `masks` was drawn by a person or predicted by a model is not read
  from the file (`ismanual` says it per id and is not interpreted): the binding's `label_key` states it.
- An entry that is not a plain C- or Fortran-ordered `numpy.ndarray` of bool or integers raises: a float or
  structured array, a masked array or other subclass, a list of arrays, a 1-D or 4-D array.
- A protocol 2 pickle written by Python 3 holds an array's bytes as text, not as bytes, and raises saying so;
  `np.save` has written protocol 3 or 4 for years, and Cellpose runs on Python 3 only.
- A deflated member is fetched whole although the label is a small part of it: here a `_seg.npy` is 45 to
  181 MB (its flows and edit history), of which `masks` is 8 or 16 MB. Zip gives no way to read part of a
  deflated member.
- On real data only protocol 3 pickles in deflated members, with 2-D `uint16` and `uint32` masks, were read.
  Protocol 4 (what current numpy writes), stored members and plain URLs, 3-D, Fortran-ordered, big-endian,
  signed and bool entries go through the same code and were exercised on a local range server with synthetic
  files only.

## Example

`examples/zenodo-13833478-mudrapp-seq-influenza-mdck-cellpose.yaml`: one 4.8 GB zip at Zenodo with the training
sets of two Cellpose models, every member deflated: five DAPI images with nucleus masks
(`data/training/cellpose/nuclei/`) and seven 3-sample images with cell masks (`.../cells/`), each image
`<stem>.tif(f)` beside its `<stem>_seg.npy`. The raws are `tiff-zip-member-krokicki-17` as the draft had them;
each of the twelve labels is the `masks` entry of the image's `_seg.npy`.

Tested on the real zip: smoke passes (twelve raws, `[2048, 2048]` and `[2048, 2048, 3]`, and twelve labels
`[2048, 2048]`; 939 MB fetched, the whole of every member it opens), and a crop run wrote crops with their
labels, whose overlays show the outlines along cell borders. All twelve files are protocol 3 pickles with the
same eleven keys. `masks` is `uint32` in `nuclei/..._fov1_seg.npy` and `uint16` in the other eleven. For every
file: the array read whole and by twenty random 256x256 regions equals the bytes that a separate listing of the
opcodes (`pickletools.genops`, which executes nothing) finds after the key `masks`; the ids are exactly 1..N with
N the length of the file's `ismanual` (29 to 108 per image); and `outlines` is nonzero only where it equals
`masks`. The DAPI images are about twice as bright inside the nucleus masks as inside the same masks transposed
or mirrored (0.0026 to 0.0032 against 0.0013 to 0.0019), and an overlay shows the outlines on the nuclei. The
cell masks cover 39 to 87 % of their images, so that measure says little there (inside the masks is brighter than
the image mean in all seven).

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
