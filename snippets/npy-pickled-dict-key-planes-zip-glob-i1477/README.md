# npy-pickled-dict-key-planes-zip-glob-i1477

Reads **one key of a set of `.npy` files that each hold a pickled dict of 2-D maps, as one `zyx` array, one
file per z plane**, the files chosen by a glob over the members of a zip. These are the label files of
HoVer-Net style nucleus datasets: `np.save(name, {'inst_map': ..., 'type_map': ...})`, one file per image patch.

Why it exists: such a file is not an array file. It is a `.npy` whose dtype is object and whose content, after
the header, is a pickle stream of a dict. Loading it takes `allow_pickle=True`, which runs whatever the stream
names, and SPEC §5 forbids that. `npy-planes-zip-glob-krokicki-179` therefore refuses the file, and
`cellpose-seg-npy-zip-member-krokicki-273`, which reads one such file without unpickling, is one file per
array: the 5,591 label files of the example, two keys each, would be 11,182 label entries (and 5,591 raw
entries), each opened before anything is read. This snippet binds the set as one stack per key and opens it by
reading one file.

## How it reads without unpickling

A pickle stream is a program for a small stack machine. `_walk` runs that program with every opcode that would
import, call or set state replaced by one that only records it (the walk of
`cellpose-seg-npy-zip-member-krokicki-273`, copied, as snippets share no code):

- a global (`GLOBAL`, `STACK_GLOBAL`) becomes a pair of names, never imported;
- a call (`REDUCE`, `NEWOBJ`, `NEWOBJ_EX`) becomes a record of what would have been called with which arguments,
  never made; `BUILD` keeps the state beside that record;
- a bytes value (`BINBYTES` and its kin) becomes its position and length in the file and is skipped, not read;
- numbers, strings, `None`, tuples, lists, dicts and the memo (`BINPUT`, `MEMOIZE`, `BINGET`) work as in pickle. A
  dict is kept as its pairs, so no key is hashed.

In the result a numpy array is recognisable by shape alone: the call `numpy.core.multiarray._reconstruct`
(`numpy._core.multiarray._reconstruct` since numpy 2) with the state `(version, shape, dtype, Fortran order,
bytes)`, the dtype being the call `numpy.dtype('i4', ...)` with its byte order in its state. From the array under
the key asked for the snippet takes shape, dtype, order and where the bytes lie, checks that their length is
height x width x itemsize, and reads rows from there by position. The memo matters: the dtype of the second map
of a file is a reference to the dtype built for the first, so a search for the bytes that follow the string
`type_map` would not find it.

The snippet does not import `pickle` or `pickletools`; the opcodes it knows are in `snippet.py`.

## What it presents

- **URLs.** Each url is a zip member glob `<zip url>::<pattern>` (`fnmatch` syntax; `*` also crosses `/`), a
  zip member `<zip url>::<member>` or a plain `.npy` url. A glob is expanded with `io.expand` and sorted by
  member name as strings; several urls are concatenated in binding order, and a file named twice raises. A zip
  glob that matches nothing raises with what the zip holds, as `<folder>/*.<extension>` patterns and their
  counts (`set/fold1/images/*.png (1500), set/fold1/labels/*.npy (1500), ...`): the glob is chosen from that
  list or from `harness list <zip url>`.
- **Axes.** Always `zyx`, also for one file (a stack of one plane). A map's first axis is `y`, its second `x`.
  The z axis is a stack of independent patches in member name order, not depth.
- **dtype.** The key's own in the first file: bool, any integer or any float, in the native byte order (a
  big-endian array is byte-swapped, its values unchanged). Values are returned as stored: ids are not
  renumbered, nothing is scaled or cast. The harness takes a label of a bool or integer type only.
- **Open.** `open_array` expands the urls, makes the `pictures` check where that param is given (from the zip's
  directory, which the expansion has read already), and walks the first file: the array's height, width and
  dtype are those of the key there. For a deflated zip member that is one request for the member (nothing of a
  deflated member can be read without all of it); of a stored member or a plain url only the blocks that hold
  opcodes are read. No other file is touched, so a set of thousands is not fetched to open it.
