import base64
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Annotated

import pytest
from pydantic import BaseModel
from pydantic_core import PydanticSerializationError

from app.config.fields.encrypted import encrypted
from app.config.fields.hints import UI_MASKED_VALUE
from app.utils.common.secret_format import MACOS_SECRET_PREFIX


class Credential(BaseModel):
    token: Annotated[str, encrypted()]


def test_windows_account_without_dpapi_access_cannot_expose_cipher(monkeypatch):
    from importlib import import_module

    fields = import_module("app.config.fields.encrypted")
    monkeypatch.setattr(fields, "sys", SimpleNamespace(platform="win32"))

    def denied(value):
        raise OSError("cannot decrypt in this account")

    monkeypatch.setattr(fields, "dpapi_decrypt", denied)
    payload = base64.b64encode(
        bytes.fromhex("01000000d08c9ddf0115d1118c7a00c04fc297eb")
    ).decode()
    cipher = "DPAPI:" + payload
    credential = Credential(token=cipher)
    assert credential.token.plaintext() == cipher
    assert credential.model_dump()["token"] == cipher
    assert (
        credential.model_dump(context={"audience": "api"})["token"] == UI_MASKED_VALUE
    )
    with pytest.raises(PydanticSerializationError, match="原账户导出"):
        credential.model_dump(context={"audience": "export"})


@pytest.mark.parametrize("platform", ["win32", "linux", "darwin"])
def test_malformed_cipher_is_reported_instead_of_a_keychain_prompt(
    monkeypatch, platform
):
    from importlib import import_module

    fields = import_module("app.config.fields.encrypted")
    from app.utils.macos import secret

    monkeypatch.setattr(fields, "sys", SimpleNamespace(platform=platform))
    if platform == "darwin":
        monkeypatch.setattr(fields, "dpapi_decrypt", secret.dpapi_decrypt)

    damaged = Credential(token=MACOS_SECRET_PREFIX + "damaged")
    for audience in ("api", "export"):
        with pytest.raises(PydanticSerializationError, match="密文已损坏"):
            damaged.model_dump(context={"audience": audience})
    assert damaged.model_dump()["token"] == MACOS_SECRET_PREFIX + "damaged"


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS Keychain")
def test_child_uses_selected_keychain_and_fixed_profile(
    tmp_path, isolated_macos_secrets, monkeypatch
):
    from app.utils.macos import secret

    (tmp_path / "task").mkdir()
    program = """
import os
from app.utils.macos import secret
first = secret.dpapi_encrypt("first")
os.chdir("task")
second = secret.dpapi_encrypt("second")
assert first.split(":")[1] == second.split(":")[1]
print(second)
"""
    result = subprocess.run(
        [sys.executable, "-c", program],
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[2])},
        check=True,
        capture_output=True,
        text=True,
        timeout=20,
    )
    cipher = result.stdout.strip()
    account = cipher.split(":")[1]
    assert (
        len(secret._profile_key(account, create=False, keychain=isolated_macos_secrets))
        == 32
    )
    assert secret.dpapi_decrypt(cipher) == "second"
    monkeypatch.setenv("AUTO_MAS_KEYCHAIN_PATH", str(tmp_path / "missing.keychain-db"))
    with pytest.raises(secret.KeychainError):
        secret.dpapi_decrypt(cipher)
