# mia-snippets spec (version 1)

## 0 What goes where

The harness is the one part of the system the workflows cannot write or repair: agents use it and never change
it, and a defect in it stops every dataset until a person fixes it. Snippets are written, tested and replaced by
agents. The line between them is drawn to keep the harness small.

**The harness keeps the promises made to every dataset. A snippet knows one source.**

The harness owns:

- which pixels are needed: sampling, crop placement, splits and the stage plan, reproducible from a seed;
- what is written: crops, their PNG encodings, sparse OME-Zarr pyramids, provenance and reports;
- the independent checks: `verify`, `check-stage`, the geometry check, the content filter. A report states only
  what was checked;
- the limits: the byte cap, the host allowlist on every redirect hop, the memory cap, validators, and the
  integrity of what it caches (lengths, Content-Range, zip CRCs);
- generic transport: range reads, whole-file fetches, zip members, directory listings and the retry of transient
  failures, the same for every host.

A snippet owns:

- what its format means: headers, axes, dtype, voxel size, channel and object names, labels drawn from
  annotations;
- how its pixels are read: which files, by range or whole (`NeedsFetch`), how a page is decoded, and reading only
  the region it is asked for;
- every variant and quirk of its format and of one dataset's files.

The binding chooses between snippets and params. The debugging round diagnoses a failed round and advises the
next match: other params, another snippet, or `needs_snippet`, which has a new snippet written.

A change goes into the harness only when all three hold:

1. every dataset needs it, or it keeps one of the promises above;
2. no snippet, binding or rerun can do it;
3. it is small and can be tested without a real host.

