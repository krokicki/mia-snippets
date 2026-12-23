# hdf5-key-or-group-planes-throttle-404-i1701

One HDF5 dataset chosen by key, or the 2-D datasets of one group as the planes of a stack, from a plain URL
whose host throttles by refusing requests. Written for issue 1701, `kaggle-niddl-celegans-confocal-denoising`.

## What it reads

A single HDF5 file at a plain URL, with h5py through `io.open`, by range. `params.key` says what:

| key | array |
|---|---|
| `noisy/img_3` (a dataset) | that dataset, axes by its rank in the order it is stored: 2-D `yx`, 3-D `zyx`, 4-D `czyx` |
| `clean/*` (a pattern in the last part) | the members of group `clean` whose names match (fnmatch), sorted by name as text, each a 2-D dataset and one z plane: `zyx`, or `yx` when one name matches |

Values and dtype are as stored (big-endian values come out native). `voxel_size_nm` is None. `access` is
`chunk` for a chunked dataset, `plane` for one stored in one piece, `file` where the host serves no ranges
and the file was staged whole with `io.fetch`.

**Opening reads little.** For a dataset: the links on the way to the key and its header. For a pattern: the
names of the group and the header of the first match; the dataset of any other plane is opened when a read
asks for that plane, and is then checked against the first (a dataset, 2-D, same shape and dtype), with an
error that names it when it differs. A read asks h5py for the region it was given, which decodes the chunks
under it and no others.

This is where it differs from `hdf5-image-points-krokicki-72`, which stages the whole file for a pattern to
read every header at open. The files this was written for keep each header beside its data, all through the
file, so reading every header by range is reading nearly the whole file. A group whose datasets are of
several shapes or dtypes is therefore not sorted into kinds here: bind it with that snippet, or narrow the
pattern to datasets that are alike.

**Plane order of a pattern is text order**, as `hdf5-image-points-krokicki-72` has it: `img_1, img_10,
img_100, img_101, ..., img_11, ..., img_2, img_20, ...`. Plane k is the k-th name in that order, so two
groups that hold the same names (`noisy_1/*`, `noisy_2/*`, `clean/*`) stack them alike, and plane k of one is
the pair of plane k of the other. The planes of such a group are separate images, not sections of a volume:
their z order carries no meaning.

## The throttled host

`www.kaggle.com`'s download API answers every request with a redirect to storage. After about a hundred
range requests within half a minute it answers **404, with no Retry-After**, for a short while, and then
serves again. It answers a HEAD with 404 always, which `io` handles (it asks for the first byte instead).
`io` takes a 404 as final at once, as it must for hosts where 404 means "not there", so a reader without
patience ends the job at the first refusal.

This snippet makes every request with patience: the first open of the URL (`io.open`, which asks for the
size) and each read h5py makes of the file. A request that fails with **404, 408, 429 or 5xx, or in transit**
(a timeout, a dropped connection, a body of the wrong length) is asked again after 2, 4, 8, 16, 32, 64 and
64 s, 190 s in all. The blocks a read already has are kept by `io`'s block cache and cost nothing in the next
try. What still fails on the eighth try is raised as `StillFailing`, whose message names the URL, the last
answer, the try and the time since the first failure. `io` itself waits on a 5xx and a 429, for minutes a
try; so that such tries do not add up to hours, no further try is made once 10 minutes have passed since the
request's first failure.

The waits are inside the read h5py asked for, so h5py never sees a refusal that passed: nothing has to be
reopened. An error that ends a read (the request that still failed, the byte cap, a host that is not
allowed) is raised as itself, not as the HDF5 error h5py makes of it.

A 404 cannot say whether a file is throttled or missing, so a URL that really is not there costs the 190 s
before it is reported. **A key that the file does not hold is not waited for**: the bytes came, and the
error is raised at once.

## How `key` is chosen

From the snippet's own errors; nothing else has to read the file.