- **Read.** `read` walks the files of the z planes it is asked for and checks each against the first: a file
  whose dict lacks the key, or holds it with another shape or dtype, raises at `read` of its plane, naming the
  file and what it holds. A C-ordered array gives the rows the region covers and no more; a Fortran-ordered one
  is read whole and kept while its plane is being read. The last file walked is kept, so the patches of one
  plane walk it once. Two arrays that read two keys of the same files (`inst_map` and `type_map`) fetch each
  file once: `io` keeps a fetched member in the job's cache.
- **Access.** `plane` when the first file had to be staged whole (a deflated member, a server without Range) or
  its array is Fortran-ordered: one file is one z plane and any region of it costs the file. `chunk` when the
  first file's array is C-ordered and read by range through `io.open` (a stored member, a plain url).
- **Voxel size.** `None`: the file is a dict of arrays and states no pixel size.

## Params and how they are chosen

- **`key`**: the key of the dict to read, the same in every file. It is chosen from the snippet's own error:
  bind without `key` and `harness smoke` raises with every key of the first file and what it holds, the ones
  that fit (a 2-D bool, integer or float array) first, e.g.

  ```
  params.key is needed: the name of the key to read from the dict of every file. The first file is
  ...BC-MultiSet-50.zip::BC-MultiSet-50/fold1/labels/15866_Crop_10_y0_x0.npy; it holds: 'inst_map' (int32 array
  256x256), 'type_map' (int32 array 256x256). params.key names the key to read, one that holds a 2-D bool,
  integer or float array
  ```

  A key that is not in the file, or that holds something else (a list, a 3-D array, a string array), raises
  with the same list. No other tool has to open the file. Which key means what is the dataset's convention; for
  HoVer-Net style files `inst_map` is one id per nucleus (0 background) and `type_map` the class id of each
  nucleus pixel (0 background), and each is bound as its own label entry.
- **`pictures`** (optional): the glob of the pictures the files belong to, over the members of the same zip:
  the `glob` of the raw array that the label pairs with (`jpeg-png-zip-rgb-glob` and its kin take one), e.g.
  `set/fold[1-4]/images/*.png`. A label pairs with its raw plane for plane, and nothing but two sort orders
  says that plane k of one is the file of plane k of the other. With `pictures`, open checks it from the zip's
  directory, without reading a picture: the pictures sorted by member name and the files the urls name must
  have the same file stems (the name without folders and last extension) in the same order. Where they do not,
  open raises with the files that have no picture, the pictures that have no file, or the first plane where the
  two orders differ. The pictures of several zips are taken zip after zip in the order the urls first name
  them, as a raw array over those zips orders them. Give it whenever the raw is a glob over the same zip;
  leave it out for files that are not zip members (it raises there).

## What is refused, with the reason in the message

- a file that does not start with the `.npy` magic bytes (an `.npz` is named as such), a `.npy` format version
  other than 1.0, 2.0 or 3.0, a header that does not parse;
