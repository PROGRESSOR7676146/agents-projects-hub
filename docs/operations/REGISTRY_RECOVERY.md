# Missing registry entry recovery

When a missing project root and a missing allowed root prevent the registry from
loading, an owner-local recovery command can remove exactly that project entry
and allowed-root entry. The selected paths are independent: the missing project
root can be inside a different, retained allowed root, and need not be inside
the selected missing allowed root. Both exact selected paths must be missing.
This is a registry repair, not project deletion or
session archival. It never opens or changes Hub's SQLite state, history or
project data, creates directories, or initiates a replay. Existing bindings,
sessions, queued work and uncertainty remain in their previous state. In
particular, reusing the project ID may reconnect retained state: assess that
state through the appropriate supported recovery procedures before any reuse.

Use only local arguments; no Telegram input grants this authority. Preserve a
private backup of the registry before applying. For example, with fictional
paths and an ID:

```text
agents-projects-hub registry-recover /home/example/hub/registry.json --project-id example-test --allowed-root /home/example/missing-test-root
agents-projects-hub registry-recover /home/example/hub/registry.json --project-id example-test --allowed-root /home/example/missing-test-root --apply --snapshot PREVIEW_SNAPSHOT
```

Preview returns a snapshot digest and validates the complete proposed registry
in memory; it creates no candidate file and does not replace the source. An
unsafe source is refused before a lock sidecar is created and checked again
under the lock. Apply requires the digest from that preview,
the same registry path and exact selection. Under the shared product registry
lock it checks the source bytes, the exact selection, and the absence of both
paths, validates a private same-directory candidate with `load_registry`,
rechecks the source and absence, then atomically replaces the file. It refuses
missing or duplicated selections, ambiguous JSON keys, existing selected paths,
noncanonical or symlinked paths (including every retained allowed root), a
remaining project inside the selected root, and any invalid candidate. All
unselected entries and fields retain their values. No directory is created. The lock sidecar and temporary
candidate are files, not directories; the candidate is removed on refusal when
its name still identifies the created file. Apply explicitly sets candidate
permissions to `0600` before syncing, regardless of umask.

Initial creation of the lock sidecar with `umask 0777` is unsupported. If setup
is interrupted before its permissions are corrected, the new lock can remain
mode `000`, preventing later unprivileged writers from opening it. Use a umask
that permits owner read and write when the sidecar does not yet exist. An
existing accessible lock can be used with a more restrictive umask.

Registry and lock file paths must not traverse symlinks, and source, candidate
and lock must be regular files with one link. Recovery opens each ancestor and
file without following symlinks, pins their descriptors, and checks their
identities and the ancestry again before replacement. It locks the same sidecar
inode as ordinary registry writers, validates the actual candidate bytes, and
renames relative to the pinned parent directory before syncing it. Suspicious
changes cause refusal; a candidate whose name no longer identifies the file
created by recovery is left untouched for local inspection.
On Linux, search-only ancestors are supported through `O_PATH`; the registry's
immediate parent must also be readable so its descriptor can be synced. On
platforms without `O_PATH`, ancestors must be readable and failures are refused.

The lock coordinates cooperative product writers, not arbitrary external
writers or filesystem changes. Identity and content checks are point-in-time:
an untrusted process with the same UID can race after a check, replace directory
entries or modify an open inode, including between the final identity check and
rename or temporary-file cleanup. POSIX has no atomic conditional unlink by
inode. These checks therefore do not provide hostile same-UID isolation or an
absolute guarantee against removing a substituted name in that last interval;
run recovery only when other local processes with access are trusted and idle.
The missing-path checks are also point-in-time checks, not locks on those paths:
ensure other actors cannot recreate or alter them while applying. A directory-sync
or cleanup failure after replacement reports that the registry was replaced;
inspect the registry before any further action. This command
does not reload running processes or prove other projects are usable in an
installed deployment. Any live verification, restart or deployment needs its
own authorization and evidence.
