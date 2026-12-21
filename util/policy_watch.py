#!/usr/bin/python3
# cshub-policy-watch: keeps the per-user CDI spec in line with the account
# system and restarts containers as restart_policy() says.
#
#  * runs conf_gpu.watch_gpus(hub) (optional) in a thread. It pushes the GPU
#    allocations of this host with hub.snapshot() / hub.update(); they are
#    kept in /var/lib/code-server-hub/gpu-mirror.json, where get_gpus() can
#    read them as user.mirror_gpus (also at login, through create_docker.py).
#    The function is restarted with backoff when it raises or returns, and
#    when conf_gpu.py changes (hub.stopping is set: return soon after).
#  * changed users are re-evaluated (debounced), then for each running
#    container restart_policy(change) decides: None = keep running (the
#    change applies at the next start), 0 = restart now, N = restart after N
#    seconds; notify_user() is told. If the allocation is restored before
#    the grace period ends, the restart is cancelled.
#  * every RECONCILE_SECONDS all users are re-evaluated anyway, so missed
#    pushes (and changes of conf_storage.py, or with no watch_gpus at all)
#    still apply.
#  * group membership counts like GPUs: a container maps the groups its user
#    was in when it started (podman_idmap_hook.py; user_cdi.mapped_gids() says
#    which groups count). /etc/group and /etc/passwd
#    are watched; when the account system changes them, everybody in the spec
#    is re-evaluated at once, and restart_policy() sees .gids_removed /
#    .gids_added.
import os
import hashlib
import sys
import json
import time
import socket
import threading
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import user_cdi
import user_policy

DEBOUNCE_SECONDS = 2
RECONCILE_SECONDS = 600
ACCOUNT_FILES = ("/etc/group", "/etc/passwd")
ACCOUNT_POLL_SECONDS = 2
BACKOFF_MAX = 60


def log(*args):
    print(*args, flush=True)


class Hub:
    """Handed to conf_gpu.watch_gpus(hub)."""

    def __init__(self, on_change):
        self.hostname = socket.gethostname()
        self.stopping = threading.Event()
        self._lock = threading.Lock()
        self._on_change = on_change
        mirror = user_policy.read_mirror()
        self.version = mirror.get("version")
        self._users = dict(mirror.get("users") or {})

    def log(self, *args):
        log("[watch_gpus]", *args)

    def _clean(self, name, gpus):
        if not isinstance(name, str) or not user_cdi.USERNAME_RE.fullmatch(name):
            raise ValueError("invalid username {!r}".format(name))
        if gpus is None:
            return None
        return user_policy.normalize_gpus(gpus, "push for {}".format(name))

    def _stale(self, version):
        return (isinstance(version, int) and isinstance(self.version, int)
                and not isinstance(version, bool) and version < self.version)

    def _save(self):
        user_cdi.write_json_atomic(user_policy.MIRROR_PATH,
                                   {"version": self.version, "users": self._users}, 0o600)

    def snapshot(self, users, version=None):
        """Full allocation table of this host: {username: gpus}. Users not
        listed are dropped from the mirror (get_gpus sees mirror_gpus None)."""
        clean = {}
        for name, gpus in (users or {}).items():
            try:
                g = self._clean(name, gpus)
            except Exception as e:
                log("WARNING: snapshot entry ignored:", e)
                continue
            if g is not None:
                clean[name] = g
        with self._lock:
            # always accepted: a snapshot is the whole truth and resets the
            # version (the account system may have restarted its counter)
            changed = {u for u in set(self._users) | set(clean) if self._users.get(u) != clean.get(u)}
            self._users = clean
            self.version = version
            self._save()
        if changed:
            log("snapshot v{}: {} user(s) changed".format(version, len(changed)))
            self._on_change(changed)

    def update(self, name, gpus, version=None):
        """One user's new allocation ("all" / list); None drops it from the mirror."""
        try:
            g = self._clean(name, gpus)
        except Exception as e:
            log("WARNING: update ignored:", e)
            return
        with self._lock:
            if self._stale(version):
                log("WARNING: stale update for {} (version {} < {}), ignored".format(name, version, self.version))
                return
            if version is not None:
                self.version = version
            if self._users.get(name) == g:
                self._save()
                return
            if g is None:
                self._users.pop(name, None)
            else:
                self._users[name] = g
            self._save()
        log("update v{}: {} -> {}".format(version, name, g))
        self._on_change({name})


