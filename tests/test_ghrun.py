import subprocess
from datetime import date

import pytest
from cryptography.fernet import Fernet

from registro_notify import config, ghrun, persist


@pytest.fixture
def remote(tmp_path):
    r = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", "-q", str(r)], check=True)
    return str(r)


def test_data_branch_roundtrip_keeps_one_commit_and_only_ciphertext(remote, tmp_path):
    key = Fernet.generate_key()
    p1 = persist.Persist(remote, tmp_path / "w1")
    assert p1.pull() is None                                   # nothing saved yet
    p1.save(Fernet(key).encrypt(b"secret v1"))
    p1.save(Fernet(key).encrypt(b"secret v2"))
    p2 = persist.Persist(remote, tmp_path / "w2")
    blob = p2.pull()
    assert Fernet(key).decrypt(blob) == b"secret v2" and b"secret" not in blob
    log = subprocess.check_output(["git", "-C", str(tmp_path / "w2"), "log", "--oneline"], text=True).splitlines()
    assert len(log) == 1                                       # history is rewritten, never grows
    p2.save(Fernet(key).encrypt(b"v3"))
    assert Fernet(key).decrypt(persist.Persist(remote, tmp_path / "w3").pull()) == b"v3"


def test_run_listens_handles_messages_and_saves_encrypted_state(remote, tmp_path, monkeypatch):
    key = Fernet.generate_key().decode()
    monkeypatch.setattr(config, "SECRET_KEY", key)
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "live.db")
    monkeypatch.setattr(ghrun, "RUN_SECONDS", 4)
    monkeypatch.setattr(ghrun, "tick", lambda s, t: None)
    monkeypatch.setattr(persist, "_remote", lambda: remote)
    sent, queue = [], [[{"update_id": 7, "message": {"message_id": 1, "chat": {"id": 5, "type": "private"}, "text": "hello"}}]]

    class TG:
        def __init__(self, *a, **k): pass
        def set_commands(self, c): pass
        def send(self, chat, text, buttons=None): sent.append((chat, text))
        def delete(self, *a): pass
        def updates(self, offset, timeout=50):
            import time; time.sleep(0.3)
            return queue.pop(0) if queue else []
    monkeypatch.setattr(ghrun, "Telegram", TG)
    ghrun.run()
    assert sent and sent[0][0] == 5 and "Registro email" in sent[0][1]
    # the next run starts from the saved copy: the handled update is not repeated (offset persisted)
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "live2.db")
    queue.clear(); queue.append([])
    ghrun.run()
    from registro_notify.store import Store
    assert Store(config.DB_PATH).get_kv("offset") == "8"
