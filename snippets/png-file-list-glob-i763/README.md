# png-file-list-glob-i763

Grey PNG files that a text file list names, chosen by a glob over the list's paths, one file per z plane (`zyx`),
values unchanged. It is for a set of thousands of files in hundreds of folders on a host whose directory indexes
cannot be relied on: the list is fetched once, and no index is asked for.

Written for `s-biad840-zebrafish-embryo-staging-brightfield` (issue #763):
`Files/Princeton_Data/Dataset_{C,D}/<HPF>/<movie>.nd2-<embryo>-<frame>.png` on the BioImage Archive, 33,408 grey
8-bit PNGs of 966 x 1155 in 348 folders of 96 files each, beside the deposit's file list
`Files/Princeton_Data/file_list.tsv`. No snippet before it could name that set:

- a glob url reaches one folder, so the set is 348 urls and 348 directory indexes, and `ftp.ebi.ac.uk` answers
  about one index in 4 to 8 with a page without entries or a 502 (smoke ended twice with `no member of
  .../Dataset_C/3.75/ matches '*.png'`);
- `tiff-http-tree-glob-i514` takes a file list, but resolves its paths against the folder the list lies in, which
  here gives `.../Files/Princeton_Data/Princeton_Data/Dataset_C/...` (404), orders folders as text (`10` before
  `3.5`), and decodes TIFF only.

## What it reads

- **url**: exactly one, the file list. A text file (UTF-8) with one file per line, named by its path in the first
  tab-separated cell; the other cells are not read. A first line whose first cell is `Files` is taken as the
  header of a BioStudies file list (`Files<TAB>HPF<TAB>Incubation Temperature`). Empty lines are skipped, a path
  named on two lines is one file, and a line that is no relative path (`..`, an empty segment, a scheme) raises.
  A JSON or XML list (`file_list.json`, `file_list.xml`), a folder url and a glob url raise and say what is taken.
- **where the paths start**: at `params.base`, or without it at the deposit's `Files/` folder, which is the url up
  to its last `/Files/`. A BioStudies list writes its paths from there wherever the list itself lies: the list at
  `.../S-BIAD840/Files/Princeton_Data/file_list.tsv` names `Princeton_Data/Dataset_C/10/...png`, which is
  `.../S-BIAD840/Files/Princeton_Data/Dataset_C/10/...png`. In the url every byte of a path outside
  `A-Z a-z 0-9 - . _ ~ /` is percent-encoded (a space is `%20`).
- **the files**: PNGs of colour type 0 (grey) and bit depth 8 or 16, all of the first file's height, width and bit
  depth. Interlaced files are decoded like the others.
- **the array**: `zyx`, `(files, height, width)`, `uint8` or `uint16`, the stored values. `access` is `plane` (a
  PNG is one deflate stream, so any region of a plane costs its file); `voxel_size_nm` is None.

**Plane order.** The chosen paths are ordered by their folders, name by name from the top folder down. A folder
name that reads as a decimal number (digits, or digits `.` digits: `3.5`, `10`, `46.25`) is ordered by its value,
and such names come before all others, which are ordered as text. The files of one folder keep the list's own
order. For the example that is HPF folder `3.5`, `3.75`, `4`, ... `46.25` (the list is sorted as text, `10`
first), and inside each folder the list's embryo order `0, 1, 10, 11, ... 19, 2, 20, ... 95`.

`open_array` fetches the list and reads the first file's header. `read` fetches the file of each plane it is asked
for, whole (`io.fetch`, so the file is then in the dataset cache), walks its chunks and decodes it. At open, a
first file of up to 8 MiB is staged whole in the same way; of a longer one only the first 33 bytes are read, by
range, so a glob that chooses something that is no PNG (the two movies of 44 and 52 GB that the example's list
names beside the PNGs) is refused before anything is staged.

## Params, and how each is chosen

None needs `harness describe` or a directory listing: bind the list's url without a param and the error says what
the list offers.

- `glob` (needed): fnmatch pattern over the paths as the list writes them (a space is a space, not `%20`), one
  segment per folder level. `*`, `?` and `[...]` stay inside one name and do not cross `/`; there is no `**`.
  Bound without it, or with one that matches nothing, open fails and gives the globs that choose the list's
  files, grouped by the folder above their own and the ending of their name, each with the count it gives, its
  first and last folder in plane order and its first file:

  ```
  ValueError: params.glob is needed: an fnmatch pattern over the paths as the list writes them, one segment per
  folder level (`*` stays inside a name). https://…/Files/Princeton_Data/file_list.tsv: the list names 33410
  files. By the folder above their own and the ending of their name, as the glob that chooses each group and the
  count it gives: 'Princeton_Data/Dataset_C/*/*.png': 16512 files in 172 folders (3.5/ ... 46.25/), the first
  'Princeton_Data/Dataset_C/3.5/20232103 ZF 15 mins 28.5 C.nd2-0-0.png'; 'Princeton_Data/Dataset_D/*/*.png':
  16896 files in 176 folders (2.5/ ... 46.25/), the first 'Princeton_Data/Dataset_D/2.5/20232803 ZF 15 mins
  25.nd2-0-0.png'; 'Princeton_Data/*/*.nd2': 2 files in 1 folder (Raw/), the first 'Princeton_Data/Raw/20232103
  ZF 15 mins 28.5 C.nd2'
  ```

  The first 8 groups are given. Take a group's glob as it stands, or narrow it (`Princeton_Data/Dataset_C/10/*.png`
  for one folder).
