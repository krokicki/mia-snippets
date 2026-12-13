# cellpose-seg-npy-zip-member-krokicki-273

Reads **one 2-D array out of a Cellpose `_seg.npy` file**, by default its `masks` (one id per cell, 0
background), as `yx`. The file is a zip member or a plain URL; one file is one array.

Why it exists: a `_seg.npy` is not an array file. Cellpose writes it with `np.save(name, {...})`, so it is a
`.npy` whose dtype is object and whose content, after the header, is a pickle stream of a dict. Loading it takes
`allow_pickle=True`, which runs whatever the stream names, and SPEC §5 forbids that. `image-npy-zip-member` and
`npy-planes-zip-glob-krokicki-179` therefore refuse the file. This snippet reads it **without unpickling**.

## How it reads without unpickling

A pickle stream is a program for a small stack machine. `_walk` runs that program with every opcode that would
import, call or set state replaced by one that only records it:

- a global (`GLOBAL`, `STACK_GLOBAL`) becomes a pair of names, never imported;
- a call (`REDUCE`, `NEWOBJ`, `NEWOBJ_EX`) becomes a record of what would have been called with which arguments,
  never made; `BUILD` keeps the state beside that record;
- a bytes value (`BINBYTES` and its kin) becomes its position and length in the file and is skipped, not read;
- numbers, strings, `None`, tuples, lists, dicts and the memo (`BINPUT`, `MEMOIZE`, `BINGET`) work as in pickle. A
  dict is kept as its pairs, so no key is hashed.

In the result a numpy array is recognisable by shape alone: the call `numpy.core.multiarray._reconstruct`
(`numpy._core.multiarray._reconstruct` since numpy 2) with the state `(version, shape, dtype, Fortran order,
bytes)`, the dtype being the call `numpy.dtype('u2', ...)` with its byte order in its state. From the array under
the key asked for the snippet takes shape, dtype, order and where the bytes lie, checks that their length is
height x width x itemsize, and reads rows from there by position. The memo matters: in the files here the dtype
of `masks` is often a reference to the dtype built for `outlines` before it, so a search for the bytes that
follow the string `masks` would not find it.

The snippet does not import `pickle` or `pickletools`; the opcodes it knows are in `snippet.py`.

- **URLs.** One file per array: a zip member `<zip url>::<member>` or a plain url. A glob is taken when it
  matches exactly one file; more files raise (files of a set differ in shape, so they are not stacked).
- **Axes.** `yx`: the array's first axis is `y`, its second `x`, as Cellpose keeps them.
- **dtype.** The array's own: bool, any integer or any float, in the native byte order. Values as stored. Cellpose
  keeps `masks` as uint16 or uint32; both occur in the example's zip (a uint32 one there holds 120 cells).
- **Open.** `open_array` reads the `.npy` header and walks the stream to its end, skipping every bytes value. A
  deflated zip member is staged whole for that (one request); of a stored member or a plain url only the blocks
  that hold opcodes are fetched.
- **Read.** The rows the region covers, by position, from the staged file or by range. A Fortran-ordered array
  is read whole once.
- **Access.** `file` when the file was staged whole (a deflated member, a server without Range) or the array is
  Fortran-ordered; `chunk` when rows are read by range.
- **Voxel size.** `None`: the file states no pixel size (`diameter` is a cell diameter in pixels).

## Params and how they are chosen

None is needed to read the masks; bind without params.

