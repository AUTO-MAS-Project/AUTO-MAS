"""不接触 Windows：模拟并发设置写入和平台 setter 的不确定结果。"""

from contextlib import ExitStack

import pytest

from app.execution_session.child_session._repair_setting import apply_setting


@pytest.mark.parametrize("external", ["other", "original", "ours"])
def test_restore_only_our_current_value_and_always_release_resources(external):
    values = {"one": "original", "two": "original"}
    writes = []
    released = []
    with ExitStack() as handles:
        handles.callback(released.append, "test handle")
        rollback = ExitStack()
        for key in values:

            def write(value, key=key):
                writes.append((key, value))
                values[key] = value

            apply_setting(
                rollback, lambda key=key: values[key], write, "original", "ours"
            )
        values["two"] = external
        if external == "other":
            with pytest.raises(OSError):
                rollback.close()
        else:
            rollback.close()

    assert values == {
        "one": "original",
        "two": "other" if external == "other" else "original",
    }
    assert writes.count(("two", "original")) == (external == "ours")
    assert released == ["test handle"]


@pytest.mark.parametrize("changed", [False, True])
def test_failed_setter_does_not_claim_the_observed_value(changed):
    value = "original"

    def fail(new):
        nonlocal value
        if changed:
            value = new
        raise OSError("setter did not confirm the write")

    rollback = ExitStack()
    with pytest.raises(OSError, match="setter did not confirm"):
        apply_setting(rollback, lambda: value, fail, "original", "ours")
    if changed:
        with pytest.raises(OSError, match="no longer matches"):
            rollback.close()
    else:
        rollback.close()
    assert value == ("ours" if changed else "original")


def test_restore_requires_readback_confirmation():
    value = "original"

    def write(new):
        nonlocal value
        if new == "ours":
            value = new
        # platform accepts the restore call but the original value is not observed.

    rollback = ExitStack()
    apply_setting(rollback, lambda: value, write, "original", "ours")
    with pytest.raises(OSError, match="not restored"):
        rollback.close()
