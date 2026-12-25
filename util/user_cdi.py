#!/usr/bin/python3
# Per-user GPUs and mounts through CDI (Container Device Interface).
#
# Each user's container is created with ONE stable device name:
#     --device code-server-hub.local/user=<username>
# and this script writes /etc/cdi/code-server-hub.json where that name
# expands to the GPUs and bind mounts that conf_gpu.py / conf_storage.py
# (see util/user_policy.py) give the user. docker (>= 25, CDI enabled) and
# podman resolve CDI names every time a container STARTS, so a policy change
# only needs the spec regenerated and that user's container restarted.
# No image commit, no daemon restart.
#
# create_docker.py re-evaluates the policy of the user on every start, and
# util/policy_watch.py (service cshub-policy-watch) applies pushed changes and
# reconciles periodically. By hand, as root:
#   user_cdi.py apply [--user NAME ...] [--refresh] [--no-restart]
#       re-evaluate users, restart running containers as restart_policy() says
#       (default: when GPUs or mounts were taken away)
#   user_cdi.py generate [--refresh]
#       re-evaluate every user, containers pick it up at their next start
#   user_cdi.py show
#       print each user's current GPUs and mounts
#   --refresh: re-run nvidia-ctk first (driver upgrade, GPU added/removed)
import os
import re
import sys
import json
import fcntl
import stat
import shutil
import datetime
import grp
import pwd
import shlex
import tempfile
import subprocess
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import engine_util
import user_policy

CDI_KIND = "code-server-hub.local/user"
CONTAINER_LABEL = "code-server-hub.cdi"
SPEC_PATH = "/etc/cdi/code-server-hub.json"
# nvidia-ctk output used as the source of GPU edits. Kept outside the CDI
# spec dirs so it never registers a second nvidia.com/gpu kind
STATE_DIR = "/var/lib/code-server-hub"
NVIDIA_SRC = os.path.join(STATE_DIR, "nvidia-cdi.json")
# evaluated allocation per user {"gpus": [...], "mounts": [[src, dst, mode]]},
# what the spec currently gives; used to tell what changed
STATE_PATH = os.path.join(STATE_DIR, "state.json")
LOCK_PATH = "/run/code-server-hub-cdi.lock"
USERNAME_RE = re.compile(r"[a-zA-Z][0-9a-zA-Z]*")
# neutralizes legacy NVIDIA OCI hooks / nvidia runtime that would otherwise
# expose every GPU because CUDA images set NVIDIA_VISIBLE_DEVICES=all.
# Also guarantees every device has at least one edit
VOID_ENV = "NVIDIA_VISIBLE_DEVICES=void"
# rbind + rprivate like the docker --mount options used before. nosuid/nodev:
# setuid binaries and device nodes on shared storage are ignored inside the
# containers (defense in depth; it can't stop a docker-mode container root
# from CREATING them for use on the host, see README "docker vs podman")
MOUNT_OPTIONS = {
    "rw":  ["rbind", "rw", "nosuid", "nodev", "rprivate"],
    "ro":  ["rbind", "ro", "nosuid", "nodev", "rprivate"],    # sub-mounts keep their own mode
    "rro": ["rbind", "rro", "nosuid", "nodev", "rprivate"],   # recursively read-only
}


def log(*args):
    print(*args, file=sys.stderr, flush=True)


def device_args(username):
    return ["--device", "{}={}".format(CDI_KIND, username),
            "--label", "{}=user".format(CONTAINER_LABEL)]


# ---------------------------------------------------------------- nvidia src

