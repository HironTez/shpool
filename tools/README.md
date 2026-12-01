# Local tools (not for upstream)

This branch (`local-tools`) holds helpers for working on the fork's terminal-mode
branches. It is never meant to be merged or proposed upstream.

- `engine_check.py`: engine-neutral live check of terminal modes across
  detach / reattach / takeover. Runs its own daemon on a private socket and config
  (the real daemon is not touched).

  ```bash
  python3 -I tools/engine_check.py SHPOOL_BINARY vt100|vterm
  ```

Related branches: `restore-terminal-modes` (closed upstream PR #460, the patch the
installed binary is built from), `reset-terminal-on-detach` (its client-side part),
and `restore-keyboard-modes` in `HironTez/shpool-vterm`.
