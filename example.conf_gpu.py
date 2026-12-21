# Which GPUs a user's container gets, and what happens when that changes.
# Copy to /etc/code-server-hub/conf_gpu.py (owned by root, not group/world
# writable: it runs as root) and edit. Without it every user gets all GPUs,
# or what the legacy util/gpuuser.json says.
#
# user: .name .uid .gid .gids (all group ids) .groups (all group names) .home
#       .hostname, .mirror_gpus (last value pushed by watch_gpus, None if never)
#
# get_gpus(user)        required. Called every time the user's container is
#                       started, by `util/user_cdi.py apply` and by the
#                       cshub-policy-watch service (on pushes + every 10 min).
#                       Return "all", or a list of GPU indices / UUIDs ([] = no GPU).
#                       Raise to refuse: the container won't start, and the
#                       service keeps the previous allocation.
# watch_gpus(hub)       optional. Run by cshub-policy-watch to get changes
#                       pushed: call hub.snapshot({user: gpus, ...}, version)
#                       and hub.update(user, gpus, version). Return soon after
#                       hub.stopping is set (conf changed); it is restarted
#                       with backoff when it returns or raises.
# restart_policy(change) optional. change: .user .old_gpus .new_gpus .removed
#                       .added .mounts_removed .mounts_added .gids_removed
#                       .gids_added. Return None (keep running, applies at next
#                       start), 0 (restart now) or seconds of grace. Default:
#                       restart now when GPUs, mounts or groups were taken
#                       away, don't restart for additions.
# notify_user(name, text) optional. Default: log only.
#
# The example below talks to an account system over HTTP long-poll (stdlib
# only, see README "GPU allocation push"). Use https: allocations from this
# server are trusted, a spoofed server could hand out GPUs.

import json
import socket
import urllib.parse
import urllib.request

ACCOUNT_API = "https://accounts.example.org/api"
HOSTNAME = socket.gethostname()


def _get(timeout, **params):
    params["host"] = HOSTNAME
    url = ACCOUNT_API + "/gpus?" + urllib.parse.urlencode(params)
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.load(r)


def get_gpus(user):
    if user.mirror_gpus is not None:
        return user.mirror_gpus             # kept up to date by watch_gpus
    try:
        return _get(5, user=user.name)["gpus"]
    except Exception:
        return []                           # unknown to the mirror and API down: no GPU


def watch_gpus(hub):
    version = hub.version                   # resume from the last version seen
    while not hub.stopping.is_set():
        params = {"wait": 50}
        if version is not None:
            params["since"] = version
        r = _get(70, **params)              # server answers at once or holds up to 50 s
        if "users" in r:                    # full snapshot
            hub.snapshot(r["users"], r["version"])
        else:
            for name, gpus in r.get("changes", {}).items():
                hub.update(name, gpus, r["version"])
        version = r["version"]


# def restart_policy(change):
#     if change.gids_removed:
#         return 0                          # out of a group: right away
#     if change.removed or change.mounts_removed:
#         return 300                        # 5 minutes to save a checkpoint
#     return None                           # or: return 0 if change.added else None


# def notify_user(name, text):
#     import subprocess
#     subprocess.run(["docker", "exec", "docker-" + name, "wall", text], timeout=10)


# Without an account system:
#
# def get_gpus(user):
#     if user.name == "hujk":
#         return "all"
#     if "cpuonly" in user.groups:
#         return []
#     return [0, 1, 2, 3, 5, 6, 7]
