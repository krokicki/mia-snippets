# npy-channel-planes-zip-glob-i705

Reads **one channel of a set of 3-D NumPy `.npy` files `(channel, y, x)`**, members of a zip, as one `zyx` array
of whole numbers: one file per z plane, in sorted name order. It is for masks saved one file per image with one
channel per class, each channel holding the ids of that class's objects. One array is one class; a binding has
one label per channel it wants.

Why it exists: `npy-planes-zip-glob-krokicki-179` stacks 2-D files and refuses a 3-D one, and `npy-volume-i633`
reads one file and has neither a channel param nor stacking. Both also present the file's dtype as it is, and the
files of such a set need not agree: here the masks that came from one source are int32 and those from the other
float64, in one folder.

A file is what `np.save` writes: a text header (shape, dtype, C or Fortran order) followed by the values. The
header is parsed with `numpy.lib.format` and the values are taken from the member's bytes. Nothing is unpickled.

- **URLs.** Each url is a zip: `urls: [<zip url>]`. The files inside it are chosen by `params.glob`, not by a
  `::<glob>` part of the url, which raises with the url and glob to write instead. The reason is cost: the
  harness's `fetch` and `stage` fetch every binding url, so the zip is one download, where a member glob is one
  download per file, each inflated into the cache (here 10,724 files and 24.9 GB for a 48 MB zip). Several urls
  are concatenated in binding order; a zip named twice raises.
- **Axes.** Always `zyx`, also for one file. A file's first axis is the channel, its second `y`, its third `x`.
  The z axis is a stack of independent images in name order, not depth. Names sort as strings
  (`0_mk_f1.npy, 0_pk_f1.npy, 1000_pk_f1.npy, ...`), which is the order `jpeg-png-zip-rgb-glob` and the other
  zip glob snippets give the images, so a label pairs plane for plane with a raw whose files have the same
  stems.
- **dtype.** One integer dtype for the array: `params.dtype`, or without it the first file's when that is an
  integer or bool type, `int32` when the first file is float. Every plane is brought to it **without changing a
  value**. A float plane must hold finite whole numbers, and every value must fit the dtype; otherwise `read`
  of that plane raises, naming the file, the channel, the offending value or range, and `params.dtype` where
  that is the remedy. Nothing is rounded, clipped or wrapped. A big-endian file is byte-swapped.
- **Open.** `open_array` reads the zip's directory and the first file's header: for a deflated member that
  inflates its first few kilobytes. No other file is looked at.
- **Read.** `read` reads the file of each z plane it is asked for. Its header is checked against the first
  file's: the shape must be the same, the dtype may differ. A deflated member is inflated to its end, where
  `zipfile` checks its CRC, and the channel is taken from it; of a stored member in C order only the channel's
  bytes are read. A Fortran-ordered file is read whole. The last plane read is kept, so the patches of one plane
  read its file once.
- **Access.** `plane`: one file is one z plane, a deflated member cannot be read in part, and a plane is
  checked whole, so whether it reads does not depend on the box asked for.
- **Transport.** The zip is read by range through `io.open` (1 MiB blocks, cached), so a plane costs the block
  or two its member lies in and never more than the zip in total. A server without Range raises `NeedsFetch`
  and the zip is staged whole with `io.fetch`.
- **Voxel size.** `None`: an `.npy` file is its values and nothing else.

## Params and how they are chosen

No param needs `harness describe`: each error lists what to choose from.

- **`glob`** (always needed): `fnmatch` pattern over the zip's member names (`*` also crosses `/`), e.g.
  `masks/*.npy`. A pattern without wildcards names one file (`masks/0_mk_f1.npy`). Without it, or when it
  matches nothing, open raises with what the zip holds as `<folder>/*.<extension>` patterns and counts, e.g.
  `masks/*.npy (10724)`; `harness list <zip url>` gives the names themselves. Anchor it at the folder.
- **`channel`** (always needed): the index along each file's first axis, from 0. Without it, or with a value
  that is not one of the file's indices, open raises with the choices and the first file's shape, e.g. `must be
  one of 0, 1, 2, 3, 4, 5, 6: the first file ...::masks/0_mk_f1.npy holds float64 (7, 256, 256), 7 channels
  along its first axis, each a 256x256 (y, x) plane`. **Which channel is which class is not in the file.** It
  comes from the dataset's documentation, and where that is unclear from counting: the example's reasons show
  how the order was confirmed against the per-class cell counts its README states.
- **`dtype`** (optional): one of `int8, int16, int32, int64, uint8, uint16, uint32, uint64`. Leave it out
  first. It answers one error of `read`: a later file holds a value the default dtype cannot hold (ids above
  255 after a `uint8` first file, or above 2^31 - 1 after a float one). The error states the file, its range
  and the dtypes to choose from.

`glob` and `channel` are declared `required: false` in `snippet.yaml` so that the snippet, not the loader,
answers a binding without them, with the list to choose from.

`smoke` reads plane 0 only. A later file that differs in shape, is not an `.npy` file, or holds a float that is
not a whole number shows when its plane is read: in a crop round, or with `harness describe --binding ...
--planes N`. A zip's listing helps before that: an `.npy` file's size is its header plus the product of its
shape times the item size, so files of one shape have one size per dtype (here 1,835,136 bytes for int32 and
3,670,144 for float64, and no other size).

## What is refused, with the reason in the message

