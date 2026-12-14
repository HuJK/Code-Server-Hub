#!/usr/bin/python3 -I
# OCI hook wrapper for CDI hooks (nvidia-cdi-hook) under rootful podman with
# --uidmap (util/podman_idmap.py).
#
# CDI specs declare their hooks as createContainer hooks. crun runs those
# inside the container's user namespace, as the container's root, which maps
# to an unprivileged host uid: it can't read the bundle's config.json (0600,
# host root) and every nvidia-cdi-hook call fails, so no GPU container starts.
#
# util/user_cdi.py rewrites them into createRuntime hooks that call this
# script, which runs as host root in the runtime namespace. It only reads the
# OCI state and writes a minimal spec ({"root": {"path": ...}}) to a
# world-readable temp bundle; the real hook then runs inside the container's
# user + mount namespaces (nsenter), with the container root's privileges,
# exactly like an unwrapped createContainer hook would without a userns.
#
# usage (as an OCI hook): cdi_userns_hook.py REAL_HOOK_PATH SUBCOMMAND [ARGS...]
import json
import os
import shutil
import subprocess
import sys
import syslog
import tempfile

TMP_ROOT = "/run/code-server-hub-cdi-hook"
NSENTER = "/usr/bin/nsenter"


def fail(msg):
    syslog.openlog("cshub-cdi-hook")
    syslog.syslog(syslog.LOG_ERR, msg)
    sys.stderr.write("cshub-cdi-hook: " + msg + "\n")
    sys.exit(1)


def container_root(state):
    # crun passes the rootfs mount point of the container's mount namespace
    root = state.get("root")
    if root:
        return root
    with open(os.path.join(state["bundle"], "config.json")) as f:
        path = json.load(f)["root"]["path"]
    return path if os.path.isabs(path) else os.path.join(state["bundle"], path)


def main():
    if len(sys.argv) < 3 or not os.path.isabs(sys.argv[1]):
        fail("usage: cdi_userns_hook.py /path/to/real-hook SUBCOMMAND [ARGS...]")
    real, args = sys.argv[1], sys.argv[2:]
    try:
        state = json.loads(sys.stdin.buffer.read())
        pid = int(state["pid"])
        root = container_root(state)
    except Exception as e:
        fail("bad OCI state: %r" % (e,))

    os.makedirs(TMP_ROOT, mode=0o755, exist_ok=True)
    bundle = tempfile.mkdtemp(dir=TMP_ROOT)
    try:
        os.chmod(bundle, 0o755)
        spec_path = os.path.join(bundle, "config.json")
        with open(spec_path, "w") as f:
            json.dump({"ociVersion": "1.0.0", "root": {"path": root}}, f)
        os.chmod(spec_path, 0o644)
        state["bundle"] = bundle
        cmd = [NSENTER, "-t", str(pid), "-U", "-m", "--", real] + args
        try:
            r = subprocess.run(cmd, input=json.dumps(state).encode(),
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=120)
        except subprocess.TimeoutExpired:
            fail("%s %s: timed out" % (real, args[0]))
        if r.returncode != 0:
            out = r.stdout.decode("utf8", "replace").strip().splitlines()
            fail("%s %s: exit %d: %s" % (real, args[0], r.returncode, " | ".join(out[-5:])))
    finally:
        shutil.rmtree(bundle, ignore_errors=True)


if __name__ == "__main__":
    main()