class Watcher:
    def __init__(self):
        self._cv = threading.Condition()
        self._dirty = set()
        # user -> {"deadline": monotonic, "since": epoch, "base": alloc the running container has}
        self._pending = {}
        self._next_reconcile = time.monotonic()  # reconcile once at startup
        self.hub = Hub(self.mark)

    def mark(self, users):
        with self._cv:
            self._dirty |= set(users)
            self._cv.notify()

    # ------------------------------------------------------------ watch thread

    def _conf_mtime(self):
        try:
            return os.stat(user_policy.CONF_GPU).st_mtime_ns
        except OSError:
            return None

    def _conf_monitor(self, mtime):
        # ask a running watch_gpus to return when conf_gpu.py changes
        while not self.hub.stopping.is_set():
            if self._conf_mtime() != mtime:
                log("conf_gpu.py changed, restarting watch_gpus")
                self.hub.stopping.set()
                return
            time.sleep(5)

    def watch_loop(self):
        backoff = 1
        while True:
            mtime = self._conf_mtime()
            try:
                fn = user_policy.conf_func(user_policy.CONF_GPU, "watch_gpus")
            except Exception as e:
                log("ERROR: cannot load conf_gpu.py:", e)
                fn = None
            if fn is None:
                # nothing to watch: periodic reconcile only, re-check the conf
                while self._conf_mtime() == mtime:
                    time.sleep(10)
                continue
            self.hub.stopping.clear()
            threading.Thread(target=self._conf_monitor, args=(mtime,), daemon=True).start()
            started = time.monotonic()
            try:
                fn(self.hub)
                log("watch_gpus returned")
            except Exception:
                log("ERROR: watch_gpus failed:\n" + traceback.format_exc().rstrip())
            self.hub.stopping.set()
            if time.monotonic() - started > 60:
                backoff = 1
            time.sleep(backoff)
            backoff = min(backoff * 2, BACKOFF_MAX)

    # ------------------------------------------------------------ accounts thread

    @staticmethod
    def _accounts_state():
        stamps, h = [], hashlib.sha256()
        for path in ACCOUNT_FILES:
            try:
                with open(path, "rb") as f:
                    stamps.append(os.fstat(f.fileno()).st_mtime_ns)
                    h.update(f.read())
            except OSError:
                stamps.append(None)
            h.update(b"\0")
        return tuple(stamps), h.digest()

    def accounts_loop(self):
        # mtimes first, the content only when they moved: a sync that rewrote
        # the files unchanged re-evaluates nobody
        stamps, digest = self._accounts_state()
        while True:
            time.sleep(ACCOUNT_POLL_SECONDS)
            try:
                now = tuple(os.stat(p).st_mtime_ns if os.path.exists(p) else None for p in ACCOUNT_FILES)
                if now == stamps:
                    continue
                stamps, new = self._accounts_state()
                if new == digest:
                    continue
                digest = new
                users = set(user_cdi.read_spec_devices())
                log("accounts changed, re-evaluating {} user(s)".format(len(users)))
                self.mark(users)
            except Exception:
                log("ERROR: watching the account files failed:\n" + traceback.format_exc().rstrip())

    # ------------------------------------------------------------ worker

    def _evaluate(self, users):
        try:
            return user_cdi.generate(only=users)
        except Exception:
            log("ERROR: re-evaluation failed:\n" + traceback.format_exc().rstrip())
            return {}

    def _handle(self, name, old, new):
        if new is None:
            self._pending.pop(name, None)
            log("{}: account removed, dropped from the spec".format(name))
            return
        pending = self._pending.get(name)
        if old == new and not pending:
            return
        base = pending["base"] if pending else old
        ch = user_cdi.make_change(name, base, new)
        if old != new:
            log("{}: {}".format(name, user_cdi.describe_change(user_cdi.make_change(name, old, new))))
        state = user_cdi.container_state(name)
        if state is None or not state[1]:
            self._pending.pop(name, None)  # stopped / no container: next start uses the new spec
            return
        if not state[0]:
            log("  docker-{} predates per-user CDI and keeps its old GPUs/mounts; recreate it once".format(name))
            return
        try:
            decision = user_policy.restart_policy(ch)
        except Exception as e:
            log("  ERROR: restart_policy failed, not restarting: {!r}".format(e))
            return
        if decision is None:
            if pending:
                del self._pending[name]
                log("  allocation restored, scheduled restart cancelled")
                user_policy.notify_user(name, "Your container restart was cancelled: {} restored.".format(
                    user_cdi.describe_gpus(ch.new_gpus)))
            elif ch.added and not ch.first:
                user_policy.notify_user(name, "GPU {} added; restart your container to use it.".format(
                    ",".join(ch.added)))
            elif ch.gids_added and not ch.first:
                user_policy.notify_user(name, "Group {} added; restart your container to use it.".format(
                    ",".join(map(user_cdi.describe_group, ch.gids_added))))
            return
        if decision <= 0:
            self._pending.pop(name, None)
            self._restart(name, ch)
        elif not pending:
            self._pending[name] = {"deadline": time.monotonic() + decision, "since": time.time(), "base": base}
            log("  restart in {:.0f}s".format(decision))
            user_policy.notify_user(name, "Your container will restart in {:.0f} seconds: {}.".format(
                decision, user_cdi.describe_change(ch)))

    def _restart(self, name, ch=None):
        log("  restarting docker-{}".format(name))
        if ch is not None and ch.removed:
            user_policy.notify_user(name, "Restarting your container: GPU {} taken away.".format(",".join(ch.removed)))
        if ch is not None and ch.gids_removed:
            user_policy.notify_user(name, "Restarting your container: no longer in group {}.".format(
                ",".join(map(user_cdi.describe_group, ch.gids_removed))))
        if not user_cdi.restart_container(name):
            log("  ERROR: failed to start docker-{}".format(name))

    def _fire_due(self):
        now = time.monotonic()
        for name, p in list(self._pending.items()):
            if p["deadline"] > now:
                continue
            del self._pending[name]
            state = user_cdi.container_state(name)
            if state is None or not state[1]:
                continue
            if state[2] > p["since"]:
                log("{}: container already restarted since the change, nothing to do".format(name))
                continue
            self._restart(name)

    def run(self):
        threading.Thread(target=self.watch_loop, daemon=True).start()
        threading.Thread(target=self.accounts_loop, daemon=True).start()
        log("cshub-policy-watch started on {}".format(self.hub.hostname))
        while True:
            with self._cv:
                timeout = self._next_reconcile - time.monotonic()
                if self._pending:
                    timeout = min(timeout, min(p["deadline"] for p in self._pending.values()) - time.monotonic())
                if not self._dirty and timeout > 0:
                    self._cv.wait(timeout)
                has_dirty = bool(self._dirty)
            if has_dirty:
                time.sleep(DEBOUNCE_SECONDS)  # coalesce bursts of pushes
            with self._cv:
                dirty, self._dirty = self._dirty, set()
            if time.monotonic() >= self._next_reconcile:
                self._next_reconcile = time.monotonic() + RECONCILE_SECONDS
                users = None  # everyone in the spec
            elif dirty or self._pending:
                users = sorted(dirty | set(self._pending))
            else:
                users = []
            if users != []:
                for name, (old, new) in sorted(self._evaluate(users).items()):
                    self._handle(name, old, new)
            self._fire_due()


def main():
    if os.geteuid() != 0:
        log("must run as root")
        return 1
    Watcher().run()


if __name__ == "__main__":
    sys.exit(main())