- **`key`** (default `masks`): another key of the file's dict that holds a 2-D bool, integer or float array, e.g.
  `outlines` (the outline pixels of each cell, carrying the cell's id). It is chosen from the snippet's own
  error: a key that is missing, or holds something else, raises with every key of the file and what it holds,
  the ones that fit first, e.g.

  ```
  ...::data/MERSCOPE/train/Ctrl172c_slide6_batch6_patch_6_seg.npy: no key 'mask' in the dict of this file; it
  holds: 'outlines' (uint16 array 740x740), 'colors' (uint8 array 162x3), 'masks' (uint16 array 740x740),
  'chan_choose' (list of 2), 'filename' (str), 'flows' (list of 5), 'ismanual' (bool array 162),
  'manual_changes' (list of 52), 'model_path' (int), 'flow_threshold' (float), 'cellprob_threshold' (float),
  'normalize_params' (dict of 9), 'restore' (None), 'ratio' (float), 'diameter' (float). params.key names the
  key to read, one that holds a 2-D bool, integer or float array (default 'masks')
  ```

  So `harness smoke` with a wrong `key` lists the choices; no other tool has to open the file.

## The two kinds of file

Both are read the same way, and which one a file is does not have to be known:

- **masks only** (the dataset's augmented and resampled copies): a dict with the one key `masks`.
- **as the Cellpose GUI saves it**: `outlines`, `colors`, `masks`, `chan_choose`, `filename`, `flows` (a list of
  arrays), `ismanual`, `manual_changes`, `model_path`, `flow_threshold`, `cellprob_threshold`, and by Cellpose
  version also `img`, `normalize_params`, `restore`, `ratio`, `diameter`. The keys other than the one read are
  walked and skipped; `flows` is most of such a file and none of it is read.

## What is refused, with the reason in the message

- a file that does not start with the `.npy` magic bytes (an `.npz` is named as such), a `.npy` format version
  other than 1.0, 2.0 or 3.0, a header that does not parse;
- a plain `.npy` array (not an object array): the message names the snippets that read those;
- an object array that does not hold exactly one dict;
- a pickle stream of a protocol other than 3 or 4, the two `np.save` writes under Python 3 (in the files here, 3
  with numpy 1's module names and 4 with numpy 2's); protocol 2 (Python 2) and protocol 5 keep an array's bytes
  in other forms;
- an opcode outside what `np.save` writes for a dict of arrays, lists, strings and numbers (persistent ids,
  extension codes, out-of-band buffers, the text opcodes of protocols 0 and 1), named with its position;
- a stream that is damaged or cut short, or an array whose bytes are not as long as its shape and dtype say;
- a key that is missing or does not hold a 2-D, non-empty bool, integer or float array (a `(z, y, x)` mask of
  a 3-D Cellpose run is not split into planes here), with the keys of the file.

## Known limits

- One file per array, so a set is bound pair by pair and each open of a deflated member is a request. Zenodo
  limits the requests of a client address; the harness waits when a window is nearly used up, so a binding of
  many pairs is slow there, not wrong.
- A file's masks may be empty: of the ten files looked at, one as-saved MERSCOPE file
  (`MERSCOPE/train/WT710_slide15_batch9_patch_9586.8_3634.9_seg.npy`) holds no cell (`masks` all 0, `colors`
  0x3). Two more members have its size to within 26 bytes (12.0 MB, against 18.5 to 43.2 MB of the other
  as-saved MERSCOPE files) and are very likely empty as well. A pair bound with such a label has nothing to
  crop on.
- The ids are returned as stored. Whether they are consecutive, or what an augmented copy's ids have to do with
  its original's, is not looked at.
- The walk keeps every small value of the stream in memory (numbers, strings, the list structure), not the
  bytes of arrays. A file that holds millions of Python numbers in lists would be slow to open.

## Example

`examples/zenodo-22780381-spatialbench-cellpose-spleen.yaml`: Cellpose training and test patches of mouse spleen
sections imaged on MERSCOPE and Xenium, one zip at Zenodo (`data.zip`, 938.5 MB, 376 members, all deflated): 149
PNG and 39 RGB TIFF images, each with a `<stem>_seg.npy` beside it. The images are read by
`image-npy-zip-member` (`cyx`, 3 samples), the labels by this snippet. Six pairs are bound, chosen to hold every
kind of file in the zip:

| pair | image (under `data/`) | `masks` | cells | the `_seg.npy` |
| --- | --- | --- | --- | --- |
| 0 | `Xenium/train/Ctrl172c_slide6_batch6_patch_6_downsampled.png` | 376 x 376 uint16 | 159 | masks only; protocol 3, numpy 1; 0.28 MB |
| 1 | `MERSCOPE/train/Ctrl172c_slide6_batch6_patch_6.png` | 740 x 740 uint16 | 162 | as saved, 15 keys; protocol 4, numpy 2; 18.5 MB |
| 2 | `MERSCOPE/train/Ctrl172_slide16_batch10_patch_2584.3_5976.1.png` | 1000 x 1000 uint32 | 120 | as saved, 12 keys; protocol 3, numpy 1; 21.3 MB |
| 3 | `Xenium/train/Ctrl173_slide5_batch3_cX2475.50_cY2163.20.tif_DAPI_Cellbound_intRNA.png` | 130 x 143 uint16 | 25 | as saved, 12 keys; protocol 3, numpy 1; 0.9 MB |
| 4 | `MERSCOPE/train/Ctrl172c_slide6_batch6_patch_6_aug_11.png` | 740 x 740 uint16 | 159 | masks only; protocol 3, numpy 1; 1.1 MB |
| 5 | `Xenium/train/Ctrl172c_slide6_batch6_patch_6_aug_11_downsampled.tif` | 376 x 376 uint16 | 159 | masks only; protocol 3, numpy 1; 0.28 MB |

Pair 0 is the record's sample. Pairs 0, 4 and 5 are the dataset's derived copies of pair 1's patch (resampled to
Xenium's pixel size, augmented, and both): the same field of view four times, bound here to cover the kinds of
file, not because a production binding should hold a scene four times.

What was looked at while the snippet was written:

- **The zip's directory.** All 376 members are deflated, so every array is staged whole and `access` is `file`.
  The 188 `_seg.npy` members are 0.28 to 43.2 MB unpacked. By name 126 are derived copies (`_aug_11`,
  `_downsampled` or both), masks only in the six looked at, and 62 are as saved (48 MERSCOPE, 14 Xenium), with
  all their keys in the four looked at.
- **Nine files against numpy.** The `_seg.npy` of pairs 0 to 4 and four more (a 508 x 508 resampled one, two
  augmented 1000 x 1000 ones with uint16 and uint32 masks, and the empty one named above) were read with this
  snippet and with numpy's own array reconstruction, through an unpickler that resolves only numpy's array
  globals (`_reconstruct`, `ndarray`, `dtype`) and refuses every other: `masks`, and `outlines`, `colors` and
  `img` where a file has them, are equal in shape, dtype and every value, whole and on a stepped region.
- **The masks on their images.** Each label has its image's height and width. Outlines of the masks drawn over
  the six images follow the cells, also on the augmented copies (the augmentation changes intensities, not
  geometry) and on the 130 x 143 Xenium patch. In each pair the image is brighter inside the masks than outside
  (mean of the three samples 84 to 127 inside, 27 to 58 outside), and the ids are 1 to n without gaps.
- **Record against files.** The record gives `masks` as uint16; pair 2's is uint32 (120 cells, so the width is
  Cellpose's choice at saving, not a need). `harness smoke` warns of it; the values are read as stored.
- **Harness.** `harness smoke` opened the twelve arrays and read a patch (15.6 MB fetched from an empty cache:
  the zip's directory and the twelve members). `harness crop --n 8` drew 8 crops, four of them moved onto
  annotated pixels, none rejected for missing labels; `harness verify` found the PNGs, boxes and labels in order
  and one complaint per crop, `crop.json has no licence`, which is a field of the record, not of a reader.

The reading of the format was also tested on files written for the purpose, through the loader and `io` over the
harness's range server: the walk against `pickle.loads` of the same stream for protocols 3 and 4 (numbers, long
integers, strings, tuples, lists and dicts over the batch size, memo references, arrays of both byte orders and
both memory orders); every opcode `pickletools` lists is either walked or among the refused ones; a stream
whose `__reduce__` names `os.system` is walked without it being imported or run; deflated and stored members,
plain urls, a server without Range, a glob of one file; bool, integer and float dtypes; regions with steps,
negative steps and single indices against numpy's own indexing; that a region of a 45 MB file read by range
fetches under 2 MiB for the rows and under an eighth of the file to open it; `key`; and each refusal above. Those
tests are not part of the snippet directory. The example binding's `snippets_commit` is the commit before this
snippet's own (a binding can't name the commit that adds it); a binding written by the worker names a commit
that contains the snippet.
