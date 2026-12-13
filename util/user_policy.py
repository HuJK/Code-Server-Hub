#!/usr/bin/python3
# Per-user policy: which GPUs and which host directories a user's container
# gets. This is site specific, so the behaviour lives OUTSIDE git tracking:
#
#   /etc/code-server-hub/conf_gpu.py      def get_gpus(user)   -> "all" | [0, 1, "GPU-<uuid>", ...]
#   /etc/code-server-hub/conf_storage.py  def get_mounts(user) -> {"rw": [...], "ro": [...], "rro": [...]}
#
# see example.conf_gpu.py / example.conf_storage.py. A missing file means
# the defaults below, which still read the legacy util/gpuuser.json and
# util/storageuser.json. The functions are evaluated again every time a
# container is started through create_docker.py, and by `user_cdi.py apply`.
import os
import sys
import grp
import pwd
import json
import stat
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import engine_util

CONF_DIR = "/etc/code-server-hub"
CONF_GPU = os.path.join(CONF_DIR, "conf_gpu.py")
CONF_STORAGE = os.path.join(CONF_DIR, "conf_storage.py")
LEGACY_GPUUSER = os.path.join(CONF_DIR, "util", "gpuuser.json")
LEGACY_STORAGEUSER = os.path.join(CONF_DIR, "util", "storageuser.json")

MOUNT_MODES = ("rw", "ro", "rro")
# destinations owned by create_docker.py itself (localtime, envs file, sock)
RESERVED_DESTS = ("/etc/localtime", CONF_DIR)


class PolicyError(Exception):
    pass


def warn(msg):
    print("WARNING: " + msg, file=sys.stderr, flush=True)


def get_user(username):
    """user object handed to conf_*.py. Raises KeyError for unknown users."""
    pw = pwd.getpwnam(username)
    gids = os.getgrouplist(username, pw.pw_gid)
    groups = []
    for g in gids:
        try:
            groups.append(grp.getgrgid(g).gr_name)
        except KeyError:
            groups.append(str(g))
    return SimpleNamespace(name=username, uid=pw.pw_uid, gid=pw.pw_gid,
                           gids=gids, groups=groups, home=pw.pw_dir)


# ------------------------------------------------------------ conf loading

def _check_root_only(path):
    st = os.stat(path)
    if st.st_uid != 0 or st.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
        raise PolicyError("{} must be owned by root and not group/world writable".format(path))


_loaded = {}


def _load_conf(path, func_name):
    """Return func_name from the conf file, or None if the file is absent.
    The file runs as root (create_docker.py is a sudo entrypoint for
    www-data), so refuse it unless only root can have written it. It is
    exec'd from source: no import, so no __pycache__ that could be swapped."""
    if not os.path.lexists(path):
        return None
    real = os.path.realpath(path)
    for p in (os.path.dirname(path), real, os.path.dirname(real)):
        _check_root_only(p)
    key = (real, os.stat(real).st_mtime_ns)
    if key not in _loaded:
        with open(real) as f:
            src = f.read()
        ns = {"__name__": os.path.splitext(os.path.basename(path))[0], "__file__": real}
        exec(compile(src, real, "exec"), ns)
        fn = ns.get(func_name)
        if not callable(fn):
            raise PolicyError("{} must define {}(user)".format(path, func_name))
        _loaded[key] = fn
    return _loaded[key]


# ------------------------------------------------------------ defaults

def default_gpus(user):
    if os.path.isfile(LEGACY_GPUUSER):
        with open(LEGACY_GPUUSER) as f:
            data = json.load(f)
        return data[user.name] if user.name in data else data.get("*", "all")
    return "all"


BASE_MOUNTS = {"rw": ["/data/local", "__HOMEDIR__"], "ro": ["/data"], "rro": []}
LEGACY_REMOVABLE = {"/data", "__HOMEDIR__"}


def _entry_key(entry):
    return tuple(entry) if isinstance(entry, list) else entry


def _merge_legacy(mounts, override):
    remove = override.get("remove", [])
    if not isinstance(remove, list):
        raise PolicyError("storageuser.json field 'remove' must be a list")
    bad = set(remove) - LEGACY_REMOVABLE
    if bad:
        raise PolicyError("storageuser.json field 'remove' only supports /data and __HOMEDIR__, got: "
                          + ", ".join(sorted(map(str, bad))))
    for mode in mounts:
        mounts[mode] = [e for e in mounts[mode] if _entry_key(e) not in set(remove)]
    add = override.get("add", {})
    if not isinstance(add, dict):
        raise PolicyError("storageuser.json field 'add' must be an object")
    for mode in MOUNT_MODES:
        for entry in add.get(mode, []):
            if _entry_key(entry) not in {_entry_key(e) for e in mounts[mode]}:
                mounts[mode].append(entry)
    return mounts


def default_mounts(user):
    mounts = {k: list(v) for k, v in BASE_MOUNTS.items()}
    if os.path.isfile(LEGACY_STORAGEUSER):
        with open(LEGACY_STORAGEUSER) as f:
            data = json.load(f)
        for key in ("*", user.name):
            if key in data:
                mounts = _merge_legacy(mounts, data[key])
    return mounts


# ------------------------------------------------------------ public API

def get_gpus(user):
    """"all" or a list of GPU index / UUID strings."""
    fn = _load_conf(CONF_GPU, "get_gpus") or default_gpus
    value = engine_util.normalize_gpu_value(fn(user))
    if value == "all":
        return value
    out = []
    for g in value:
        if isinstance(g, bool) or not isinstance(g, (int, str)) or "," in str(g):
            raise PolicyError("get_gpus({}): invalid GPU {!r}".format(user.name, g))
        out.append(str(g))
    return out


def _clean_path(p, user, what):
    if not isinstance(p, str):
        raise PolicyError("get_mounts({}): {} must be a string, got {!r}".format(user.name, what, p))
    p = p.replace("__HOMEDIR__", user.home).replace("__LOCALTIME__", os.path.realpath("/etc/localtime"))
    # ',' would inject options into the --mount fallback
    if not os.path.isabs(p) or "," in p or any(ord(c) < 32 for c in p):
        raise PolicyError("get_mounts({}): invalid {} {!r}".format(user.name, what, p))
    return os.path.normpath(p)


def get_mounts(user):
    """list of (host_path, container_path, mode), mode in rw / ro / rro.
    ro: read-only, sub-mounts keep their own mode (/data ro, /data/local rw)
    rro: recursively read-only"""
    fn = _load_conf(CONF_STORAGE, "get_mounts") or default_mounts
    value = fn(user)
    if not isinstance(value, dict) or set(value) - set(MOUNT_MODES):
        raise PolicyError("get_mounts({}) must return a dict with keys rw/ro/rro, got {!r}".format(user.name, value))
    out, seen = [], set()
    for mode in MOUNT_MODES:
        for entry in value.get(mode) or []:
            if isinstance(entry, (list, tuple)) and len(entry) == 2:
                src, dst = entry
            else:
                src, dst = entry, entry
            src = _clean_path(src, user, "host path")
            dst = _clean_path(dst, user, "container path")
            if dst in seen:
                warn("{}: {} mounted twice, keeping the first one".format(user.name, dst))
                continue
            if any(dst == r or dst.startswith(r + "/") for r in RESERVED_DESTS):
                warn("{}: {} is reserved, skipped".format(user.name, dst))
                continue
            if not os.path.exists(src):
                # a missing source would make the whole container fail to start
                warn("{}: {} does not exist, skipped".format(user.name, src))
                continue
            seen.add(dst)
            out.append((src, dst, mode))
    return out
