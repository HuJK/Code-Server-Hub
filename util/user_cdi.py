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
# create_docker.py re-evaluates the policy of the user on every start. For
# other changes (or containers started outside create_docker.py), as root:
#   user_cdi.py apply [--refresh] [--no-restart]
#       re-evaluate every user, restart the running containers that changed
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
import shutil
import tempfile
import subprocess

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


def gpu_edits(user, gpus, nv):
    if gpus != "all" and len(gpus) == 0:
        return {}
    if nv is None:
        if shutil.which("nvidia-smi") is not None:
            log("WARNING: {}: no NVIDIA CDI source (nvidia-ctk), no GPU given".format(user.name))
        return {}
    nv_devices = {d["name"]: d.get("containerEdits", {}) for d in nv.get("devices", [])}
    selected = []
    for name in (["all"] if gpus == "all" else gpus):
        if name in nv_devices:
            selected.append(nv_devices[name])
        else:
            log("WARNING: {}: GPU {!r} not found on this host, skipped".format(user.name, name))
    if not selected:
        # no GPU: no device nodes and no driver mounts either
        return {}
    # common edits go inside each device on purpose: top-level edits of the
    # spec would also be applied to no-GPU users
    return merge_edits([nv.get("containerEdits", {})] + selected)


def build_device(user, nv):
    """Evaluate the user's policy. Raises on policy errors."""
    gpus = user_policy.get_gpus(user)
    mounts = [{"hostPath": src, "containerPath": dst, "options": MOUNT_OPTIONS[mode]}
              for src, dst, mode in user_policy.get_mounts(user)]
    return merge_edits([gpu_edits(user, gpus, nv), {"mounts": mounts}, {"env": [VOID_ENV]}])


def read_spec_devices():
    try:
        with open(SPEC_PATH) as f:
            spec = json.load(f)
    except (OSError, ValueError):
        return {}
    return {d["name"]: d.get("containerEdits", {}) for d in spec.get("devices", [])}


def write_spec(devices, nv):
    spec = {
        # mounts / deviceNodes / env / hooks are all CDI 0.3.0 features, take
        # the nvidia-ctk version when higher so its edits stay valid
        "cdiVersion": max((nv or {}).get("cdiVersion", "0.5.0"), "0.5.0",
                          key=lambda v: tuple(int(x) for x in v.split("."))),
        "kind": CDI_KIND,
        "devices": [{"name": u, "containerEdits": devices[u]} for u in sorted(devices)],
    }
    if not devices:
        # nobody yet: no file rather than a spec without devices
        if os.path.exists(SPEC_PATH):
            os.unlink(SPEC_PATH)
        return
    os.makedirs(os.path.dirname(SPEC_PATH), exist_ok=True)
    # the tmp name must not end in .json/.yaml, or engines may load it half written
    fd, tmp = tempfile.mkstemp(prefix=".code-server-hub.", suffix=".tmp", dir=os.path.dirname(SPEC_PATH))
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(spec, f, indent=2)
            f.write("\n")
        os.chmod(tmp, 0o644)
        os.replace(tmp, SPEC_PATH)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def generate(only=None, refresh=False):
    """Re-evaluate the policy of `only` (a list of usernames; None = every
    user already in the spec) and rewrite the spec.

    A policy error of a user listed in `only` is raised (create_docker.py
    must not start a container with a policy it could not evaluate). When
    re-evaluating everyone, a failing user keeps the previous entry.
    Returns (old_devices, new_devices)."""
    with open(LOCK_PATH, "w") as lockf:
        fcntl.flock(lockf, fcntl.LOCK_EX)
        nv = load_nvidia_src(refresh)
        old = read_spec_devices()
        targets = set(old) if only is None else set(only)
        new = {u: e for u, e in old.items() if u not in targets}
        for name in sorted(targets):
            if not USERNAME_RE.fullmatch(name):
                log("WARNING: invalid username {!r} skipped".format(name))
                continue
            try:
                user = user_policy.get_user(name)
            except KeyError:
                log("WARNING: user {} no longer exists, removed from the spec".format(name))
                continue
            try:
                new[name] = build_device(user, nv)
            except Exception as e:
                if only is not None:
                    raise
                log("ERROR: {}: policy evaluation failed, keeping previous allocation: {!r}".format(name, e))
                if name in old:
                    new[name] = old[name]
        write_spec(new, nv)
        return old, new


