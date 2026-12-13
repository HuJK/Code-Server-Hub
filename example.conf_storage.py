# Which host directories are mounted into a user's container.
# Copy to /etc/code-server-hub/conf_storage.py (owned by root, not
# group/world writable: it runs as root) and edit. Without it the default
# below is used, modified by the legacy util/storageuser.json if present.
#
# get_mounts(user) is called every time the user's container is started and
# on `util/user_cdi.py apply`. After editing this file run
#     sudo python3 /etc/code-server-hub/util/user_cdi.py apply
# to restart the running containers whose mounts changed.
#
# user: .name .uid .gid .gids (all group ids) .groups (all group names) .home
# return {"rw": [...], "ro": [...], "rro": [...]}, each entry is
#   "/path"                         same path inside the container
#   ("/host/path", "/container/path")
# rw:  read-write
# ro:  read-only, sub-mounts keep their own mode (/data ro but /data/local rw)
# rro: recursively read-only
# Missing host paths are skipped with a warning. /etc/localtime, the sock
# folder and the envs file are always mounted by create_docker.py.
# raise an exception to refuse: the container won't start, and `apply`
# keeps the previous mounts


def get_mounts(user):
    mounts = {
        "rw": ["/data/local", user.home],
        "ro": ["/data"],
        "rro": [],
    }
    if user.name == "bob":
        mounts["rw"] = ["/data/local", ("/special-home/bob", "/home/bob")]
    if "course" in user.groups:
        mounts["ro"].append("/shared/course-data")
    return mounts
