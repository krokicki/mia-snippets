# nifti-targz-time-series-i1497

A time series kept as **one NIfTI-1 volume per time point, the members of one tar.gz**, read as one array with a
`t` axis: `tzyx` (`tyx` where the files are two-dimensional), in the files' own voxel order, with the dtype of the
files. Written for the ASTEC ascidian embryo archives on Figshare (`Phmamm-5-v2_intrareg_fuse.tar.gz`: 90 fused
light-sheet volumes of 94 to 114 MB as `.nii.gz`, gzip inside tar inside gzip, 9.08 GB; `..._post.tar.gz`: their
whole-cell segmentations).

It is `nifti-targz-time-series-i1455` changed in four ways, and supersedes it (same params, same arrays for a
binding that sets `pixdim_unit`):

| | i1455 | this snippet |
|---|---|---|
| voxel size | the header's `pixdim` in the header's unit, unless `pixdim_unit: unknown` | none, unless `pixdim_unit` names the unit (as `nifti-targz-member-i641`) |
| frames whose header differs from the first | fails at the first, naming it | fails once, naming every one and what it says |
| index of the archive | walked at every `open_array` | one walk per archive in a job, shared by every array opened on it, with the inflater states and the frames' streams |
| `access` | `frame` always | `frame` behind a gzip stream; `chunk` for plain `.nii` members of a plain tar |

`nifti-targz-member-i641`, `-i643` and `-i650` read one such member as a single `zyx` volume. A record with time is
bound whole (SPEC §2), so they are not how these archives are bound; they are not superseded here because they
also read a member that is no time point, which this snippet does not.

## What it reads

- **The url** is the archive's own: one url per array, a `.tar.gz` (or a plain `.tar`). A Figshare file is named on
  the record's host, `https://figshare.com/ndownloader/files/<id>`, `<id>` being the file's number in the article's
  listing. The url is opened as given; figshare.com answers a client that is no browser with an empty challenge
  (0 bytes), and the file is then read from `https://ndownloader.figshare.com/files/<id>`, which redirects to
  Figshare's storage. The job needs all three hosts.
- **The frames** are the regular members whose names end in `t<number>.nii.gz` or `t<number>.nii`, the `t` at the
  start of the name or behind `_`, `.` or `-`, and that differ in that number alone
  (`Phmamm-5-v2_intrareg_fuse/Phmamm-5-v2_intrareg_fuse_t072.nii.gz`). Every other member is passed over,
  among them the AppleDouble `._<name>` record that macOS tar writes beside each file.
- **The order** is the number in the name, the time point, never the member's place in the archive: frame 0 is
  `first` (default: the lowest number), frame i is time point `first + i`, and every time point up to `last`
  must have exactly one member. So frame i of a label archive is frame i of its raw archive when both are opened
  with the same `first` and `last`, whatever order the two archives are in (here: raw `72, 13, 64, 1, ...`, labels
  `88, 43, 22, 51, ...`).
- **The headers** are parsed here (no nibabel): single-file NIfTI-1 (`n+1`), either byte order, datatypes 2, 4, 8,
  16, 64, 256, 512, 768, 1024, 1280, three dimensions (or two), `scl_slope`/`scl_inter` applied where they are set
  (the array is then float; `stored_values` turns that off). Every frame's dim and data type must be the first time
  point's: an archive where some are not fails at open with the names of all of them and what each says.

## How it reads

A tar.gz has no index. The archive is walked once, at the first open in a job: each member's tar header and each
frame's NIfTI header. Behind the header of a member of 32 MiB or more the walk does not inflate the member: it
enters the archive's gzip stream at stored deflate blocks (how gzip writes a member that is compressed itself)
short of where the next tar header must lie, and reads on from there. The offsets this gives are checked against
the inflated length in the stream's trailer; where they do not agree, or there are no stored blocks, the archive
is walked from its first byte to its last. Here: 731 MB of the 9.08 GB raw archive (90 hops), and all 225 MB of the
label archive, whose members (2.7 to 3.6 MB) are too small to hop.