def ensure_user(username):
    """Re-evaluate username's policy into the spec. Returns False when the
    engine can't use CDI (the caller falls back to static args); raises on
    policy errors."""
    if not engine_util.cdi_enabled():
        return False
    _, new = generate(only=[username])
    return username in new


# ---------------------------------------------------------------- containers

def container_state(username):
    """None if no container, else (uses_cdi_label, running)."""
    fmt = '{{index .Config.Labels "' + CONTAINER_LABEL + '"}}|{{.State.Running}}'
    r = subprocess.run(engine_util.engine_cmd() + ["inspect", "-f", fmt, "docker-" + username],
                       stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    if r.returncode != 0:
        return None
    label, _, running = r.stdout.strip().partition("|")
    return label == "user", running == "true"


def restart_container(username):
    # close_docker.sh = stop + docker specific cleanup if stop hangs
    subprocess.call(["/etc/code-server-hub/util/close_docker.sh", username])
    return subprocess.call(engine_util.engine_cmd() + ["start", "docker-" + username]) == 0


def describe_gpus(edits):
    nodes = [n["path"] for n in edits.get("deviceNodes", [])
             if re.fullmatch(r"/dev/nvidia\d+", n["path"])]
    if not edits.get("deviceNodes"):
        return "no GPU"
    if not nodes:
        return "MIG / other devices"
    return "GPU " + ",".join(sorted((p[len("/dev/nvidia"):] for p in nodes), key=int))


def describe_mounts(edits):
    out = []
    for m in edits.get("mounts", []):
        mode = next((k for k, v in MOUNT_OPTIONS.items() if v == m.get("options")), None)
        if mode is None:
            continue  # driver mounts injected by nvidia-ctk
        src, dst = m["hostPath"], m["containerPath"]
        out.append("{}:{}".format(src if src == dst else src + "->" + dst, mode))
    return out


def describe_changes(old, new):
    if old is None:
        return "new: {}, {}".format(describe_gpus(new), " ".join(describe_mounts(new)) or "no mounts")
    parts = []
    if describe_gpus(old) != describe_gpus(new):
        parts.append("{} -> {}".format(describe_gpus(old), describe_gpus(new)))
    om, nm = describe_mounts(old), describe_mounts(new)
    parts += ["-" + m for m in om if m not in nm] + ["+" + m for m in nm if m not in om]
    return ", ".join(parts) or "driver / device edits changed"


def cmd_apply(refresh, restart):
    old, new = generate(refresh=refresh)
    changed = sorted(u for u in new if old.get(u) != new[u])
    if not changed:
        print("nothing changed")
        return 0
    rc = 0
    for u in changed:
        print("{}: {}".format(u, describe_changes(old.get(u), new[u])))
        state = container_state(u)
        if state is None:
            continue
        uses_cdi, running = state
        if not uses_cdi:
            print("  container docker-{} was created before per-user CDI and keeps its old GPUs/mounts;"
                  " recreate it once (util/delete_docker.py) to make it follow the policy".format(u))
        elif not running:
            print("  container is stopped, takes effect at next start")
        elif not restart:
            print("  running, takes effect at next restart (--no-restart given)")
        else:
            print("  restarting docker-{}".format(u))
            if not restart_container(u):
                print("  ERROR: failed to start docker-{}".format(u))
                rc = 1
    return rc


def cmd_show():
    devices = read_spec_devices()
    for u in sorted(devices):
        state = container_state(u)
        if state is None:
            note = "no container"
        else:
            note = ("cdi" if state[0] else "legacy, fixed at creation") + (", running" if state[1] else ", stopped")
        print("{}  [{}]".format(u, note))
        print("    {}".format(describe_gpus(devices[u])))
        for m in describe_mounts(devices[u]):
            print("    " + m)
    return 0


def main(argv):
    if os.geteuid() != 0:
        log("must run as root")
        return 1
    usage = "usage: user_cdi.py apply [--refresh] [--no-restart] | generate [--refresh] | show"
    if not argv or argv[0] not in ("apply", "generate", "show"):
        log(usage)
        return 2
    cmd, flags = argv[0], set(argv[1:])
    allowed = {"apply": {"--refresh", "--no-restart"}, "generate": {"--refresh"}, "show": set()}[cmd]
    if flags - allowed:
        log("unknown option: " + " ".join(sorted(flags - allowed)) + "\n" + usage)
        return 2
    if cmd == "show":
        return cmd_show()
    if cmd == "generate":
        generate(refresh="--refresh" in flags)
        return 0
    return cmd_apply("--refresh" in flags, "--no-restart" not in flags)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
