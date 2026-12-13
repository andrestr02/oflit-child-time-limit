# Architecture

OFLIT Child Time Limit uses two independent enforcement layers that share one persistent state format.

## Runtime accounting

`child-time-enforcer` runs as a systemd service. It polls `systemd-logind` once per second and identifies configured users with an active graphical session whose type is `wayland` or `x11` and class is `user`.

For each active configured user, elapsed monotonic time is accumulated. Usage is persisted under:

```text
/var/lib/child-time-limit/<username>.state
```

The file format is intentionally simple:

```text
YYYY-MM-DD SECONDS
```

The write is performed through a temporary file, `fsync()`, and atomic `os.replace()` before enforcement. This ordering is deliberate: if the machine reboots immediately after quota exhaustion, the consumed quota should already be durable.

## Quota enforcement

When usage reaches the configured limit, the daemon runs:

```bash
loginctl terminate-user <username>
```

This is stronger than locking the screen or switching to the display manager. The goal is to remove the user's logind session rather than leave the original desktop alive behind a lock screen.

## Login gate

The installer adds this PAM account rule to `/etc/pam.d/common-account`:

```text
account required pam_exec.so quiet /usr/local/sbin/child-time-login-check
```

The checker reads the configured quota and today's state. If the same-day usage is already at or above the quota, it exits non-zero and PAM rejects the account phase.

The checker only enforces usernames explicitly present in `/etc/child-time-limit.conf`. Unconfigured users are allowed. This reduces the risk that an administrator is accidentally locked out by an unrelated configuration error.

## Daily reset

The current local calendar date is part of the state key. A state file from yesterday does not count toward today. The daemon begins a new in-memory accumulator when the local date changes and writes a new dated state when usage resumes.

No scheduled midnight reset job is required.

## Reboot behavior

The monotonic clock is only used to measure elapsed time within one running daemon instance. Persisted usage is stored as whole seconds. After reboot, the daemon loads the persisted count and continues from there.

At most a sub-second fraction can be lost when the daemon restarts. A login/logout transition can differ by at most one polling interval.


## Access window

The access window is independent from the daily active-use quota.

Global contract:

    start <= local time < end

configured administratively via `sudo child-time window START END` and
stored in `/etc/child-time-access.conf` (`start=HH:MM` / `end=HH:MM`,
same-day only: `start` must be strictly earlier than `end`). If that
file is missing or fails to parse, both runtime paths fall back to the
v1.2.0 default:

    09:00 <= local time < 17:00

It applies to every username configured in
`/etc/child-time-limit.conf`.

Clock values for the access window are validated independently of
"future today" semantics: unlike `child-time until` (a one-time
wall-clock deadline), the window is a recurring daily policy, so
configuring `start=08:00` at noon is valid and takes effect starting
the next occurrence of 08:00.

### Login path

PAM preserves this ordering:

    unconfigured user -> fail open
    configured child -> access window -> daily quota

### Active-session path

The enforcer preserves this ordering:

    charge -> cache -> persist -> quota
           -> access window -> previous_active

Elapsed active use is therefore persisted before access-window
termination.

The access window does not change `child-time until`; it remains an
active-use allowance.

## Policy core and CLI adapter

Administrator policy logic, including access-window load/update, lives
in `src/child_time_core.py`.

`src/child-time` is the CLI adapter. The installed core is:

    /usr/local/lib/child-time-limit/child_time_core.py

Runtime PAM and graphical-session enforcement remain separate: each
reads `/etc/child-time-access.conf` directly with its own small,
dependency-free parser rather than importing the policy core, so both
paths observe the same configured window without a shared runtime
dependency.

`atomic_update_access_window` uses the same locking and atomic-replace
strategy as daily-quota updates: an exclusive advisory lock plus a
uniquely-named temporary file (`tempfile.mkstemp`) in the same
directory, `fsync`'d before an atomic `os.replace()`. This avoids a
fixed shared temp-file name that would let concurrent `child-time
window` invocations race and corrupt or fail to write the config.

## Threat model

This project assumes child accounts:

