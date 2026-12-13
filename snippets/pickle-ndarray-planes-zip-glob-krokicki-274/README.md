# pickle-ndarray-planes-zip-glob-krokicki-274

Reads a set of **2-D NumPy arrays saved one per file with Python's `pickle`** (`pickle.dump(array, file)`, usually
named `.pkl`) as one `zyx` array, **one file per z plane**, the files chosen by a glob over the members of a zip
(or over an HTTP directory, or named one by one).

Why it exists: the cell segmentations of `s-biad1654-zebrafish-palmskin-size-classes` are in the dataset only as
pickled `uint16` id images (`*.seg1.pkl`, `*.seg2.pkl`), one beside each raw image. The PNGs next to them are
colour renderings in which different cells share a value. No snippet read a pickle, and none may use the `pickle`
module (SPEC §5).

## Nothing is unpickled

A pickle is a program for a small stack machine, and running one can import and call anything. The pickle of a
plain array is a short, fixed program around the array's own bytes. The dataset's files are 149 bytes of opcodes,
1,048,576 bytes of values and 14 more bytes of opcodes:

```
PROTO 4
numpy.core.multiarray._reconstruct(numpy.ndarray, (0,), b'b')          REDUCE
  state (1, (1024, 512), <dtype>, False, <1,048,576 bytes>)            BUILD
  <dtype> = numpy.dtype('u2', False, True)                             REDUCE
    state (3, '<', None, None, None, -1, -1, 0)                        BUILD
STOP
```

The snippet reads this with its own reader, not with `pickle`:

1. **A reader of 29 opcodes**, those the pickle of a plain array is written with in protocols 3, 4 and 5 (strings,
   small integers, `None`, `True`, `False`, tuples, bytes, the memo, a global name, `REDUCE`, `BUILD`, `FRAME`,
   `STOP`). It builds ints, strings, tuples and nothing else: a global name becomes a record of two strings, a
   `REDUCE` a record of the name and its arguments, a `BUILD` the state added to that record, and a bytes object
   its offset and length in the file. Nothing is imported, called or set. Any other opcode is refused (a dict, a
   list, a class instance, an object array, a buffer kept outside the stream), and so is a stream of more than 200
   opcodes, a string longer than 64 bytes, a bytes object that reaches past the end of the file, and any byte
   after `STOP`.
2. **A comparison of the result with the layout**, part by part and type by type (`True` is not `1`):
   `numpy.core.multiarray._reconstruct` or `numpy._core.multiarray._reconstruct` (NumPy 1 and 2) called with
   `(numpy.ndarray, (0,), b'b')` and the state `(1, shape, dtype, bool, bytes)`; or, as protocol 5 writes a
   contiguous array, `numpy.core.numeric._frombuffer` / `numpy._core.numeric._frombuffer` called with
   `(bytes, dtype, shape, 'C' or 'F')`. The dtype must be `numpy.dtype(<code>, False, True)` with the state
   `(3, '<' or '>' or '|', None, None, None, -1, -1, 0)` and a code among `b1 i1 i2 i4 i8 u1 u2 u4 u8 f2 f4 f8`;
   the shape a tuple of non-negative ints; the bytes exactly `product(shape) x itemsize` long.

The values are then taken from the file at the offset the stream gave. A subclass of `ndarray`, a NumPy scalar, a
structured, string, complex or datetime dtype, an object array and a pickle of anything else (a tuple, dict or
list holding arrays, a Cellpose `.npy`-style dict) are refused, and the error says what was found: the opcode and
its byte offset, the name the stream calls, or the dtype.

## What it gives

- **URLs.** Each url is a zip member glob `<zip url>::<pattern>`, a zip member `<zip url>::<member>`, a glob over
  an HTTP directory index `<dir url>/::<pattern>` or a plain url (`fnmatch` syntax; `*` also crosses `/`). A glob
  is expanded with `io.expand` and sorted by name as strings; several urls are concatenated in binding order, and
  a file named twice raises. **A zip glob that matches nothing raises with the zip's pickle files** (members named
  `*.pkl` or `*.pickle`), by file name with the number of members of that name, e.g. for the example's zip
  `*/03_RGB_direct_max_zproj.cp_231_palmskin_CH00_M10.seg1.pkl (722),
  */03_RGB_direct_max_zproj.cp_231_palmskin_CH00_M10.seg2.pkl (722)`: the glob is chosen from that list or from
  `harness list <zip url>`.