- `count` (optional): the number of planes the array must have. The error above gives it for each group, smoke's
  `shapes` gives it, and so does the error of a wrong count, with the first and the last file. Set it so that a
  list that changes fails at open instead of shifting z.
- `base` (optional): the url of the folder the list's paths are below, http(s) and ending in `/`. Not needed for a
  BioStudies list, which lies below its deposit's `Files/` folder. A list whose url has no `/Files/` raises
  `params.base is needed` and names the list's own folder as the value to give when the paths start there. A
  wrong base shows as the 404 of the first file, which names the url asked for and the folder the paths were
  resolved against.

## Requests that fail

The harness's client waits 60 s for an answer, and `io` asks each request up to 4 times. On top of that, each
step of this snippet that makes requests (the list; one file) is tried again after 2, 4, 8, 16, 32, 64 and 64 s,
8 tries in all, when it fails with one of the client's transport errors (a timeout, a connection dropped or cut
inside a body, a server that disconnects without an answer, the `ProxyError` of a proxy that answers `502 Bad
Gateway` for the host), an HTTP 5xx, 429 or 408, or the plain `OSError` that `io` raises for a body of another
length than the file's size. The errors are told by class name, as a snippet may not import the client. A step
that fails on its 8th try raises `TransitFailure` with the url, the last error and the time spent.
`BudgetExceeded`, `HostNotAllowed`, `MemoryError` and every error about a file's content are raised at once. A
404 is raised at once as a `FileNotFoundError` that names the url and the folder the paths were resolved against.

Every file is walked from its signature to its `IEND` chunk before the decoder sees it: each chunk must lie inside
the bytes that came and carry the CRC it states. Bytes that end before a chunk the file itself announces raise
`ShortFile` with the url, the size that came and the chunk wanted (`.url`, `.size`, `.what`, `.offset`, `.end`);
bytes that are whole and are not the file raise a `ValueError` that names the url: no PNG signature (an error
page served as the file), a chunk whose CRC is wrong, no `IDAT`, a pixel stream the decoder refuses. A file of
another height, width or bit depth than the first, a colour or palette PNG, a grey PNG of bit depth 1, 2 or 4
and a grey PNG with a `tRNS` chunk raise the same way: at open for the first file, at `read` for a later one.

## Known limits

- **The list is trusted.** The snippet does not ask the host whether each file the list names exists; `count`
  pins what the list says, not what the folders hold. A file the list names and the host lacks fails when its
  plane is read (404). For the example ten files in eight folders of the two plates were read while this
  was written, the first and the last folder of each plate among them, and each was the file a plain download of
  its url gave; the 348 folders were not listed.
- **Order rests on the list inside a folder.** A list whose rows of one folder are reordered gives the same
  count and other planes at those z. The harness records the list's validators (ETag, Last-Modified, size), which
  change with it.
- **Provenance.** The harness records the validators of the bound url, the file list, not those of the PNGs read
  through it. `harness fetch` caches the bound url alone, so a job without the host finds only the files that an
  earlier job read (each plane read is staged whole in the dataset cache).
- **Grey only, one file per plane.** No `c` axis, no colour PNG, no TIFF or JPEG, no zip members. A single match
  is still `zyx` with one plane.
- **Whole files.** A plane read fetches and decodes its whole file, whatever region is asked for.
- **A short file stays short within a job.** `io` keeps the size a host first states for a file and the file it
  staged, so a `ShortFile` is not read again by the snippet; the error names the file, and a new job asks anew.
- **One list, one glob.** Several urls raise; an array is the files one glob chooses from one list. Two sets of one
  list are two arrays (the example), in binding order.

## Example

`examples/s-biad840-zebrafish-embryo-staging-brightfield.yaml`: two raw arrays from the one list, plate C
(`Princeton_Data/Dataset_C/*/*.png`, 16512 planes) and plate D (`Princeton_Data/Dataset_D/*/*.png`, 16896
planes), no labels (the annotation is the HPF value of each image, in the list's second column and the folder
name). With 96 files in every folder, plane `z` of plate C is row `z % 96` of HPF folder `3.5 + 0.25 * (z // 96)`
and of plate D of `2.5 + 0.25 * (z // 96)`. The example binding's `snippets_commit` is the commit before this
snippet's own (a binding can't name the commit that adds it); a binding written by the worker names a commit that
contains the snippet.
