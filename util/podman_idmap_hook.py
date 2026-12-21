#!/usr/bin/python3
# podman precreate hook (installed as /etc/containers/oci/hooks.d/50-code-server-hub-idmap.json):
# refresh a user container's gid map from the user's current host groups at
# every container start.
#
# --uidmap/--gidmap are fixed when the container is created (see
# util/podman_idmap.py), so without this a group the user joins later is not
# identity mapped (its files show up as nogroup), and a group the user leaves
# stays mapped: container root could still setgid() into it and reach that
# group's files on shared mounts like /data until the container is recreated.
#
# podman hands precreate hooks the OCI runtime config on stdin and runs the
# container with whatever config they print on stdout. A container is only
# touched when it looks exactly like one create_docker.py made: hostname
# docker-<user> and a uid map equal to the one podman_idmap builds for that
# user. Anything else is passed through unchanged. Only linux.gidMappings is
# rewritten: the uid map, container root's host id and so the rootfs stay as
# they are. If the gid map for a matching container cannot be built, the start
# fails rather than keep a stale map.

import json
import os
import pwd
import sys
import syslog

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))

PREFIX = "docker-"

def as_tuples(mappings):
    return [(int(m["containerID"]), int(m["hostID"]), int(m["size"])) for m in mappings]

def as_spec(entries):
    return [{"containerID": c, "hostID": h, "size": n} for c, h, n in entries]

def identity_ids(entries):
    return {i for c, h, n in entries if c == h for i in range(c, c + n)}

def refresh(config):
    """Return the changed config, or None to leave it as it is."""
    linux = config.get("linux") or {}
    uid_mappings = linux.get("uidMappings")
    gid_mappings = linux.get("gidMappings")
    hostname = config.get("hostname") or ""
    if not uid_mappings or not gid_mappings or not hostname.startswith(PREFIX):
        return None
    username = hostname[len(PREFIX):]
    try:
        pw = pwd.getpwnam(username)
    except KeyError:
        return None

    import podman_idmap
    if not podman_idmap.enabled():
        return None
    try:
        expected_uid_map = podman_idmap.uid_map(pw.pw_uid)
    except ValueError:
        return None
    if as_tuples(uid_mappings) != expected_uid_map:
        return None

    # ValueError here (primary gid outside the ranges, too many extents)
    # propagates: create_docker.py refuses the same user too
    new_gid_map = podman_idmap.gid_map(pw.pw_gid, os.getgrouplist(username, pw.pw_gid))
    old_gid_map = as_tuples(gid_mappings)
    if new_gid_map == old_gid_map:
        return None

    old_ids, new_ids = identity_ids(old_gid_map), identity_ids(new_gid_map)
    syslog.openlog("code-server-hub-idmap")
    syslog.syslog(syslog.LOG_NOTICE, "{}: gid map refreshed, added {} removed {}".format(
        hostname, sorted(new_ids - old_ids), sorted(old_ids - new_ids)))
    linux["gidMappings"] = as_spec(new_gid_map)
    return config

def main():
    raw = sys.stdin.buffer.read()
    config = json.loads(raw)
    try:
        new = refresh(config)
    except Exception as e:
        print("code-server-hub idmap hook: {}: {}".format(config.get("hostname"), e), file=sys.stderr)
        return 1
    if new is None:
        sys.stdout.buffer.write(raw)
    else:
        json.dump(new, sys.stdout)
    return 0

if __name__ == "__main__":
    sys.exit(main())