- a url with a `::` part (the url is the zip; the message gives the url and `glob` to write);
- a url that is not a zip;
- a member that does not start with the `.npy` magic bytes (an `.npz` is named as such);
- an object array (its values are pickled), a structured, complex, string or other dtype that is not bool,
  integer or float;
- a shape that is not 3-D and non-empty (for a 2-D file the message names `npy-planes-zip-glob-krokicki-179`);
- a format version other than 1.0, 2.0 or 3.0, a header that does not parse or claims more than 10,000 bytes;
- a file shorter than its header's shape needs;
- a float plane with a NaN, an infinity or a value that is not a whole number; a value outside the array's
  dtype;
- a later file whose shape is not the first file's.

At open these concern the first file; for a later file they are raised at `read` of its plane.

## Known limits

- The channel axis is the file's first. A `(y, x, channel)` file is not read here.
- Only the first file is looked at when the array is opened, and the default dtype follows from it. A binding
  is safe once every plane has been read, as was done for the example.
- An array has one height and width. Files of another shape cannot be left out one by one; a narrower `glob`
  chooses the files of one shape.
- There is no check that a label's files and its raw's have the same stems: both are sorted by name, and the
  harness compares the two shapes. Two sets with equal counts and different stems would pair wrongly, so the
  listings are compared when the binding is written (below).
- A plane is checked when it is read. A value that does not fit stops the read of its plane, not of the array.
- An id is a number within its channel and file. Whether ids repeat between channels or files is the
  dataset's affair; nothing is renumbered.

## Example

`examples/dataverseno-pujou2-refined-pannuke-monusac-cells.yaml`: 10,724 H&E patches of 256x256 from PanNuke
(`_pk_`, 7,901) and MoNuSAC (`_mk_`, 2,823) at DataverseNO, `images.zip` (1.32 GB) read by
`jpeg-png-zip-rgb-glob` as in the issue's draft, and `masks.zip` (48 MB, 24.9 GB inflated) read by this snippet:
seven labels, one per channel, each `zyx` 10724 x 256 x 256 int32.

What was looked at while the snippet was written is in the binding's `reasons`; in short:

- **Every file, independently.** `masks.zip` was staged whole (one 48 MB download) and each of its 10,724
  members read with `np.load(allow_pickle=False)`: all `(7, 256, 256)`, `.npy` 1.0, C order, little-endian; the
  7,901 PanNuke files int32 and the 2,823 MoNuSAC files float64. Every float value is a finite whole number.
- **Every plane through the snippet.** All 75,068 planes (7 channels x 10,724 files) were read through
  `open_array` and `read` from the staged zip and compared with the `np.load` values, plane by plane.
- **Channel order: not the README's numbering.** The dataset's README numbers the classes 1 to 7 after a
  background 0 (neoplastic, epithelial, lymphocyte, neutrophil, macrophage, dead, connective), does not say
  which channel holds which, and states each class's cell count. The record presumed channel c to be class
  c + 1. Counting the distinct ids of each channel over all files gives each class's count exactly, in another
  order:

  | channel | ids counted | README class with that count |
  | --- | --- | --- |
  | 0 | 105,451 | neoplastic |
  | 1 | 65,275 | lymphocyte |
  | 2 | 50,585 | connective |
  | 3 | 2,908 | dead |
  | 4 | 29,926 | epithelial |
  | 5 | 3,410 | macrophage |
  | 6 | 3,833 | neutrophil |

  This is PanNuke's own channel order (neoplastic, inflammatory, connective, dead, epithelial) with macrophage
  and neutrophil appended, and the MoNuSAC files have nothing in channels 2 and 3, classes MoNuSAC does not
  annotate. The binding names its seven labels by this table.
- **Ids, not 0/1.** The README calls the values binary; the files hold ids, up to 3,517, and up to 218 in one
  plane. On every 10th plane of each channel, 25,983 of 26,084 ids are one 4-connected component. Ids repeat
  between the channels of a file, so a label is one channel and channels are not merged.
- **Pairing.** The two zips hold the same 10,724 stems, so the sorted masks and the sorted images agree plane
  for plane.
- **Over the network.** Through the harness's `io`, by range: the int32 plane of `masks/2582_pk_f1.npy`, then
  the float64 ones of `masks/0_mk_f1.npy` and `masks/514_mk_f3.npy`, each channel, whole and as a 128x128 box,
  equal to the `np.load` values.
- **Cost.** `harness smoke` of the binding (one raw, seven labels) fetched 5.3 MB from an empty cache, of which
  2.4 MB for the masks: the zip's directory and the block of the first file. The three planes above cost
  another 3.4 MB, a 1 MiB block of the zip each, shared by the seven labels.
- **The host.** dataverse.no answered some requests with 403 and the same request passed a minute or two
  later (the issue reports the same). That is the host's, and nothing here works around it; reading the zip
  by range keeps the requests few (`smoke` of the binding makes a handful for the masks).

The snippet's reading of the format was also tested on `.npy` files written for the purpose, through the loader
and `io` over the harness's range server: deflated and stored members, a server without Range, several zips,
C and Fortran order, both byte orders, bool, integer and float dtypes, format versions 1.0 to 3.0, mixed dtypes
in one set with a float file first and after an integer one, regions with steps, negative steps and single
indices against numpy's own indexing, the value checks, `dtype`, a member with a damaged deflate stream, and
each refusal above. Those tests are not part of the snippet directory. The example binding's `snippets_commit`
is the commit before this snippet's own (a binding can't name the commit that adds it); a binding written by
the worker names a commit that contains the snippet.