- a plain `.npy` array (not an object array): `npy-planes-zip-glob-krokicki-179` reads those;
- an object array that holds anything but one dict (a list of dicts, an array of strings);
- a pickle stream of a protocol other than 3 or 4 (`np.save` under Python 3 writes 3, or 4 with newer numpy;
  protocol 2 of Python 2 and protocol 5 keep an array's bytes in other ways), an opcode outside what `np.save`
  writes for a dict of arrays, lists, strings and numbers (named in the error), a stream that is damaged or
  cut short;
- a key that holds anything but a non-empty 2-D bool, integer or float array, or whose bytes are not height x
  width x itemsize long.

At open these concern the first file; for a later file they are raised at `read` of its plane.

## Known limits

- Only the first file is walked when the array is opened. A later file that differs shows when its plane is
  read: in a crop round, or with `harness describe --binding ... --planes N`. There is no param that leaves
  files out or pads them: an array has one height, width and dtype, and files of another shape are bound as
  their own array with urls that name them.
- `pictures` compares names, from the zip's directory. It does not read a picture, so it does not check a
  picture's height and width against its map's; the harness compares the two arrays' shapes.
- Over HTTP every deflated member is its own request, made when its plane is first read. Zenodo limits the
  requests of a client address, and the harness waits when a window is used up, so reading many planes from
  there is slow, not wrong.
- The z order is the member name order as strings. Names with unpadded numbers do not sort numerically; that is
  harmless for independent patches, and `pictures` checks that the raw's order is the same one.
- Float values that are not finite (NaN, inf) are returned as stored.

## Example

`examples/zenodo-20717567-bc-multiset-breast-nuclei.yaml`: BC-MultiSet, 256x256 H&E patches of invasive breast
carcinoma with per-nucleus annotation, one zip at Zenodo (684.6 MB). Four folds, each with `images/<stem>.png`
and `labels/<stem>.npy`; `jpeg-png-zip-rgb-glob` reads the pictures and this snippet the two keys of the label
files, each key a label entry that pairs with the one raw.

| array | files | shape | dtype |
| --- | --- | --- | --- |
| raw `fold[1-4]/images/*.png` | 5,591 | 5591 x 3 x 256 x 256 (`zcyx`) | uint8 |
| label `inst_map` of `fold[1-4]/labels/*.npy` | 5,591 | 5591 x 256 x 256 (`zyx`) | int32 |
| label `type_map` of the same files | 5,591 | 5591 x 256 x 256 (`zyx`) | int32 |

What was looked at while the snippet was written:

- **Every file, by the zip's directory.** 5,591 pictures and 5,591 label files (fold1 1,500, fold2 1,386, fold3
  1,554, fold4 1,151 of each). Sorted by member name, the two lists have the same file stems in the same order
  and each pair lies in one fold; no stem occurs twice. That is what `pictures` checks at open, and open
  passes; with the pictures of two folds only (`fold[12]`) it raises, naming 2,705 files without a picture.
  All label members are deflated (so `access` is `plane`; a member is 905 to 11,642 bytes in the zip, 21.7 MB
  for all of them) and every one is 524,733 bytes uncompressed: two 256 x 256 int32 maps and 445 bytes of
  header and opcodes. No file can hold a map of another shape or dtype without differing in size.
- **The files.** `.npy` 1.0, object dtype, shape `()`, then a pickle stream of protocol 3: a dict with the keys
  `inst_map` and `type_map`, each a C-ordered little-endian int32 array of 256 x 256.
- **Three planes against an independent parse.** Planes 0, 2886 and 5590 (the first file of fold1, the first of
  fold3, the last of fold4), read through the snippet and the harness's `io`, whole and as a region with steps
  in both directions, equal what `pickletools.genops` finds in the same file (a static listing of the opcodes,
  which executes nothing; not part of the snippet): the first 262,144-byte value is `inst_map`, the second
  `type_map`.
- **Values.** `inst_map` holds the ids 1 to n without gaps (n = 11, 19, 2 on those planes; 9%, 9% and 1.5% of
  a plane is nonzero). `type_map` holds 0 and the class ids 1 and 2 there; it is nonzero exactly where
  `inst_map` is, and every nucleus has one class. Which class id is which cell type the record does not say
  (`class_weights.txt` lists four unnamed pixel classes, 0 to 3).
- **Alignment.** The outlines of `inst_map` drawn over the picture of the same plane follow the dark nuclei on
  all three planes, so y and x are not swapped and plane k of the label is plane k of the raw. The pictures'
  mean sample value is 144, 135 and 165 under the nuclei against 198, 183 and 193 elsewhere.
- **Cost.** `harness smoke` of the binding fetched 3.0 MB from an empty cache: the zip's directory, the block
  that holds the first picture and the first label file, once for both keys. Zenodo answered most of the
  harness's requests with 429 while this was tested (the window of the client address was used up); the
  harness waited each time, and smoke took 8 minutes for its four range requests (143 answers of 429 and
  7 minutes of waits before them).

The snippet's reading of the format was also tested on files written for the purpose, through the loader and
`io` over the harness's range server: deflated and stored members, plain urls, both keys, regions with steps,
negative steps and single indices against numpy's own indexing, C and Fortran order, both byte orders, bool,
integer and float dtypes, a non-contiguous array, `.npy` versions 1.0 to 3.0 with pickle protocols 3 and 4, a
later file with another shape, another dtype or without the key, `pictures` (agreeing stems, files without a
picture, pictures without a file, the same stems in another order, a pattern that matches nothing), each
refusal above, and a stream that would run a command if it were unpickled (it is walked, and the command does
not run). Those tests are not part of the snippet directory. The example binding's `snippets_commit` is the
commit before this snippet's own (a binding can't name the commit that adds it); a binding written by the worker
names a commit that contains the snippet.