- **Axes.** Always `zyx`, also for one file (a stack of one plane). A file's first axis is `y` and its second
  `x`. The z axis is a stack of independent images in name order, not depth.
- **dtype.** The first file's: bool, any integer or any float, in the native byte order (a big-endian file is
  byte-swapped, its values unchanged). Values are returned as stored; nothing is scaled or cast.
- **Open.** `open_array` expands the urls and reads the first file's stream, nothing else. For a deflated zip
  member that is one request for the member; for a stored member or a plain url, the file's first block and its
  last 14 or so bytes.
- **Read.** `read` reads the files of the z planes it is asked for. Each file's stream is checked as the first
  one's was, and its shape and dtype against the first: a file that differs raises at `read` of its plane, naming
  the file and what it holds (`... holds a int32 (512, 512) array (y, x), but the planes of this array are uint16
  (1024, 512) ...`). A C-ordered file gives the rows the region covers and no more; a Fortran-ordered file is read
  whole and kept while its plane is being read. The last file opened is kept.
- **Access.** `plane` when the first file had to be staged whole (a deflated member, a server without Range) or
  is Fortran-ordered. `chunk` when it is C-ordered and read by range through `io.open` (a stored member, a plain
  url). The first file decides for the array; a file stored the other way is still read correctly.
- **Voxel size.** `None`: a pickled array is its values and nothing else.

## Params

None. The files are chosen by the urls alone. Which pickle of a folder an array reads is the glob's last part
(`*.seg1.pkl` or `*.seg2.pkl` in the example), and every error of this snippet starts with the file's url, so it
says which one was read. To leave files out of a folder, bind it as several globs that skip them, with the same
globs for the array it pairs with.

What an array holds beyond its shape and dtype (how many ids a plane has, whether an id is one connected region)
is measured by `harness describe --binding <binding> --snippets <dir>`, which opens the arrays through this
snippet; it needs none of `describe`'s format parsers.

## Pairing with a raw array

Two arrays pair plane for plane when their sorted file lists run through the same folders in the same order. The
snippet cannot check that across arrays, so the binding's `reasons` must say why the names pair. With one file
per image folder on both sides (`<image>/CenterCropped/<file>.tif` and `<image>/Cellpose/<run>/<file>.seg1.pkl`),
both lists sort by the image folder, because the names first differ inside the folder's name or just after it.

## Known limits

- Only the first file is looked at when the array is opened; `smoke` reads plane 0. A later file that differs or
  is not a plain pickled array shows when its plane is read. A binding is safe once every plane has been read, or
  where the zip's directory gives every file one uncompressed size (as for the example, below).
- An array has one height, width and dtype. Files of other sizes are left out by the globs, not padded or cropped.
- Only a pickle that is one 2-D array. An array inside a dict, list or tuple, a 3-D array and an array pickled
  with protocol 0, 1 or 2 (which write the values as escaped text) are refused, not searched or converted.
- The layout is the one NumPy 1.x and 2.x write for a plain `ndarray` (state version 1, dtype state version 3). A
  future NumPy that writes another is refused with what differs, not guessed at.
- Over HTTP every deflated member is its own request, made when its plane is first read.
- The z order is the name order as strings.

## Example

`examples/s-biad1654-zebrafish-palmskin-size-classes.yaml`: 722 centre-cropped RGB max projections of zebrafish
larval skin (1024 x 512, three laser channels) in `raw_data.zip` at the BioImage Archive (28.9 GB, 59,026
entries), read by `image-tiles-glob-krokicki-9` as in the issue's draft, and the cell segmentation of each as a
label: `zyx` (722, 1024, 512) `uint16` from `*_RGB/Cellpose/*/*.seg1.pkl`.

What was looked at while the snippet was written:

- **Every file, by the zip's directory.** The zip holds 1,444 pickles: one `*.seg1.pkl` and one `*.seg2.pkl` in
  each of the 722 `<image>_RGB/Cellpose/03_RGB_direct_max_zproj.cp_231_palmskin_CH00_M10/` folders. All are
  deflated (so `access` is `plane`; a plane is one request of at most 27 kB, 13.5 MB for all of seg1) and every
  one is 1,048,739 bytes uncompressed: 163 bytes of opcodes and 1024 x 512 `uint16` values.
- **Every plane of both sets, through the snippet.** All 1,444 files pass the reader and the layout check
  and hold a `uint16` (1024, 512) array; none differs from the first. The first image's two files, looked at
  byte by byte, are protocol 4, `numpy.core.multiarray._reconstruct` (NumPy 1.x), `u2`, `<`, C order.
- **What seg1 and seg2 are**, which the record does not say. Each folder's `.ana.toml` gives `cell_count`,
  `patch_count`, `area` and `patch_sizes`; the ids of every plane were counted against it:

  | over the 722 images | `*.seg1.pkl` | `*.seg2.pkl` |
  | --- | --- | --- |
  | distinct nonzero ids = `cell_count` | 722 | 1 (an image with no merge) |
  | distinct nonzero ids = `patch_count` | 1 | 722 |
  | nonzero pixels = `area` | 722 | 722 |
  | ids are 1..max with none missing | 722 | 1 |
  | sorted id sizes = `patch_sizes` | | 722 |
  | ids per plane, min / median / max | 17 / 150 / 307 | 13 / 112 / 208 |

  So **seg1 is the Cellpose cell segmentation** (one id per cell, 0 outside the cells) and **seg2 is the same
  cells merged into patches**: the two have the same zero pixels in all 722 images, every seg1 id lies inside
  one seg2 id (in the first image 176 cells, 150 patches, 23 of them made of several cells). A seg2 patch keeps
  the id of one of its cells: all 6,192 patches of 60 planes spread through the array do. The example binds
  seg1, the cells. A binding of the patches takes `*.seg2.pkl`; nothing else changes.
- **Instance ids.** `harness describe --binding` on 8 planes of the seg1 label: 58 to 189 ids a plane, all but 1
  to 5 of them one 4-connected component, at most 3 components per id; 36% to 76% of a plane is nonzero (over
  all 722 planes: 12% to 97%, median 69%).
- **Pairing.** The sorted `*.seg1.pkl` list and the sorted raw list
  (`*_RGB/CenterCropped/03_RGB_direct_max_zproj.W512_H1024.tif`) run through the same 722 `<image>_RGB` folders
  in the same order (compared name by name), and so do `*.seg2.pkl` and `*.ana.toml`. `harness crop --n 4` drew
  its crops on planes 535 and 667; in the two `harness preview` overlays looked at (one of each plane) the label
  outlines follow the cell borders of the raw.
- **Cost.** `harness smoke` of the binding fetched 18.7 MB from an empty cache, nearly all of it the zip's
  directory (59,026 entries with long names) and the first raw file; a pickle is at most 27 kB.
- **Against a direct read.** 60 planes spread evenly through each of the two sets, read through the snippet
  (whole, and a region with steps), equal `numpy.frombuffer` of the same member at the fixed offset 149.

The snippet's reading of the format was also tested on pickles written for the purpose, through the loader and `io`
over the harness's range server: protocols 3, 4 and 5, eleven dtypes (little- and big-endian among them), C and
Fortran order, deflated and stored members, plain urls, an HTTP directory glob, a read-only and a non-contiguous
array, twelve regions (steps, negative steps, single indices, empty ranges) against NumPy's own indexing, the
dataset's 149-byte header byte for byte, and 36 refusals: a pickle whose `__reduce__` names `os.system` (never run),
dicts, lists and tuples of arrays, object, string, complex, structured and datetime arrays, an `ndarray` subclass, a
NumPy scalar, 1-D, 3-D and empty arrays, protocols 0 and 2, an `.npy` file, an empty file, trailing bytes, files cut
short at three places, changed names, a dtype that does not fit the bytes, bad byte orders, malformed streams and
out-of-band buffers. Those tests are not part of the snippet directory. The example binding's `snippets_commit` is
the commit before this snippet's own (a binding can't name the commit that adds it); a binding written by the worker
names a commit that contains the snippet.