- Leave `key` out (or name what is not there): the error lists the members of the last group reached. For a
  group of up to 8 members each is described, a dataset by dtype and shape, a group by its size and first
  names; for a larger group the names (the first 12 and the last) and the first member's dtype and shape.

  ```
  params.key is required, got None: ...; the file's root holds: clean (a group of 72: img_1, img_10, ...);
  noisy_1 (a group of 72: ...); noisy_2 (a group of 72: ...)
  ```

- Name a group (`clean`): the error says to name one dataset (`clean/<name>`) or all of them (`clean/*`), and
  lists the group as above, with the first member's dtype and shape.
- 2-D datasets that are one image each (the record's 2D arrays): bind the group with `<group>/*`.
- 3-D datasets that are one stack each: one array per dataset, `key` its full path. A pattern over 3-D
  datasets is refused; they are not planes of one volume.

## Limits

- One file per array; no zip members (untested, not declared), no glob over files.
- A pattern stands for 2-D datasets only, of one shape and dtype, and a member that differs from the first is
  found when its plane is read, not at open.
- No `axes` override: a dataset is taken in the order zyx (czyx) as stored. A MATLAB variable (v7.3), whose
  dimensions are stored in reverse, is refused; `hdf5-zip-member-signed-as-unsigned-i910` reads those.
- No attribute is read as a voxel size. The files it was written for have no attributes.
- Ranks other than 2, 3 and 4, text, references and compound datasets, and empty datasets are refused.

## Tested on

`kaggle-niddl-celegans-confocal-denoising` (`examples/`), 79 raw arrays from six files of
`www.kaggle.com/api/v1/datasets/download/shiveshcgatech/fluorescence-microscopy-image-denoising-dataset`:

- raw 0-14: groups `noisy_1`, `noisy_2`, `clean` of `dataset_20210626_denoising_OH16230_20X.h5` (72 planes)
  and of the four `dataset_202107{10,14,21,29}_denoising_PVD_array.h5` (102, 105, 117, 197 planes), each
  `zyx`, 512 x 512, uint16, `chunk`;
- raw 15-78: `noisy/img_1..32` and `clean/img_1..32` of `dataset_20210604_denoising_ZIM504.h5`, each `zyx`,
  24 to 33 planes of 512 x 512, uint16, `chunk`.

On the real host (2026-12-20), each job in a workspace of its own, so nothing was cached:

- `harness smoke`: `ok: true`, 79 raws, no warnings, no errors, `bytes_fetched` 290455552, 2 min 26 s.
  `www.kaggle.com` answered 404 to 9 of 292 range requests; each was waited out.
- `harness describe --binding <the 79 arrays> --planes 2`, in one go: `ok: true`, 79 of 79 arrays measured, no
  errors, `bytes_fetched` 462422016, 3 min 1 s. The host served 120 range requests in each full minute of the
  run and answered 404 to 17 of 464; each was waited out, and `clean/img_1..32` of the ZIM504 file (raw 47-78)
  were read after the 2-D files and `noisy/img_1..32`, in the same job. (The host's 6 further 404s in each
  job are its answers to HEAD, which `io` handles.)
- Values: the three groups of the OH16230 file read in full by range (3 x 72 planes) equal h5py's read of the
  same file fetched whole, plane for plane in text order of the names; `img_1` of `noisy_1`, `noisy_2` and
  `clean` has the ranges the record states ([413, 938], [414, 885], [423, 2630]). Regions of `noisy/img_7` and
  `clean/img_7` of the ZIM504 file (a plane crop, a stepped z range, reversed rows and columns) equal h5py's
  own indexing of the dataset.

On a mock range server (the harness's `tests/rangeserver.py`; not part of this directory, since a pull
request adds one snippet directory): 404s between the blocks of a read and at the first open are waited out
with the waits 2, 4, 8, ...; seven refusals in a row are survived and the eighth raises `StillFailing` with
the URL after 190 s of waits; a missing key raises its KeyError without a wait, also when the host throttles
during the lookup; a 5xx that `io` has already waited minutes for ends by the 10 minute limit; the byte cap is
raised as `BudgetExceeded`; a host without Range is staged whole (`file`); a process whose read failed for
good inside h5py's open or read exits cleanly.

