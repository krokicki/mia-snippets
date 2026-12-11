# png-tar-zip-glob-krokicki-170

Reads grey PNG images, one file per z plane (`zyx`), when the PNGs are members of a zip and that zip is itself a
member of a plain, uncompressed tar. Exactly one URL per array, the tar's own plain URL; the zip, the files in
it and an optional list of the images to keep are named by params. One array is the images of one zip.

Why it exists: `zenodo-15186184-poleno-pollen-holography-lif` is one tar (153.6 GB; its official subsample is
181.8 MB) whose images are 16-bit grey 200x200 PNGs in one zip per sample dataset, the zips being members of
the tar. `tiff-tar-zip-member-krokicki-34` reaches a zip inside a tar and reads TIFF only; the `png-zip-*`
snippets need the zip itself at a URL; the `image-targz-*` snippets inflate a gzip stream that is not there.

## How the file is reached

Nothing is fetched whole. All bytes come from `io.open(<tar url>)`, range reads cached in 1 MiB blocks.

1. **The tar's headers** are walked from the first with `tarfile` (512 bytes each; pax headers and GNU long
   names included). A member's data is skipped, so the walk costs the block each header lies in. It ends at
   the tar's end, or before it: once `zip` (and `keep`, when set) have been met **as full member names**, the
   headers behind them are not read. Named by the end of a name, a member is known to be the only one ending
   so only after the whole tar has been walked.
2. **The zip's directory** is read from the end of the zip's byte range inside the tar, with `zipfile` (zip64
   included).
3. **The keep list**, when `keep` names one, is read whole from its byte range (up to 64 MiB).
4. **Each PNG** is read from its own byte range inside the zip when `read` asks for its plane: the member's
   local header, then its bytes. A stored member is taken as it is, a deflated one is inflated; either way its
   length and CRC-32 are checked against the zip's directory entry before it is decoded with `imagecodecs`.

`open_array` does steps 1 to 3 and reads the first PNG's 33 header bytes. `access` is `plane`: a region of a
plane costs reading and decoding that plane's file (65 KB each in the example); the last decoded file is kept,
so the patches of one plane cost one decoding.

Measured on the example (4 arrays of the 181.8 MB tar, through `harness`): opening all four and reading one
patch fetched 5,242,880 bytes (5 blocks); `harness crop --n 4` fetched 8,388,608 bytes.

## What the array is

- `axes` `zyx`; `shape` (number of files, height, width) of the first file; `dtype` `uint8` or `uint16` as the
  first file's bit depth. z counts files in the order of their names (Python string order of the member's
  whole name). The files are independent images of one size, so z is not a depth: a consumer takes planes.
- Pixels are the PNG's stored grey values, 16-bit ones in native byte order. Nothing is scaled.
- `voxel_size_nm` is `None`: a PNG's `pHYs` chunk is a print resolution, not a pixel size, and it is not read.
- Only plain grey PNGs (colour type 0) of 8 or 16 bits are read. A palette, RGB or alpha file, a 1/2/4 bit
  file, a grey file with a `tRNS` chunk, or a file whose height, width or bit depth is not the first file's
  raises at `read` of its plane and names the file; a narrower `members` leaves such files out.
- Members under `__MACOSX/` and files named `._*` are not listed or read.

## Params

| param | how it is chosen |
|---|---|
| `zip` | Needed. The zip's name in the tar. Open the snippet without it (`harness smoke` on a binding with no `zip`): the error lists the tar's zip members by their full names. Give the full name; the end of a name after a `/` is accepted when one member ends so, and costs the walk of the whole tar. |
| `members` | Optional glob (`fnmatch`, case-sensitive; `*` also crosses `/`; `[01]` a character set) over the zip's member names, folders included. Without it every member ending in `.png` (any case). Set it when a zip holds more than one kind of PNG. A glob that matches nothing fails at open and says how many files of each extension the zip holds and names its first PNG files; a glob that matches a file not ending in `.png` fails at open and names those files. |
| `keep` | Optional. A text member of the tar (full name, or the end of one) that lists the identifiers of the images to keep. Use it when the deposit says its zips hold everything that was recorded and a list beside them says what to keep; the reason goes in the binding. A wrong name fails at open and lists the tar's text members (`.txt .csv .tsv .lst .list`). |

How `keep` is read: one identifier per line, the line's first field: all between the first pair of quotes when
the line starts with `"` or `'`, else up to the first blank, tab, comma or semicolon (CRLF and a UTF-8 byte
order mark are passed over). Of the files `members` chooses, a file is a plane when its file name (folders
aside) begins with a listed identifier and the character after the identifier is not a letter or digit, so
`ev_1` keeps `ev_1_a.png` and `ev_1.png` and not `ev_10.png`. A header line is an identifier that begins no file
name and keeps nothing. An identifier without a file in the zip is passed over without an error (events that
have no image). A list that keeps no file at all fails at open, quoting its first identifiers and the first
file names, which is what a list of another zip does.

No param needs `harness describe`: every choice is listed by the snippet's own errors.

## The example

`examples/zenodo-15186184-poleno-pollen-holography-lif.yaml` binds the four sample datasets of the subsample
tar, one raw array per zip, with the dataset's own `data_clean_ids_sub/<dataset>_sub.txt` as `keep` (the
deposit's README: "TXT lists of IDs to keep for a clean dataset"). The list's first column is the event base
name, which begins the names of an event's files (`<event>_ev.computed_data.holography.image_pairs.0.0.rec_mag.png`).

| zip | PNG files | events with images | listed | planes |
|---|---|---|---|---|
| `CH_avenches_ers_2023_04_27_1_sub.zip` | 190 | 95 | 73 | 146 |
| `CH_boveresse_ers_2023_05_13_1_sub.zip` | 152 | 76 | 68 | 136 |
| `CH_payerne_ers_2023_05_04_2_sub.zip` | 152 | 76 | 54 | 108 |
| `CH_payerne_ers_2023_05_16_2_sub.zip` | 152 | 76 | 8 | 16 |

All 646 PNGs are stored (not deflated) members, 16-bit grey, 200x200. Tested against a copy of the tar read
with `tarfile` and `zipfile` alone: the file sets are the same with and without `keep`, and the planes equal
those of a PNG decoder written for the test (zlib and the five row filters), on every kept plane and every
seventh of the others, 500 in all. The values span 0..65534.

## Known limits

- **Plain tar only.** A tar.gz, tar.bz2 or a zip at the URL fails at open ("is not read as a plain tar").
- **A name written twice in the tar.** With a full name the walk stops at the first entry of that name; `tar`
  itself would extract the later one. Named by its end, the later entry is read.
- **Walking a large tar by name ends** costs one 1 MiB block per header behind the zip, 38 blocks instead of 5
  for the example's four arrays. In the example's tar the lists and zips come before the pictures; a tar that
  puts its zips last is walked whole either way.
- **A server without Range** (`NeedsFetch`): the tar is staged whole with `io.fetch`, which the job's byte cap
  allows only for a small tar.
- **One zip per array**, and one tar url. The images of several zips are several arrays.
- **Encrypted members, and methods other than stored and deflate,** fail at open, naming the member.
- **The keep list is matched on the start of the file name.** A list whose identifiers stand elsewhere in the
  name, or in a column other than the first, keeps nothing and fails at open.
- **No labels.** The snippet reads images; the example's annotation is one species per zip, in a spreadsheet.
