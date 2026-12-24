# _infrastructure/howdy-acceptance/source.py
"""Read fixture files from an approved commit as verified, immutable Git objects.

Every object read here is hashed and compared with the ID it was asked for: the
commit, each tree on the way to the file, and the file's blob. So the bytes that
leave this module are the bytes the approved commit ID names, whatever the
repository's refs, replacements or configuration say.

- Replacement objects are disabled twice: `--no-replace-objects` on every call
  and GIT_NO_REPLACE_OBJECTS=1 in its environment. A refs/replace/ entry is
  inert, and its presence is reported, not trusted.
- Lazy fetching is disabled (`--no-lazy-fetch` and GIT_NO_LAZY_FETCH=1): in a
  partial clone a missing object is an error, never fetched from a remote.
- Inherited GIT_* variables, system and global config, hooks and fsmonitor are
  dropped, so the environment cannot point Git at another object store.
- Paths are read from trees directly. Only regular files are exported:
  symlinks, submodules and executables are refused.
- SHA-1 repositories only; a SHA-256 repository is refused rather than guessed.
"""
import hashlib
import os
import re
import subprocess

COMMIT_RE = re.compile(r"[0-9a-f]{40}")
FILE_MODE = b"100644"
TREE_MODE = b"40000"


class SourceError(RuntimeError):
    """The approved source cannot be read as verified immutable objects."""


def git_env():
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_NO_REPLACE_OBJECTS="1",
               GIT_NO_LAZY_FETCH="1", GIT_TERMINAL_PROMPT="0", LC_ALL="C")
    return env


def git(repo, *args):
    # --no-lazy-fetch: a partial clone's missing object is an error, never fetched from its remote.
    # Git that lacks the option refuses it, so the read fails closed.
    argv = ["git", "--no-replace-objects", "--no-lazy-fetch", "-C", str(repo),
            "-c", "core.hooksPath=" + os.devnull, "-c", "core.fsmonitor=false", *args]
    proc = subprocess.run(argv, env=git_env(), capture_output=True, timeout=30, check=False)
    if proc.returncode != 0:
        raise SourceError(f"git {args[0]} failed: {proc.stderr.decode('utf-8', 'replace').strip()}")
    return proc.stdout


def object_id(kind, data):
    """The SHA-1 Git assigns to an object of this kind with these bytes."""
    header = kind.encode() + b" " + str(len(data)).encode() + b"\0"
    # nosemgrep: insecure-hash-algorithm-sha1 -- Git object IDs are SHA-1; this checks an ID, it is not a signature
    return hashlib.sha1(header + data).hexdigest()


def read_object(repo, kind, oid):
    """Raw object bytes, refused unless they hash to `oid` as `kind`."""
    data = git(repo, "cat-file", kind, oid)
    if object_id(kind, data) != oid:
        raise SourceError(f"{kind} {oid} does not hash to its ID")
    return data


def tree_entries(data):
    """Parse a raw tree object into {name: (mode, oid)}."""
    entries, i = {}, 0
    while i < len(data):
        space = data.index(b" ", i)
        nul = data.index(b"\0", space)
        mode, name = data[i:space], data[space + 1:nul].decode("utf-8", "surrogateescape")
        oid = data[nul + 1:nul + 21].hex()
        if len(oid) != 40 or name in entries:
            raise SourceError("malformed tree object")
        entries[name] = (mode, oid)
        i = nul + 21
    return entries


def replace_refs(repo):
    return [line for line in git(repo, "for-each-ref", "--format=%(refname)", "refs/replace/")
            .decode().splitlines() if line]


def export(repo, commit, paths):
    """Return ({path: bytes}, receipt) for regular files at `paths` in `commit`."""
    if not isinstance(commit, str) or not COMMIT_RE.fullmatch(commit):
        raise SourceError("commit must be a full 40-hex SHA-1")
    if git(repo, "rev-parse", "--show-object-format").strip() != b"sha1":
        raise SourceError("only SHA-1 repositories are supported")
    raw = read_object(repo, "commit", commit)
    header = raw.split(b"\n\n", 1)[0].split(b"\n")
    if not header[0].startswith(b"tree ") or len(header[0]) != 45:
        raise SourceError("commit has no tree line")
    root = header[0][5:].decode()
    files, blobs = {}, {}
    for path in paths:
        parts = path.split("/")
        if not path or any(p in ("", ".", "..") for p in parts):
            raise SourceError(f"refusing path {path!r}")
        oid = root
        for depth, part in enumerate(parts):
            entries = tree_entries(read_object(repo, "tree", oid))
            if part not in entries:
                raise SourceError(f"{path} is not in commit {commit}")
            mode, oid = entries[part]
            last = depth == len(parts) - 1
            if (last and mode != FILE_MODE) or (not last and mode != TREE_MODE):
                raise SourceError(f"{path} is not a regular file (mode {mode.decode()})")
        files[path] = read_object(repo, "blob", oid)
        blobs[path] = oid
    receipt = {"commit": commit, "tree": root, "blobs": blobs,
               "sha256": {p: hashlib.sha256(b).hexdigest() for p, b in files.items()},
               "replace_refs_present": len(replace_refs(repo))}
    return files, receipt
