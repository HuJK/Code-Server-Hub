# Which GPUs a user's container gets.
# Copy to /etc/code-server-hub/conf_gpu.py (owned by root, not group/world
# writable: it runs as root) and edit. Without it every user gets all GPUs,
# or what the legacy util/gpuuser.json says.
#
# get_gpus(user) is called every time the user's container is started and on
# `util/user_cdi.py apply`. After editing this file run
#     sudo python3 /etc/code-server-hub/util/user_cdi.py apply
# to restart the running containers whose GPUs changed.
#
# user: .name .uid .gid .gids (all group ids) .groups (all group names) .home
# return "all", or a list of GPU indices / UUIDs ([] = no GPU)
# raise an exception to refuse: the container won't start, and `apply`
# keeps the previous allocation


def get_gpus(user):
    if user.name == "hujk":
        return "all"
    if "cpuonly" in user.groups:
        return []
    return [0, 1, 2, 3, 5, 6, 7]


# Example: ask an external scheduler, give no GPU while it is unreachable
#
# import json, urllib.parse, urllib.request
#
# def get_gpus(user):
#     url = "https://scheduler.example/api/gpus?user=" + urllib.parse.quote(user.name)
#     try:
#         with urllib.request.urlopen(url, timeout=3) as r:
#             return json.load(r)["gpus"]
#     except Exception:
#         return []
