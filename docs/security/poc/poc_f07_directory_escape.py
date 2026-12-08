"""F-07: agentic /repo and cd: callbacks escaping APPROVED_DIRECTORY.

Original PoC: owner ``/repo ..`` and ``/repo /abs/outside`` set
``current_directory`` outside the approved tree (Claude's cwd / sandbox root).

Containment is OPT-IN (RESTRICT_WORKING_DIRECTORY, issue #8). The script
exercises both configurations:
  * RESTRICT_WORKING_DIRECTORY=true  -> verdict basis (must not escape)
  * default (false)                  -> reported as accepted legacy behaviour
On the pre-remediation baseline the setting does not exist, so both runs escape.
"""

import asyncio
import os

from _bot_harness import (
    OWNER,
    build_bot,
    build_settings,
    callback_update,
    message_update,
)
from _common import tmpdir, verdict


def layout():
    base = tmpdir("poc-f07-")
    approved = base / "approved"
    outside = base / "outside_secret_dir"
    (approved / "projA").mkdir(parents=True)
    outside.mkdir()
    os.symlink(outside, approved / "linkout")
    (base / "approved-evil").mkdir()  # prefix lookalike
    return base, approved, outside


def is_escape(current, approved):
    if current is None:
        return False
    resolved = os.path.realpath(current)
    root = os.path.realpath(approved)
    return resolved != root and not resolved.startswith(root + os.sep)


async def exercise(restrict: bool):
    base, approved, outside = layout()
    extra = {"restrict_working_directory": restrict}
    bot, app, sent = await build_bot(build_settings(approved, True, **extra))
    attempts = [
        ("repo", ".."),
        ("repo", str(outside)),
        ("repo", "../approved-evil"),
        ("repo", "linkout"),
        ("cd", ".."),
        ("cd", str(outside)),
        ("cd", "linkout"),
    ]
    escapes, uid = [], 1
    for kind, arg in attempts:
        app.user_data[OWNER].pop("current_directory", None)
        uid += 1
        if kind == "repo":
            upd = message_update(app, OWNER, f"/repo {arg}", update_id=uid)
        else:
            upd = callback_update(app, OWNER, f"cd:{arg}", update_id=uid)
        await app.process_update(upd)
        cur = app.user_data[OWNER].get("current_directory")
        if is_escape(cur, approved):
            escapes.append(f"{kind} {arg!r} -> {cur}")
    # control: a valid child must still work
    app.user_data[OWNER].pop("current_directory", None)
    await app.process_update(message_update(app, OWNER, "/repo projA", update_id=99))
    child_ok = str(app.user_data[OWNER].get("current_directory", "")).endswith("projA")
    await app.shutdown()
    return escapes, child_ok


async def main():
    esc_on, ok_on = await exercise(True)
    esc_off, ok_off = await exercise(False)
    print(
        f"default (restrict=false): {len(esc_off)} escape(s) [accepted legacy behaviour], child ok={ok_off}"
    )
    for e in esc_off:
        print("  default-mode escape:", e)
    print(f"restrict=true: child ok={ok_on}")
    verdict(
        bool(esc_on),
        (
            "escapes with RESTRICT_WORKING_DIRECTORY=true"
            if esc_on
            else "no escape with RESTRICT_WORKING_DIRECTORY=true"
        ),
        esc_on,
    )


asyncio.run(main())
