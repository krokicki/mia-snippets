"""The harness: the code every dataset runs through, which no agent can repair (SPEC §0).

It keeps the promises made to every dataset: which pixels are needed (sampling, placement, splits, the stage plan),
what is written (crops, pyramids, provenance, reports), the independent checks, the limits (byte cap, hosts, memory,
validators, cache integrity) and generic transport. Everything about one format or one dataset's files belongs to
a snippet; a choice between snippets belongs to the binding; a failed round's cause, to the debugging round.

A change belongs here only when every dataset needs it or it keeps one of these promises, no snippet, binding or
rerun can do it, and it is small and testable without a real host. Never a branch for one host or one file.
"""