A failure that one host or one file causes is not a harness defect unless the harness broke one of its own promises: it
asked a reader for more than it needed, it wrote or reported something it did not check, or it let a limit through. The
harness asks a reader for the boxes it needs. A crop with a size along z it asks for as boxes several planes deep (a
range of z, with a step where a label level keeps one plane in several), so that a reader decodes what lies under a box
once and not again for each plane; a reader whose box is not its planes is read a plane at a time. Of a `plane`-access
array, where any box costs its plane, it asks once per plane: for the box that spans what its crops cover there when it
writes a stage, and for the whole plane, when that is small enough to hold, where the next crop or a search for
annotation may need the rest of it (the crop job, a filter's test of a plane crop). Of a time series it asks for one
frame a read: `t` is an index in every region, never a range, so a reader whose frames are files never has to join
files, and a crop of several frames is as many reads of what a crop of one frame reads once. A host that the generic transport
cannot serve is a finding of the debugging round, decided by a person; `io` gets no new branch for one server.

What transport promises is a closed list: the behaviours that the mock-server tests in `harness/tests/test_io.py`
pin, the same for every host. A host they cannot serve rests, or a person drops its files (`manual://`). The list
grows only by the three conditions above.

`io` has two branches that exist for single hosts. They stay, there are no further ones, and one that a defect
forces a change to is removed, not extended:

- a refused HEAD (400, 403, 404, 405) is followed by a one-byte ranged GET (figshare, Dataverse, Kaggle, the GDC);
- a `Content-Range` without the `bytes` unit is read (the GDC).

Its policies hold for every host: a 4xx that names no wait is asked once more; a wait that a server names
(`Retry-After`, and `X-RateLimit-Reset` on a 429) is waited, within a limit on one wait and on all the waits of a
request; a request a host drops, cuts short or answers with a 5xx is asked again after 1, 4, 16, 60 and 120
seconds and then five times after 300, so that a job waits out an outage of 28 minutes with what it read in
hand; a small zip member is one request, header and data together. Every request carries the `User-Agent`
the deployment set (`MIA_HARNESS_USER_AGENT`, the whole header as hosts are to see it); with none set a request
says nothing of the deployment and carries the HTTP library's own. A host that states its rate limit
(`x-ratelimit-remaining`, as Zenodo and GitHub do) is sent one request at a time by a job, and the job spaces
them so that the requests the host has left last until the window's reset (`x-ratelimit-reset`); the count is
the host's over every job at the deployment's address, so jobs share the window without knowing of each other.

A host that answers a request carrying Range with a 4xx, and serves the same file to a plain GET, is not read by
range: the read raises the host's answer. Reading such a host is a snippet's work, written for it case by case.
The snippet catches the error and takes the file whole with `io.fetch`, which gets it a file of one piece (8 MiB)
whose size a HEAD gave. A longer file there, or one whose HEAD is refused as well, is the debugging round's
finding.

`harness describe`'s format parsers (§7) are the one place where the harness reads what a format means. They are
deprecated: a fallback for the match, which looks at a file before a binding exists, where a snippet does not say
what its file offers. They get no new format and no new key, and a new snippet does not rely on them: it says
what its file offers itself (§2).

## 1 Layout

```
mia-snippets/
├── SPEC.md                    this section, the contract (human-owned)
├── WITHDRAWN.yaml             snippets found to be wrong (human-owned)
├── harness/                   executable side of the spec (human-owned)
├── ci/                        PR rules (human-owned, §5)
├── .github/workflows/check.yml
├── snippets/<name>/           one directory per snippet, immutable once merged
│   ├── snippet.yaml           metadata (§3)
│   ├── snippet.py             the reader (§2)
│   ├── README.md              what it reads, how params are chosen, known limits
│   └── examples/<record-id>.yaml   ≥ 1 binding it was tested on (§4)
└── tensorizers/<name>/        one directory per tensorizer, immutable once merged (§8)
    ├── tensorizer.yaml        metadata: name, spec_version, summary, params, requires
    ├── tensorizer.py          describe() and tensorize()
    └── README.md              the sample it produces and its limits
```

`<name>` is a lowercase slug that is never reused. A snippet written for an issue is named
`<what-it-reads>-i<N>`, N being the issue's number, e.g. `tiff-zip-member-i90`: an issue has one pull request,
which adds one snippet, so no two pull requests add the same name. An installation that works on a fork
of this repository names its snippets `<what-it-reads>-<org>-<N>` (`tiff-zip-member-lab-90`), so that one taken
from the fork into this repository meets no name written here; the issue says which form it asks for. A name is
an identity and nothing more.
Nothing is read from its words or its number, and a snippet merged under another name (`tiff-zip-member`,
`mrc-http-3`) keeps it. A changed snippet is a new directory with a new name, and its `snippet.yaml` sets
`supersedes: <the one it replaces>`, or a list of names where it replaces several. Bindings keep pointing at
the version they were tested with.

## 2 Interface

```python
# snippets/<name>/snippet.py
from mia_harness.api import IO, Array, Source   # the only harness module a snippet may import

SPEC_VERSION = 1

def open_array(src: Source, io: IO) -> Array:
    """Open one array (raw or label) described by `src`. Must not read voxel data yet."""

class Array(Protocol):                     # defined in harness/src/mia_harness/api.py
    axes: str                              # e.g. "zyx", "czyx", "yx", "tzyx": letters from "tczyx", one per dimension
    shape: tuple[int, ...]
    dtype: numpy.dtype
    voxel_size_nm: dict[str, float] | None # per spatial axis, if the file says so, else None; time has no entry
    access: Literal["chunk", "plane", "frame", "file"]   # what a read costs for THIS source; may differ per file
    def read(self, region: dict[str, int | slice]) -> numpy.ndarray   # e.g. {"c": 0, "z": 17, "y": slice(…), "x": slice(…)}
    # optional: scales, the coarser scales the same source stores (below)
```

- **The axes are letters from `tczyx`**, kept in `harness/src/mia_harness/AXES`, which a round reads from its
  snapshot to know whether its harness reads time. `STAGE_ATTEMPTS` beside it says that `stage` takes `--blocks`
  and reports `unserved`: a round whose snapshot holds the file runs a failed stage job again.
- **A time series is one array with a `t` axis**, whatever its files are: one file that holds every frame, a file
  per frame, an archive member per frame. Several files stacked along t are the reader's `urls`, as a file per
  plane is. A reader of a record with time presents the whole series, never one time point of it, and never a
  series as a stack whose planes are frames.
- **A region names one frame.** `t` arrives as an index, with a box of planes, rows and columns within that
  frame.
- **The frames come in the order they were taken**, and frame i of a label is frame i of its raw. Names sorted
  as text are not that order (`frame1`, `frame10`, `frame2`), and `urls` and a glob's matches come sorted by
  name. The reader takes the order, and which label frame belongs to which raw frame, from what the source says
  (an index in the file, a number in the name, the record's documents), and its README says from what. A reader
  that can establish neither does not present the series. The harness sorts nothing and guesses nothing: it
  refuses a label whose extent differs from its raw's along any axis but c, and equal lengths do not say that
  the frames are the same ones.
- **`access` says what a read of the source costs, and is the same in every job**: `chunk` what the box
  touches, `plane` the plane the box lies in (a file per plane, a file per frame of a movie, a page that is
  compressed whole), `frame` the frame it lies in, every plane of one time point (a volume file per time point
  that is taken whole), `file` the file. A reader takes a file whole because the file cannot be read in part,
  never because the cache holds it. On an array without t, `frame` reads as `file`.

- **Type hints are required.** `open_array` is annotated exactly as above, and CI rejects it otherwise. Use
  hints throughout the snippet; `Source`, `IO`, `Array` and the exceptions below all come from `mia_harness.api`.
- **`Source`** holds:
  - `urls: list[str]`: one per file, sorted. There are several when the dataset is one file per Z slice.
    Zip members are written `<zip url>::<member>`. A glob url, `<zip url>::<glob>` over a zip's members or
    `<dir url>/::<glob>` over an HTTP directory index (`fnmatch` syntax), stands for every matching file, sorted
    by name; `io.expand` resolves it, and a snippet that takes globs says so in its README.
  - `params: dict`: snippet-specific parameters declared in `snippet.yaml`, e.g. an HDF5 key or an axis
    override.
- **A label array is of an integer or boolean type.** A stage writes label ids, so `smoke`, `crop` and `describe`
  refuse a label of any other type; a snippet that reads a mask stored as floats presents it as integers.
- **`access` is reported at runtime** by the opened `Array`, because the same snippet can meet a stored zip
  member in one dataset and a deflated one in the next. `snippet.yaml` doesn't declare it.
- **A reader of a pyramid says which scales its source stores.** The opened `Array` may carry `scales`: a list
  with one entry per coarser scale of the same source, each the whole-number factor per axis against the opened
  array and the `params` that open it through this snippet:

  ```python
  array.scales = [{"factors": {"y": 2, "x": 2}, "params": {"scale": 1}},            # z as the opened array
                  {"factors": {"z": 2, "y": 4, "x": 4}, "params": {"scale": 2}}]
  ```

  The harness opens a scale by calling `open_array` again with the binding's `params` updated by the scale's,
  and only for a stage whose rule asks for the source's levels (`use_source_multiscales`, §7): a level is then the
  scale that has exactly the level's factors, with the voxels as the source stores them. The harness never
  reduces a scale further: a level no scale has is reduced from the opened array in one step, as every level
  is under a rule that does not ask. A reader offers a scale only where all of this holds, and leaves out one
  of which it does not:
  - the factors are whole numbers, the same along y and x, and an axis left out is not scaled; c and t never are;
  - voxel `i` of the scale covers voxels `i·f` to `(i+1)·f` of the opened array along each axis, computed from
    what the format says (a precomputed scale's `resolution` and `voxel_offset`, an OME-Zarr
    `coordinateTransformations`, an N5 `downsamplingFactors` and `offset`). A scale whose offset the format
    does not state, or states as not zero on that grid, is not offered: matching shapes and voxel sizes do not
    show a shared origin;
  - the scale opens with the opened array's axes and data type and the shape its factors give (the array's over
    the factor, rounded up, so a last voxel covers what remains), and a label's values are the same ids;
  - its `params` are declared in `snippet.yaml`.

  The harness checks what a reader declares before it reads a level from it: the scale's shape when it opens
  it, and its place against the opened array on real data, in `smoke`, `crop` and `stage` (§7): on a crop's box
  the array must match the scale at the index it declares at least as well as one voxel of the scale off along
  each axis it scales. A raw is compared with the mean of each block, a label by whether each block holds the
  scale's id, so a source that keeps a block's first voxel, its middle one or its most frequent id passes
  alike. A box that holds fewer than 16 voxels of a scale along y or x cannot tell, and no level is read from
  a scale that was not checked: a crop of 256 uses the scales up to 8. A scale that fails or cannot be checked
  is dropped with a line in the report and its level is reduced from the opened array, so a wrong declaration
  costs the saving, never a job. `scales` is plain data: a reader
  that sets it runs unchanged on a harness pinned before it, which reads every level from the opened array.
- **All I/O goes through `io`**, which counts network bytes and enforces the job's byte cap:
  - `io.open(url)`: a seekable binary file backed by HTTP or S3 range requests and an on-disk cache
  - `io.fetch(url)`: a local `Path` holding the whole file, staged once
  - `io.list(url)`: the entries of a zip (its members) or of an HTTP directory index (a url ending in `/`;
    subdirectories keep their trailing `/`)
  - `io.expand(url)`: a glob url as the plain or member urls it matches, sorted; any other url as itself
  - `io.read_many(reads)`: several reads at once, answered in the order asked. A read is a url (the whole
    file) or `(url, start, end)`, its bytes `[start, end)`; the answer is `None` for a file its host says is not
    there (404, 410), a chunk that was never written. The reads share the job's four connections and its byte
    cap: blocks the job already holds cost nothing, reads in one block are one request, and a batch that would
    pass the cap raises `BudgetExceeded` with what fitted fetched and kept. A reader of a format that keeps a
    file per chunk, or several chunks in a file, asks for every chunk under a box in one call. It takes no zip
    member. A round may pair a reader with a harness pinned before this method, so a reader asks for it and
    reads one at a time where it is absent:

    ```python
    many = getattr(io, "read_many", None)
    bodies = many(reads) if many else [one(read) for read in reads]   # `one`: the reader's own single read
    ```

  `io` hands on a file's bytes as its server stores them. It asks for no content coding, and a body the server
  sends coded all the same (`Content-Encoding: gzip` on an object stored that way, as cloud-volume writes
  precomputed chunks to S3 and GCS) is not decoded: sizes and ranges count the stored bytes, and the snippet
  that knows the format inflates them.

  `io` records each file's validators (ETag, Last-Modified, size) for provenance, and refuses a server that
  answers a range request with the whole body. In a writable dataset cache it also records them in
  `files.json` beside the entries; a job whose hosts do not include the URL's (a re-stage from the cache with no
  network, or a dataset a human dropped: buffers spec §3) resolves the URL through that manifest instead of a
  HEAD request and reads the cached whole file in place, range reads and zip members included. A
  `manual://<record>/<name>` URL exists only through `files.json`; without an entry it raises
  `FileNotFoundError` naming the drop.