- are ordinary non-root users;
- do not have sudo privileges;
- cannot modify `/etc/child-time-limit.conf`;
- cannot modify `/usr/local/sbin/child-time-*`;
- cannot modify `/var/lib/child-time-limit/`;
- cannot disable or replace the systemd service.

It is not intended to defend against a user with root access, physical disk write access, recovery-console control, or the ability to boot another operating system.

## Multiple simultaneous sessions

Usage is deduplicated by username. Multiple active graphical sessions for the same configured username do not multiply the charged rate.

## Weekly policy resolution

A user's policy for a given day is resolved in one place, by the shared
core, and consumed identically by all three front ends:

```text
/etc/child-time-limit.conf      base daily limit per user
/etc/child-time-daily.conf      per-weekday daily limit overrides
/etc/child-time-schedule.conf   weekly schedules ([DAYS/]HH:MM-HH:MM=quota)
/etc/child-time-access.conf     global access window (outer guard)
          |
          v
  load_effective_policy()
          |
          +--> effective_daily_limit(user, weekday)  -> this day's ceiling
          +--> slots_for_weekday(slots, weekday)     -> this day's windows
          |
          v
  evaluate_login_eligibility()  (PAM gate)
  evaluate_scheduled_enforcement()  (daemon)
```

`child-time`, `child-time-login-check` and `child-time-enforcer` all
call `effective_daily_limit` and `slots_for_weekday`. Neither runtime
component reimplements weekday logic, so the policy an administrator
inspects with `child-time limits` is the policy that is enforced.

Weekdays use Python's `date.weekday()` indexing (0=Monday..6=Sunday)
resolved from local system time — the same clock already used for the
daily usage reset and the access window.

### Per-slot usage state

```text
/var/lib/child-time-limit/USER.state            "<date> <seconds>"   day total
/var/lib/child-time-limit/schedules/USER.state   "<date>\nID=seconds" per slot
```

Both are stamped with the local date, which is what makes the daily
reset automatic: a stale date reads as zero usage rather than being
rewritten.

Only schedules that apply **today** are written to today's per-slot
state, so a Friday-only counter does not appear in Saturday's file. A
state entry whose identifier is not in the current policy is ignored on
read, so changing a schedule never manufactures usage for a different
one.

The authoritative day total is
`max(day_total, sum(today's per-slot counters))`. This is why logging
out and back in, or restarting the service, cannot restore consumed
time: whichever persisted view is larger wins.

Persistence order is fixed: per-slot state must become durable
**before** the day-total compatibility state. If the first write fails,
the second does not run, so a crash can only ever under-report the day
total relative to the slots — never over-grant time.

### Failure posture

| Situation | Behaviour |
| --- | --- |
| User not in `/etc/child-time-limit.conf` | allowed (administrators and the GDM greeter are never restricted) |
| Daily limit config unreadable/malformed | fail **open**; nothing is enforced |
| Schedule or weekday-limit file malformed, configured user | fail **closed** |
| Per-slot usage state malformed, configured user | fail **closed** |
| Polling interval crosses local midnight, scheduled user | not charged; session ended |

The asymmetry is deliberate: an unparseable *global* config must not
lock out an administrator, but an unparseable *child* policy must not
silently grant unrestricted access.

## Why two layers?

The daemon answers: "Should this currently running session be terminated?"

PAM answers: "Should this user be allowed to start another login after quota exhaustion?"

Using both prevents a simple logout/login or reboot workflow from restoring same-day access.

## Permanent per-user disable

Permanent disable is a separate policy from daily and weekly quotas:

```text
/etc/child-time-disabled.conf
one configured username per line
```

The administrator CLI updates this file atomically while holding the
same policy lock used for quota mutations. The account remains in
`/etc/child-time-limit.conf`; deleting it would make it unconfigured
and therefore fail open.

PAM checks the disabled-user policy immediately after confirming that
the username is managed, before evaluating access windows or quotas.
An unreadable or malformed disabled-user file denies login for managed
users; unconfigured users remain allowed. The enforcer independently
terminates active graphical sessions for disabled accounts. The policy
is not date-scoped and survives reboot and midnight.

`child-time enable USER` removes only that user's disabled flag. It
does not modify daily limits, weekday overrides, schedules, or either
daily/per-slot usage state.