The walk keeps an inflater state (zlib's `copy()`) where each hop entered and every 8 MiB of what it inflated, so a
read of a frame starts at its member, not at the archive's first byte. The member's own gzip stream is inflated
from its first byte to the rows asked for, and keeps states every 8 MiB as it goes: a later read of the frame
starts from the state before its rows. Compressed bytes come from `io.open` (range requests, counted against the
job's cap, cached by `io`); neither the archive nor a member is fetched whole or held in memory.

The walk, its states and the frames' streams belong to the archive: they are kept per job (`io`) and url, so a
second array on the archive, or a second open of the same array, costs no walk and no bytes.

**`access` is `frame`**: the first read of a box inflates its frame's stream from the member's start to the box's
last row, so a box costs up to its whole frame (a 256 × 256 box at the middle plane of a raw frame here: 51 to
58 MB of a member of 94 to 114 MB) and never more than its frame. Plain `.nii` members of a plain tar are read by
rows (`chunk`).

## Params, and how each is chosen

None needs `harness describe`: an open that does not fit says what the archive holds.

- `first`, `last`: time points as the member names give them. Leave both out to take every time point. Set both,
  to the same values, on a raw and its label, so that an archive that holds other time points fails at open
  instead of pairing other frames. A number the archive lacks fails with its time points as runs (`0-89 (90)`);
  a hole between `first` and `last` fails with the missing numbers.
- `members`: an fnmatch pattern for the frames' full names, only where an archive holds more than one series. Such
  an archive fails without it and lists each series (`dir/name_t<N>.nii.gz`) with its time points.
- `pixdim_unit`: `m`, `mm` or `um`, the unit the header's `pixdim` is in. Left out (or `unknown`), no voxel size
  is reported, whatever the header states: these files state mm for a pixdim of 0.3, and an embryo is not 20 cm
  across. Set it on evidence of the true voxel size (the record's `imaging.voxel_size_nm`, a publication). Any
  other value fails with the header's pixdim, the unit it states and the volume's size in voxels.
- `background`: the id a label stores where there is no object, returned as 0 (ASTEC: 1 outside the embryo, cells
  from 2, no 0). Chosen from the values: read the label without it, and a first and last plane that hold one id
  and no 0 name it. Integer arrays only.
- `stored_values`: `true` returns the stored numbers without `scl_slope` and `scl_inter`.

## Limits

- The walk of an archive of small members, or of one whose gzip stream has no stored blocks, costs every
  compressed byte of the archive, once per job.
- A frame is read through its own gzip stream from the member's start: planes read in falling order, or frames
  visited once each for one deep plane, cost most of each frame. Crops gathered by frame (`gather_frames`) cost
  least.
- NIfTI-2, `.hdr`/`.img` pairs, RGB and complex datatypes, and members with a time or vector dimension of their
  own are refused, each with what the header says.
- The frames' voxel size is compared between frames only where `pixdim_unit` makes the array report one.
- The states of the frames' own streams are limited to 1024 over an archive (about 60 kB each); the streams read
  longest ago are let go and inflated again, from bytes `io` holds, when they are read again.

## Tested on

`examples/figshare-8235458-phmamm-5-ascidian-embryo-spim.yaml`, with the job's hosts figshare.com,
ndownloader.figshare.com and 44c1cec316ec56bca76dfd65d2882b20.r2.cloudflarestorage.com and a cap of 5 GB:

```
harness smoke: {"ok": true, "shapes": {"raw": [[90, 661, 618, 595]], "labels": [[90, 661, 618, 595]]},
                "warnings": [], "errors": [], "bytes_fetched": 956947052}        130 s, 118 MB of memory
```

Frames read through the snippet in one job, a 256 × 256 box at z 330 of each, raw then label:

| frame | raw member, of 90 in its archive | label member | raw box cost | label as stored | with `background: 1` |
|---|---|---|---|---|---|
| t072 | first | 86th | 51,380,224 B | no 0, id 1 on 23.9% | 20 ids from 46, 76.1% labelled |
| t000 | last (deep: behind 9 GB) | last | 57,671,680 B | ids from 16, no 1 (box inside the embryo) | 19 ids |
| t088 | 79th | first | 52,428,800 B | no 0, id 1 on 27.3% | 24 ids from 58, 72.7% labelled |

The raw open cost 731,305,301 B (90 hops, 87 s), the label open 224,593,175 B, opening both again 0 B, and the next
plane of t072 0 B. That frame i of the label is frame i of the raw was measured on these boxes: the raw (a membrane
stain) on the cell outlines of a label frame, over the raw inside its cells, is 1.13, 1.36 and 1.13 for the label
of the same time point and 1.00 to 1.05 for the labels of the other two.

Off line, on archives built for the test: order by number against archive order, AppleDouble records passed over,
`background`, `pixdim_unit` (absent, `um`, a bad value), a second array on one archive (one walk, no bytes), three
of six frames with another dim or type (all three named), plain members in a plain tar (`chunk`) and in a tar.gz,
two series in one archive, and four members of 39 MB (the walk hops, and frames behind the hops read right).