def refresh_nvidia_src():
    if shutil.which("nvidia-ctk") is None:
        raise RuntimeError("nvidia-ctk not found")
    os.makedirs(STATE_DIR, mode=0o700, exist_ok=True)
    tmpd = tempfile.mkdtemp(dir=STATE_DIR)
    try:
        out = os.path.join(tmpd, "nvidia.json")
        base = ["nvidia-ctk", "cdi", "generate", "--format=json", "--output=" + out]
        # name devices by index AND uuid so get_gpus() can return either;
        # very old nvidia-ctk only takes one strategy, retry with its default
        for extra in (["--device-name-strategy=index", "--device-name-strategy=uuid"], []):
            r = subprocess.run(base + extra, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            if r.returncode == 0 and os.path.isfile(out):
                break
        else:
            raise RuntimeError("nvidia-ctk cdi generate failed: " + r.stderr.strip())
        with open(out) as f:
            json.load(f)  # validate before replacing the previous source
        os.chmod(out, 0o600)
        os.replace(out, NVIDIA_SRC)
    finally:
        shutil.rmtree(tmpd, ignore_errors=True)


def load_nvidia_src(refresh=False):
    """nvidia-ctk spec, or None on hosts without NVIDIA container support."""
    if refresh or not os.path.isfile(NVIDIA_SRC):
        if shutil.which("nvidia-smi") is None or shutil.which("nvidia-ctk") is None:
            return None
        try:
            refresh_nvidia_src()
        except Exception as e:
            log("WARNING:", e)
            if not os.path.isfile(NVIDIA_SRC):
                return None
    with open(NVIDIA_SRC) as f:
        return json.load(f)


# ---------------------------------------------------------------- spec build

def merge_edits(edits_list):
    merged = {}
    env = {}
    for edits in edits_list:
        for key, val in (edits or {}).items():
            if key == "env":
                for e in val:
                    env[e.split("=", 1)[0]] = e  # later wins
            elif isinstance(val, list):
                lst = merged.setdefault(key, [])
                for item in val:
                    if item not in lst:
                        lst.append(item)
            else:
                merged.setdefault(key, val)
    if env:
        merged["env"] = list(env.values())
    return merged


def sort_gpus(names):
    return sorted(names, key=lambda n: (0, int(n), "") if n.isdigit() else (1, 0, n))


def gpu_selection(user, gpus, nv):
    """(GPU names actually granted, CDI edits)."""
    if gpus != "all" and len(gpus) == 0:
        return [], {}
    if nv is None:
        if shutil.which("nvidia-smi") is not None:
            log("WARNING: {}: no NVIDIA CDI source (nvidia-ctk), no GPU given".format(user.name))
        return [], {}
    nv_devices = {d["name"]: d.get("containerEdits", {}) for d in nv.get("devices", [])}
    if gpus == "all":
        names = sort_gpus(n for n in nv_devices if n.isdigit())
        selected = [nv_devices["all"]] if "all" in nv_devices else [nv_devices[n] for n in names]
    else:
        names, selected = [], []
        for name in gpus:
            if name in nv_devices:
                names.append(name)
                selected.append(nv_devices[name])
            else:
                log("WARNING: {}: GPU {!r} not found on this host, skipped".format(user.name, name))
    if not selected:
        # no GPU: no device nodes and no driver mounts either
        return [], {}
    # common edits go inside each device on purpose: top-level edits of the
    # spec would also be applied to no-GPU users
    return names, merge_edits([nv.get("containerEdits", {})] + selected)


USERNS_HOOK = "/etc/code-server-hub/util/cdi_userns_hook.py"


def userns_hooks_needed():
    """rootful podman with --uidmap: createContainer hooks run as the
    container's unprivileged root and can't read the OCI bundle"""
    if engine_util.get_engine() != "podman":
        return False
    import podman_idmap
    return podman_idmap.enabled()


def mapped_gids(user):
    """The host groups the user's container maps: with podman and idmap, the user's
    groups inside the passthrough ranges (podman_idmap.py, refreshed at every start by
    util/podman_idmap_hook.py). Joining or leaving any other group changes nothing
    inside the container, so it must not restart it; without idmap that is every group."""
    if engine_util.get_engine() != "podman":
        return []
    import podman_idmap
    if not podman_idmap.enabled():
        return []
    return sorted({g for g in map(int, user.gids) if podman_idmap.is_passthrough(g)})


def wrap_hooks_for_userns(edits):
    """Run createContainer hooks (nvidia-cdi-hook) through util/cdi_userns_hook.py
    as createRuntime hooks, see that file."""
    hooks = edits.get("hooks")
    if not hooks:
        return edits
    wrapped = []
    for h in hooks:
        if h.get("hookName") == "createContainer":
            h = dict(h, hookName="createRuntime", path=USERNS_HOOK,
                     args=["cdi_userns_hook", h["path"]] + list(h.get("args", [])[1:]))
        wrapped.append(h)
    return dict(edits, hooks=wrapped)


def fill_device_nodes(edits):
    """nvidia-ctk device nodes carry no fileMode/uid/gid, and podman passes
    none on to the runtime. With --uidmap crun has to create the nodes itself
    and makes them mode 0000: only container root could open the GPUs
    ("Failed to initialize NVML: Insufficient Permissions" for the user).
    Copy them from the host node, like `docker --device` does."""
    nodes = edits.get("deviceNodes")
    if not nodes:
        return edits
    filled = []
    for node in nodes:
        node = dict(node)
        try:
            st = os.stat(node.get("hostPath") or node["path"])
        except OSError:
            st = None  # not there yet (module not loaded): the runtime fails as before
        if st is not None and (stat.S_ISCHR(st.st_mode) or stat.S_ISBLK(st.st_mode)):
            node.setdefault("fileMode", stat.S_IMODE(st.st_mode))
            node.setdefault("uid", st.st_uid)
            node.setdefault("gid", st.st_gid)
        filled.append(node)
    return dict(edits, deviceNodes=filled)


def build_device(user, nv):
    """Evaluate the user's policy -> (CDI edits, allocation). Raises on policy errors."""
    gpu_names, edits = gpu_selection(user, user_policy.get_gpus(user), nv)
    mounts = user_policy.get_mounts(user)
    mount_edits = [{"hostPath": src, "containerPath": dst, "options": MOUNT_OPTIONS[mode]}
                   for src, dst, mode in mounts]
    # The groups the container maps take effect only when it starts: a change restarts
    # it like a change of GPUs (restart_policy() decides).
    alloc = {"gpus": gpu_names, "mounts": [list(m) for m in mounts],
             "gids": mapped_gids(user)}
    edits = merge_edits([edits, {"mounts": mount_edits}, {"env": [VOID_ENV]}])
    edits = fill_device_nodes(edits)
    if userns_hooks_needed():
        edits = wrap_hooks_for_userns(edits)
    return edits, alloc


def _read_json(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def read_spec_devices():
    spec = _read_json(SPEC_PATH, {})
    return {d["name"]: d.get("containerEdits", {}) for d in spec.get("devices", [])}


def read_state():
    return _read_json(STATE_PATH, {})


def write_json_atomic(path, data, mode):
    # the tmp name must not end in .json/.yaml, or engines may load it half written
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".code-server-hub.", suffix=".tmp", dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(data, f, indent=2)
            f.write("\n")
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def write_spec(devices, nv):
    if not devices:
        # nobody yet: no file rather than a spec without devices
        if os.path.exists(SPEC_PATH):
            os.unlink(SPEC_PATH)
        return
    write_json_atomic(SPEC_PATH, {
        # mounts / deviceNodes / env / hooks are all CDI 0.3.0 features, take
        # the nvidia-ctk version when higher so its edits stay valid
        "cdiVersion": max((nv or {}).get("cdiVersion", "0.5.0"), "0.5.0",
                          key=lambda v: tuple(int(x) for x in v.split("."))),
        "kind": CDI_KIND,
        "devices": [{"name": u, "containerEdits": devices[u]} for u in sorted(devices)],
    }, 0o644)


class _Lock:
    def __enter__(self):
        self.f = open(LOCK_PATH, "w")
        fcntl.flock(self.f, fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc):
        self.f.close()


def generate(only=None, refresh=False, login=False):
    """Re-evaluate policies and rewrite the spec.

    only: usernames to re-evaluate; None = every user already in the spec.
    Without login, users not in the spec yet (no container) are ignored and
    a failing policy keeps the user's previous entry. With login
    (create_docker.py) the users are added and policy errors are raised: a
    container must not start with a policy that could not be evaluated.

    Policies (which may query remote services) are evaluated without holding
    the lock; the results are merged into the current spec under the lock.
    Returns {user: (old_alloc, new_alloc)} for the evaluated users;
    new_alloc None = user removed (account gone)."""
    nv = load_nvidia_src(refresh)
    with _Lock():
        known = set(read_spec_devices())
    if login:
        targets = set(only)
    else:
        targets = known if only is None else set(only) & known
    evaluated = {}
    for name in sorted(targets):
        if not USERNAME_RE.fullmatch(name):
            log("WARNING: invalid username {!r} skipped".format(name))
            continue
        try:
            user = user_policy.get_user(name)
        except KeyError:
            log("WARNING: user {} no longer exists, removed from the spec".format(name))
            evaluated[name] = None
            continue
        try:
            evaluated[name] = build_device(user, nv)
        except Exception as e:
            if login:
                raise
            log("ERROR: {}: policy evaluation failed, keeping previous allocation: {!r}".format(name, e))
    with _Lock():
        devices, state = read_spec_devices(), read_state()
        result = {}
        for name, val in evaluated.items():
            old = state.get(name)
            if val is None:
                devices.pop(name, None)
                state.pop(name, None)
                result[name] = (old, None)
            else:
                devices[name], state[name] = val
                result[name] = (old, val[1])
        write_spec(devices, nv)
        write_json_atomic(STATE_PATH, state, 0o600)
    return result


def ensure_user(username):
    """Re-evaluate username's policy into the spec. Returns False when the
    engine can't use CDI (the caller falls back to static args); raises on
    policy errors."""
    if not engine_util.cdi_enabled():
        return False
    result = generate(only=[username], login=True)
    return result.get(username, (None, None))[1] is not None


# ---------------------------------------------------------------- changes

def make_change(username, base, new):
    """What `new` takes away from / adds to `base` (the allocation the
    running container has). Passed to restart_policy()."""
    base = base or {}
    bg, ng = set(base.get("gpus", [])), set(new.get("gpus", []))
    bm = {tuple(m) for m in base.get("mounts", [])}
    nm = {tuple(m) for m in new.get("mounts", [])}
    # an allocation from before the groups were tracked has none: nothing changed there
    ngid = set(new.get("gids", []))
    bgid = set(base["gids"]) if "gids" in base else ngid
    return SimpleNamespace(
        user=username, first=not base,
        old_gpus=sort_gpus(bg), new_gpus=sort_gpus(ng),
        removed=sort_gpus(bg - ng), added=sort_gpus(ng - bg),
        old_mounts=sorted(bm), new_mounts=sorted(nm),
        mounts_removed=sorted(bm - nm), mounts_added=sorted(nm - bm),
        gids_removed=sorted(bgid - ngid), gids_added=sorted(ngid - bgid))


def describe_gpus(gpus):
    return "GPU " + ",".join(gpus) if gpus else "no GPU"


def describe_group(gid):
    try:
        return grp.getgrgid(gid).gr_name
    except KeyError:
        return str(gid)


def describe_mount(m):
    src, dst, mode = m
    return "{}:{}".format(src if src == dst else src + "->" + dst, mode)


def describe_change(ch):
    if ch.first:
        return "new: {}, {}".format(describe_gpus(ch.new_gpus),
                                    " ".join(map(describe_mount, ch.new_mounts)) or "no mounts")
    parts = []
    if ch.removed or ch.added:
        parts.append("{} -> {}".format(describe_gpus(ch.old_gpus), describe_gpus(ch.new_gpus)))
    parts += ["-" + describe_mount(m) for m in ch.mounts_removed]
    parts += ["+" + describe_mount(m) for m in ch.mounts_added]
    parts += ["-group " + describe_group(g) for g in ch.gids_removed]
    parts += ["+group " + describe_group(g) for g in ch.gids_added]
    return ", ".join(parts) or "driver / device edits changed"


# ---------------------------------------------------------------- containers

def container_state(username):
    """None if no container, else (uses_cdi_label, running, started_at epoch)."""
    fmt = '{{index .Config.Labels "' + CONTAINER_LABEL + '"}}|{{.State.Running}}|{{.State.StartedAt}}'
    r = subprocess.run(engine_util.engine_cmd() + ["inspect", "-f", fmt, "docker-" + username],
                       stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    if r.returncode != 0:
        return None
    label, running, started = (r.stdout.strip().split("|") + ["", ""])[:3]
    return label == "user", running == "true", parse_time(started)


def parse_time(value):
    # docker: 2026-12-13T21:45:36.105369666Z, podman: ...+08:00 (or a space form)
    m = re.match(r"(\d{4}-\d\d-\d\d)[T ](\d\d:\d\d:\d\d)(?:\.(\d+))?\s*(Z|[+-]\d\d:?\d\d)?", value or "")
    if not m:
        return 0.0
    tz = (m.group(4) or "Z").replace("Z", "+00:00")
    if ":" not in tz:
        tz = tz[:3] + ":" + tz[3:]
    frac = (m.group(3) or "0")[:6].ljust(6, "0")
    try:
        return datetime.datetime.fromisoformat("{}T{}.{}{}".format(m.group(1), m.group(2), frac, tz)).timestamp()
    except ValueError:
        return 0.0


ENVSFILE = "/etc/code-server-hub/ENVSFILE"


def refresh_envs_groups(username):
    # The container builds its /etc/group from USERGROUPS in its ENVSFILE at every start
    # (Dockerfile rcS), but only create_docker.py, at a hub login, writes that file. A restart
    # from here would bring back the groups of the last login, so the file follows the user's
    # groups now first. Written in place: it is a single-file bind mount.
    try:
        out = subprocess.run(engine_util.engine_cmd() + ["inspect", "docker-" + username, "--format", "{{json .Mounts}}"],
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, universal_newlines=True, check=True).stdout
        path = next((m.get("Source") for m in json.loads(out) or [] if m.get("Destination") == ENVSFILE), None)
        if not path:
            return False
        pw = pwd.getpwnam(username)
        gids = [pw.pw_gid] + [g for g in os.getgrouplist(username, pw.pw_gid) if g != pw.pw_gid]
        names = []
        for g in gids:
            try:
                names.append(grp.getgrgid(g).gr_name)
            except KeyError:
                names.append(str(g))
        line = "USERGROUPS=" + shlex.quote(" ".join("{}:{}".format(g, n) for g, n in zip(gids, names))) + "\n"
        with open(path, "r+") as f:
            lines = f.readlines()
            kept = [l for l in lines if not l.startswith("USERGROUPS=")]
            at = next((i for i, l in enumerate(lines) if l.startswith("USERGROUPS=")), len(kept))
            kept.insert(at, line)
            if kept == lines:
                return True
            f.seek(0)
            f.write("".join(kept))
            f.truncate()
        return True
    except (OSError, KeyError, ValueError, subprocess.CalledProcessError) as e:
        print("{}: could not refresh the groups in its ENVSFILE: {!r}".format(username, e), file=sys.stderr)
        return False


def restart_container(username):
    # close_docker.sh = stop + docker specific cleanup if stop hangs
    subprocess.call(["/etc/code-server-hub/util/close_docker.sh", username])
    refresh_envs_groups(username)
    return subprocess.call(engine_util.engine_cmd() + ["start", "docker-" + username]) == 0


def cmd_apply(users, refresh, restart):
    results = generate(only=users, refresh=refresh)
    for u in users or []:
        if u not in results:
            print("{}: not in the spec (no container started through the hub yet), nothing to do".format(u))
    rc = 0
    changed = False
    for u, (old, new) in sorted(results.items()):
        if new is None:
            print("{}: account removed, dropped from the spec".format(u))
            changed = True
            continue
        if old == new:
            continue
        changed = True
        ch = make_change(u, old, new)
        print("{}: {}".format(u, describe_change(ch)))
        state = container_state(u)
        if state is None:
            continue
        uses_cdi, running, _ = state
        if not uses_cdi:
            print("  container docker-{} was created before per-user CDI and keeps its old GPUs/mounts;"
                  " recreate it once (util/delete_docker.py) to make it follow the policy".format(u))
            continue
        if not running:
            print("  container is stopped, takes effect at next start")
            continue
        try:
            decision = user_policy.restart_policy(ch)
        except Exception as e:
            print("  ERROR: restart_policy failed, not restarting: {!r}".format(e))
            rc = 1
            continue
        if decision is None:
            print("  takes effect at the next container start (restart_policy: no restart)")
        elif not restart:
            print("  restart_policy asks for a restart, skipped (--no-restart)")
        else:
            if decision > 0:
                print("  restart_policy asks for {:.0f}s grace: grace periods are handled by"
                      " cshub-policy-watch, restarting now".format(decision))
            print("  restarting docker-{}".format(u))
            if not restart_container(u):
                print("  ERROR: failed to start docker-{}".format(u))
                rc = 1
    if not changed:
        print("nothing changed")
    return rc


def cmd_show():
    devices, state = read_spec_devices(), read_state()
    for u in sorted(devices):
        st = container_state(u)
        if st is None:
            note = "no container"
        else:
            note = ("cdi" if st[0] else "legacy, fixed at creation") + (", running" if st[1] else ", stopped")
        alloc = state.get(u, {})
        print("{}  [{}]".format(u, note))
        print("    {}".format(describe_gpus(alloc.get("gpus", []))))
        for m in alloc.get("mounts", []):
            print("    " + describe_mount(m))
    return 0


def main(argv):
    if os.geteuid() != 0:
        log("must run as root")
        return 1
    usage = "usage: user_cdi.py apply [--user NAME ...] [--refresh] [--no-restart] | generate [--refresh] | show"
    if not argv or argv[0] not in ("apply", "generate", "show"):
        log(usage)
        return 2
    cmd, rest = argv[0], argv[1:]
    users, flags = [], set()
    while rest:
        a = rest.pop(0)
        if a == "--user" and cmd == "apply" and rest:
            users.append(rest.pop(0))
        else:
            flags.add(a)
    allowed = {"apply": {"--refresh", "--no-restart"}, "generate": {"--refresh"}, "show": set()}[cmd]
    if flags - allowed:
        log("unknown option: " + " ".join(sorted(flags - allowed)) + "\n" + usage)
        return 2
    if cmd == "show":
        return cmd_show()
    if cmd == "generate":
        generate(refresh="--refresh" in flags)
        return 0
    return cmd_apply(users or None, "--refresh" in flags, "--no-restart" not in flags)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
