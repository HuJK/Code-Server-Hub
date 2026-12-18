# The pam_limits part of a login session, for single-user servers.
#
# jupyterhub_config.py does not open PAM sessions: JupyterHub opens them in
# the hub process itself, so pam_systemd moved the hub into the first
# user's session scope and pam_limits set that user's limits on the hub
# (inherited by every later server). Instead this reads
# /etc/security/limits.conf and limits.d/*.conf like pam_limits does, and
# the spawner applies the result in the child before it drops to the user.
#
# Supported: domains user, @group, * (and %group as @group); types soft,
# hard, -; the resource items below. Entries for the user win over group
# entries, which win over *; among equal ones the later line wins.
import os
import grp
import glob
import resource

LIMITS_FILES = ["/etc/security/limits.conf"] + sorted(glob.glob("/etc/security/limits.d/*.conf"))

# item -> (RLIMIT_ name, multiplier to the unit setrlimit wants); items whose
# resource this python doesn't know (RLIMIT_LOCKS) are ignored
_ITEMS = {
    "core": ("CORE", 1024), "data": ("DATA", 1024), "fsize": ("FSIZE", 1024),
    "memlock": ("MEMLOCK", 1024), "nofile": ("NOFILE", 1), "rss": ("RSS", 1024),
    "stack": ("STACK", 1024), "cpu": ("CPU", 60), "nproc": ("NPROC", 1),
    "as": ("AS", 1024), "locks": ("LOCKS", 1), "sigpending": ("SIGPENDING", 1),
    "msgqueue": ("MSGQUEUE", 1), "nice": ("NICE", 1), "rtprio": ("RTPRIO", 1),
}
ITEMS = {item: (getattr(resource, "RLIMIT_" + name), mult)
         for item, (name, mult) in _ITEMS.items() if hasattr(resource, "RLIMIT_" + name)}


def _value(text, mult):
    if text in ("unlimited", "infinity", "-1"):
        return resource.RLIM_INFINITY
    return int(text) * mult


def limits_for(username, gids):
    """[(resource, soft or None, hard or None)] for the user."""
    groups = set()
    for g in gids:
        try:
            groups.add(grp.getgrgid(g).gr_name)
        except KeyError:
            pass
    best = {}  # (item, kind) -> (priority, value)
    for path in LIMITS_FILES:
        try:
            lines = open(path).read().splitlines()
        except OSError:
            continue
        for line in lines:
            fields = line.split("#", 1)[0].split()
            if len(fields) != 4:
                continue
            domain, kind, item, value = fields
            if item not in ITEMS or kind not in ("soft", "hard", "-"):
                continue
            if domain == username:
                prio = 3
            elif domain[:1] in "@%" and domain[1:] in groups:
                prio = 2
            elif domain == "*":
                prio = 1
            else:
                continue
            try:
                val = _value(value, ITEMS[item][1])
            except ValueError:
                continue
            for k in (("soft", "hard") if kind == "-" else (kind,)):
                if prio >= best.get((item, k), (0, None))[0]:
                    best[(item, k)] = (prio, val)
    result = []
    for item in sorted({i for i, _ in best}):
        soft = best.get((item, "soft"), (0, None))[1]
        hard = best.get((item, "hard"), (0, None))[1]
        result.append((ITEMS[item][0], soft, hard))
    return result


def apply(limits):
    """Run in the child, while still root."""
    for res, soft, hard in limits:
        cur_soft, cur_hard = resource.getrlimit(res)
        if hard is None:
            hard = cur_hard
        if soft is None:
            soft = cur_soft
        if hard != resource.RLIM_INFINITY and (soft == resource.RLIM_INFINITY or soft > hard):
            soft = hard
        try:
            resource.setrlimit(res, (soft, hard))
        except (ValueError, OSError) as e:
            os.write(2, "pam_limits: {} {}/{}: {}\n".format(res, soft, hard, e).encode())