- **Exceptions are part of the API.** `harness.api` defines `NeedsFetch` (raised by `io.open` for a file that
  can't be read by range, e.g. a deflated zip member: catch it and use `io.fetch`), `HostNotAllowed` and
  `BudgetExceeded`. Snippets import them from `mia_harness.api`, the only harness module a snippet may import.
- **`io` follows redirects itself** and checks every hop's host against the hosts the job was granted
  (`MIA_HARNESS_ALLOWED_HOSTS`, set by the worker) before requesting it. An entry `*.<domain>` grants every
  host under the domain: a person approved it for a dataset whose host names a server per download. A hop
  outside that set raises
  `HostNotAllowed`, with the host and the redirect chain so far, instead of failing later as a generic proxy or
  connection error. `ftp://` URLs raise the same error. The harness reports it as `host_not_allowed` in the
  command's JSON output, and the match agent's prompt says to report `blocked` with that host rather than
  work around it.
- **A read too large for the job is a `MemoryError`.** Every `harness` command limits the memory its process
  may still allocate when it starts (`MIA_HARNESS_MEMORY_MB`, 10000 by default), below what LSF allows the job.
  A snippet that takes more, a whole slide page decoded at once for example, fails there, and the command
  reports the error like any other a snippet raises; without the limit LSF kills the job with no report, and
  in a match job the agent with it. The remedy is a reader that reads the region it is asked for.
- Snippets never open sockets, call `requests`/`urllib`/`fsspec`
  directly, run subprocesses or write outside `io`'s staging.
- **A param that does not fit names the choices.** A snippet whose param is missing or does not fit the file (a
  channel, an HDF5 key, an object number) raises an error that lists what the file offers. The match agent reads
  the choices from `harness smoke`'s error, so no other tool has to know the format. No param of a new snippet
  needs `harness describe`'s format parsers to be chosen, and its README does not send a reader to them: they are
  deprecated (§0).
- **Pure readers.** A snippet reads; it never crops, samples, resamples, normalises or writes output. Those belong
  to the harness, so every crop goes through the same code.
- **Independent.** A snippet imports only the harness API, its own module and the dependencies on the allowlist
  (§3). It never imports another snippet. Shared code goes into a new snippet, not into a common module.

## 3 `snippet.yaml`

```yaml
name: tiff-zip-member
spec_version: 1
summary: One TIFF from a zip member or a plain URL; deflated members are fetched whole.
formats: [tiff, ome-tiff]          # mia-agentic-search data.formats values it handles
containers: [zip, http]            # zip | http | s3 | local
params:                            # every param the binding may set; nothing else is accepted
  axes: {type: str, required: false, doc: "override when the TIFF's own axes are wrong; reason required in binding"}
requires: [numpy, tifffile, imagecodecs]   # must be in the harness environment's allowlist
tested_on: [bbbc034-hipsc-nuclei-3d]       # = examples/*.yaml
supersedes: null
```

A snippet that needs a dependency outside the allowlist can't add it. The agent reports this, and a human
extends the harness environment.

## 4 Binding

A binding says how to read one dataset. It is data, not code. The worker writes it once per stage into
`paths.state_dir`, and the workflow holds its path and hash. The status comment shows a copy. A new
snippet's PR includes the binding as `examples/<record-id>.yaml`, so its reviewer reviews both.

```yaml
record: bbbc034-hipsc-nuclei-3d
record_commit: 37e18f6e…
snippets_commit: 4c1d…              # mia-snippets commit the snippets below were taken from
raw:
  - snippet: tiff-zip-member
    urls: [https://data.broadinstitute.org/bbbc/BBBC034/BBBC034_v1_dataset.zip::AICS_12_134_C=2.tif]
    params: {}
labels:
  - snippet: tiff-zip-member
    urls: [https://data.broadinstitute.org/bbbc/BBBC034/BBBC034_v1_DatasetGroundTruth.zip::ground_truth_segmented.tif]
    params: {}
    pairs_with: 0                  # index into raw; shape must match on every axis except c
    label_key: manual_gt-nucleus-instance   # miao#13 label name, from the record (mia-agentic-search's rules)
    segmentation_type: instance    # instance | semantic | binary (decides PNG encoding)
reasons: ["axes zyx from ImageJ metadata, matches record", …]   # one per non-default decision
```

`raw` may list several volumes (e.g. one per file set). Crops are drawn across them.

## 5 Immutability and review (CI in `mia-snippets`)

`check.yml` runs on every PR, and branch protection requires it:
- **Only additions.** A PR may only add files under one new `snippets/<name>/` or one new `tensorizers/<name>/`. It fails if it changes or
  deletes anything under an existing snippet, or touches `harness/`, `ci/`, `SPEC.md`, `WITHDRAWN.yaml` or
  `.github/`, unless the PR author is a listed human maintainer. autodev already refuses agent commits that
  touch `.github/`.
- **Valid metadata.** `snippet.yaml` validates against the harness schema, `name` matches the directory and
  isn't already used, every `requires` is on the allowlist, and every `tested_on` has an example binding.
- **Static import check.** It rejects network, subprocess and `os.system` imports, `__import__`, `exec`, `eval`
  and `compile`, the interpreter modules `sys`, `builtins`, `runpy`, `code` and `pty`, imports of other snippets,
  and `pickle` or any `allow_pickle` that is not a false constant. This supplements the sandbox; it doesn't
  replace it.
- **Real-data tests run on the cluster, not on the CI runner.** The mia-data worker publishes a
  `mia-data/crops` **commit status** on the exact PR head SHA, alongside a readable PR comment.
  - Branch protection requires both `check` and `mia-data/crops`, with the status restricted to the trusted
    app that publishes it.
  - Comments and labels never authorise a merge.
- **PRs that add no snippet** (harness, `ci/`, `SPEC.md` or `WITHDRAWN.yaml` changes by a maintainer) get
  `mia-data/crops` = success, "no snippet in this PR", from the poller. The status is set when the head's
  diff against `main` touches nothing under `snippets/`.
- **Human-authored snippet PRs** (the first hand-written snippets) get their status from the manual
  admission command `mia-data test-pr`.

## 6 Withdrawing a snippet

`WITHDRAWN.yaml` lists snippets that turned out to be wrong, e.g. one with a wrong axis order:

```yaml
- {name: tiff-zip-member, reason: "transposes yx on BigTIFF", at: 2026-11-02, by: <maintainer>}
```

Withdrawing is human-only (§5) and never deletes the snippet. Its effects:
- The match agent skips withdrawn and superseded snippets.
- The harness refuses to run a withdrawn snippet, so pending tests and production for it stop.
- **Published crops are never deleted by the system.** When `manifest.json` is rebuilt (on every publication,
  or with `mia-data reindex`), every crop whose `crop.json` names a withdrawn snippet is marked
  `withdrawn: true` with the reason. Consumers must skip those crops.
- `mia-data crops-by-snippet <name>` lists them. Deleting files is a manual operator action outside the
  system.
## 7. Harness CLI

```
harness smoke   <binding.yaml> --snippets <dir> --record <record.yaml> [--size 256]   # open every array, check vs
                                                                       # record, read one patch (+ labels); a
                                                                       # scale the reader offers (§2) is opened
                                                                       # and checked against that patch, and one
                                                                       # that is not what it declares is a warning
harness crop    <binding.yaml> --snippets <dir> --record <record.yaml> --n N --seed S --round R --batch B
                --out DIR [--existing MANIFEST] [--size 256]           # open every array, smoke's checks vs the
                                                                       # record and of labels vs raws, then sample
                                                                       # + write crops; a raw smaller than --size
                                                                       # is cropped whole (no size verdict: a
                                                                       # buffer plan decides what fits it); the
                                                                       # scales the readers offer (§2) are checked
                                                                       # on the first 8 crops: a dropped one is a
                                                                       # warning, and report.json's
                                                                       # `source_scales` gives per raw the
                                                                       # factors of those that held for it and
                                                                       # for each of its labels
harness verify  DIR --binding <binding.yaml> [--existing MANIFEST] [--size 256]   # output checks; no snippet code
harness preview DIR --out PREVIEW                                      # label overlay PNG per crop
harness stage   <binding.yaml> --snippets <dir> --record <record.yaml> --plan plan-rule.json
                --voxel-size voxel_size.json --out DIR [--seed N] [--blocks DIR]
                                                                       # one sparse OME-Zarr 0.6 image per raw: only
                                                                       # the plan's chunks, each holding what
                                                                       # crops cover of it; provenance under
                                                                       # attributes.mia; geometry check of 8 planned
                                                                       # samples per group; intensity_sample from
                                                                       # what crops cover of 8 written level-0
                                                                       # chunks per channel
                                                                       # a rule with `filters` (`content`: the
                                                                       # crop job's test; `labelled`: a nonzero
                                                                       # pixel in a label paired with the raw, a
                                                                       # raw without labels failing) tests each draw:
                                                                       # the labels over its whole footprint, then
                                                                       # the raw's full-resolution box,
                                                                       # and draws again until the split's count
                                                                       # or 2000 rejections in a row; stage.json
                                                                       # then gives each volume's `selection`
                                                                       # (wanted, staged, draws, rejected by
                                                                       # reason) and lists a raw that kept no
                                                                       # sample under `unstaged`, unwritten, with
                                                                       # its selection and its planes; a volume
                                                                       # that kept fewer crops than it was owed
                                                                       # has its selection without a filter too
                                                                       # what writing a kept draw reads is read
                                                                       # at the draw, so the job's byte cap ends
                                                                       # the draws, not the stage: the crops kept
                                                                       # are written and the selection says
                                                                       # `ended: byte_cap`
                                                                       # a rule with `size` ({"z": 32}) places
                                                                       # crops that deep: levels then scale z as
                                                                       # they scale y and x, never time
                                                                       # a rule with `gather` ([0]: raw indices)
                                                                       # takes those raws' crops from as few
                                                                       # planes as hold them
                                                                       # a rule with `use_source_multiscales` (true)
                                                                       # takes a level from the scale the reader
                                                                       # offers (§2) at exactly the level's
                                                                       # factors, as the source stores it; any
                                                                       # other level, and every level of a rule
                                                                       # without it, is reduced here from the
                                                                       # array; each such scale is first checked
                                                                       # against the array on the first 8 kept
                                                                       # samples (the array reduced to the scale
                                                                       # must match it best at the index it
                                                                       # declares, not a voxel off); a scale that
                                                                       # fails is a line of stage.json's
                                                                       # `scales_dropped` and its level is
                                                                       # reduced from the array; `attributes.mia`
                                                                       # (`source_scales`) and stage.json's
                                                                       # levels (`read_from`) say per level which
                                                                       # scale it is, and the multiscales
                                                                       # metadata names such a level's method
                                                                       # `source`
                                                                       # a stage that fails says why in
                                                                       # stage.json's `errors` and on stderr; one
                                                                       # that ended on a request its host never
                                                                       # served (given up after every wait on a
                                                                       # dropped connection, a 5xx or a 429)
                                                                       # names it: `unserved: {host, outcome}`.
                                                                       # One that ended on a request, whatever
                                                                       # the host answered, names that too:
                                                                       # `ended_on: {host, outcome}`; for a
                                                                       # redirect to a host the job may not
                                                                       # reach, the host that sent it.
                                                                       # --blocks: the blocks read by range are
                                                                       # kept there when the stage fails or is
                                                                       # killed, and a later job with the same
                                                                       # directory asks only for the rest; a
                                                                       # kept block counts toward the byte cap
                                                                       # as a fetched one (`bytes_kept`, part
                                                                       # of `bytes_fetched`), so the job draws
                                                                       # the crops a first job would have. Only
                                                                       # blocks of a file whose host sent an
                                                                       # ETag or a Last-Modified are kept, and
                                                                       # a stage that ends well removes them
harness check-stage DIR   # 0.6 schemas, sample coverage and zarr.json digests of a stage output, recorded in it;
                          # loads no snippet code
harness list    <url>                                                  # the members of a zip or the names of an HTTP
                                                                       # directory index (a url ending in /); with
                                                                       # ::<glob>, the file urls the glob stands for
harness describe <address> [--out FILE] [--text FILE]                  # what one file says about itself, as JSON on
                                                                       # stdout; no snippet code. --text: a
                                                                       # document's text, into that file
harness describe --binding <binding.yaml> --snippets <dir> [--record <record.yaml>] [--planes 5] [--out FILE]
                                                                       # what the bound arrays measure on a few planes
```

`describe` answers what a binding's author cannot know without looking, and runs no model: the same input gives
the same JSON. It exits like smoke: 0 when `ok`, 1 with `errors` otherwise, and a refused host is in
`host_not_allowed`.

- **A file.** `<address>` is a url, `<zip>::<member>`, or a glob as `list` takes it, which stands for its first match
  (`url` names it and `matched` says how many there were). Headers and metadata only, at most 64 MiB whatever the
  job's cap. `format` is what the first bytes say, and the other keys are that format's:
  `tiff` / `ome-tiff` (`first_page`: shape, axes, dtype, compression, photometric, colormap, resolution; `imagej`;
  `ome.images[]` with sizes, physical pixel sizes and `channels[]` named in file order; `series[]`, or `series_error`
  when listing them would pass the cap), `mrc` (dims, mode, cell and voxel size, origin, axis order, text labels),
  `hdf5` (`nodes[]`: path, shape, dtype, chunks, compression, attrs), `imod` (model dims, scale, offsets, pixel size;
  `objects[]` with `number` from 1 as a binding names it, `name`, contours, points, `open`, `scattered_points` and the
  `sections` it covers), `png` and `jpeg` (size, bit depth, mode, palette), `zip` (member names). A url ending in `/`
  is `zarr` or `n5` when it holds their metadata documents (`metadata`, and `arrays` for the datasets of a multiscale
  group), otherwise `directory` with its index's names. A file whose first bytes are text is `text` and a Word
  document is `docx` (its paragraphs, one per line): `text` is how it starts, `characters` and `lines` its length,
  and `--text FILE` writes the whole text there, up to 4 MiB characters (`truncated` says it was cut), to be read
  and searched as a file. Any other file is `unknown`, with its first bytes as `magic`; that is not an error.
  The keys of `tiff`, `ome-tiff`, `mrc`, `hdf5`, `imod`, `png`, `jpeg`, `zarr` and `n5` are deprecated (§0): a
  fallback that gets nothing new. Listing (`zip`, `directory`), `text` with `--text`, and `--binding` are not.
- **A binding's arrays**, opened through their snippets as smoke opens them. Each label array, on `--planes` planes
  evenly spaced through z (the central 1024×1024 pixels of each): `fraction_nonzero`, the number of distinct nonzero
  `ids`, and how many 4-connected components each id has, as `one_component_ids`, `median_components` and
  `max_components`. One component per id is what instance ids look like; a few ids with many components each is what
  semantic ids look like. Each raw array, on its middle plane: `min`, `p1`, `p50`, `p99`, `max` per channel (the first
  8). An array whose reader offers scales (§2) lists them as `scales`, as the reader declares them. With `--record`,
  smoke's `warnings` and label-against-raw errors are reported too. What was measured before the byte cap is kept,
  and the cap is then the error.

Everything a file states is untrusted data: each string is cut to 300 characters with control characters replaced,
each list or mapping to 100 entries and nesting to 8 levels, marked `... (cut)`.

The stage CLI changed its inputs in this version (`--plan`/`--voxel-size` replace `--levels/--patch/--voxel-size-nm`),
so a worker pinned to this harness must send the new flags. Do not advance a deployment's harness checkout to this
commit before the worker that writes `plan-rule.json` and `voxel_size.json` is deployed.

`--snippets` is a read-only snapshot of one exact commit, never a branch resolved again. Snippets are imported
from that directory only. Every command takes its byte cap from the job environment; command-line options can't
raise it.

## 8 Tensorizers

A tensorizer turns a stack of co-centred patches, one per pyramid level, into the arrays a model consumes. It is
the second pluggable unit, reviewed and frozen like a snippet, and composed with readers only by the harness
(`harness stage` writes pyramids through snippets; `harness tensorize` reads them and calls the tensorizer).

```python
# tensorizers/<name>/tensorizer.py
from mia_harness.tensor_api import Sample, Stack, TensorSpec   # the only harness module a tensorizer may import

SPEC_VERSION = 1

def describe(params: dict) -> TensorSpec:
    """Output arrays by key: (shape with the symbols L, C, P, dtype). A key ending "/*" matches any number of keys."""

def tensorize(stack: Stack, params: dict) -> Sample:
    """Pure: no I/O. Returns the described arrays plus a JSON-safe "meta" dict."""
```

`Stack.levels` are `LevelPatch(factor, img (C, P, P), labels {key: (P, P)}, scale_nm, translation_nm, start_px)`.
The harness checks every output against `describe()` (shape, dtype, no undescribed keys) and fails the command on
a mismatch. The first tensorizer is `muvit-2d`.

A crop with a size along z has that axis in every array: `Stack.axes` is `zyx`, `img` is `(C, D, P, P)`, a label
`(D, P, P)`, and `scale_nm`, `translation_nm` and `start_px` have one entry per axis. A crop with a size along t
has t before it: `tzyx`, `img (C, T, D, P, P)`. Along t everything is counted in frames: a scale of 1, the level's
first frame as translation, and no entry in `Stack.centre_nm`, which holds the axes of space (along t a sample has
a start, the same at every level, and no centre). A crop of one frame of a series has no t axis of its own; its
frame is in `Stack.plane`, where a plane crop's plane is. A tensorizer takes a crop with a size only when its
`describe()` names the symbol `D` or `T`; the harness refuses the others before it reads anything, and checks a
sample's frames and depth by the name of the axis. `muvit-nd` takes the axes of its buffer as the param `axes` and
is `muvit-2d` on planes.

**Splits and levels (the stage plan).** A volume is cut once, along the axis that holds the most whole footprints
of a crop (the box its coarsest level reads; ties go to t, then z, then y, then x), into one range per split: runs of whole
footprints shared by the fractions, in an order shuffled by the volume's seed. A volume with fewer footprints than
splits along every axis goes whole to one split. A crop's coarsest level is placed about its centre and every finer
level inside the source voxels the coarsest reads, as near the centre as that allows, so no level of a crop reads
outside its split's range; a draw with no such place is drawn again (`rejected.levels`). `plan.split_ranges` and
`plan.level_start` are the two places that decide this, and a registry that checks a staged volume repeats them.
A level never scales time: a crop holds the same frames at every level, and a long series is cut along t.

**Crops are placed at random, each by itself**, and may overlap. Where a read of a raw costs a unit it lies in,
the rule names the raw and its crops are taken from as few units as hold them. A unit is one index along some axes:
t and z, those the array has, for a raw whose reads cost a plane (`gather`), t for one whose reads cost a frame
(`gather_frames`). The starts along those axes come in one order per volume, drawn from the seed, the record and
the volume; a split goes through those in its range, each giving as many crops as footprints fit side by side in
it, at random places along the other axes, and through them again while crops are owed. A crop of several frames,
or one deeper than a unit, lies on a run of units. The rule says which raws are gathered, never the `access` an
opened array reports: a reader may report another in the next job, and two jobs of one rule place their crops
alike.

**Chunks and shards (the staged layout).** The staged arrays have the axes t, c, z, y, x, those the source has,
in that order; the time axis is `{"name": "t", "type": "time"}` with no unit, a scale of 1 and, as translation, the
first frame the level holds. A chunk of a staged level is one plane of patch × patch voxels of one
channel of one frame, and only the chunks a planned crop touches are written. A chunk holds the source in the parts of it that crops
cover and the fill value beside them: a stage reads from the source the box of each crop at each level and no more,
except that an array read by whole planes is asked for the box that spans its crops on a plane. So a planned chunk is
not the source everywhere, and only a planned sample's region is. Chunks are kept in Zarr v3 shards: a shard is one file
that holds 64 planes by 4 × 4 chunks of one channel (for a patch of 256, a slab of 64 × 1,024 × 1,024 voxels along z, y,
x), or as many chunks as the array has along an axis where it has fewer. Along t a shard holds one frame where the
array has z and 64 frames where it has none: 64 chunks along the axis before y, so a movie is laid out as a stack
is. The stage job adds each chunk to the end of its
shard's file as the chunk is ready and writes the shard's index, with its checksum, when the array is written
(`shard.py`); a shard none of whose chunks was planned has no file. The index is the one place that says whether a chunk
was staged, and a staged array is a plain Zarr v3 array that any reader of the sharding codec opens. `PER_SHARD` is part
of what the staging version names.

A `Stack` comes from a sparse 0.6 artifact: the harness takes each level's patch from the starts the descriptor
names (`Pyramid.locate`; from its centre when it names none), and `LevelPatch.start_px` is the array index inside
the staged box. A descriptor whose patch
touches a chunk that was not staged raises `NotStaged` (a `LookupError` whose `.keys` name the chunks by their
place in the chunk grid) instead of returning fill values: a chunk that the index of its shard does not hold, or
whose shard has no file or no index that passes its checksum. An array that declares no shards is checked by its
chunk files. Legacy dense 0.5 artifacts still read as before.

A plan row may carry a **channel recipe** (buffers spec v0.5 §2), passed to the tensorizer as the `channels` param:
`{op: channel, index: k}`, `{op: mean}`, `{op: luminance}` make one channel; `{op: replicate}`, `{op: rgb}`,
`{op: additive}` make three. `mia_harness.tensor_api.RECIPE_CHANNELS` is the vocabulary and the harness checks the
sample's `C` against it; the arithmetic is the tensorizer's.
