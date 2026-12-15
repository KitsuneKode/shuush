import fcntl
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "libexec"))
import shuush_local_prime as prime  # noqa: E402


def test_prime_uses_shared_static_prefix_and_cpu():
    request = json.loads(prime.prime_body("qwen3:1.7b"))
    assert request["messages"][:-1] == json.loads(prime.PREFIX.read_text())
    assert request["options"]["num_gpu"] == 0
    assert request["options"]["num_predict"] == 1


def test_prime_drops_pending_work_at_start_lock_or_new_take(tmp_path):
    capture = tmp_path / "takes/1"
    capture.mkdir(parents=True)
    (capture / "privacy").write_text("known:atspi")
    (tmp_path / "current_capture").write_text("1")
    with (tmp_path / "shuush-start.lock").open("wb") as lock:
        assert prime.take_current(tmp_path, "1")
        fcntl.flock(lock, fcntl.LOCK_EX)
        assert not prime.take_current(tmp_path, "1")
        fcntl.flock(lock, fcntl.LOCK_UN)
        (tmp_path / "current_capture").write_text("2")
        assert not prime.take_current(tmp_path, "1")


def test_prime_skips_starting_and_cancels_running_request(tmp_path, monkeypatch):
    from io import BytesIO

    class Curl:
        stdin = BytesIO()
        cancelled = False

        def __enter__(self):
            return self

        def __exit__(self, *_):
            assert self.cancelled

        def poll(self):
            return None

        def terminate(self):
            self.cancelled = True

    curl = Curl()
    started = []
    monkeypatch.setattr(prime.subprocess, "Popen", lambda *args, **kwargs: started.append(args) or curl)
    (tmp_path / "state").write_text("idle")
    config = 'PP_LOCAL_MODEL="hf.co/superwhisper/s1-mini-GGUF:Q4_K_M"'
    monkeypatch.setattr(prime, "take_current", lambda *_: False)
    prime.prime(tmp_path, "1", config)
    assert started == []
    current = iter((True, True, False))
    monkeypatch.setattr(prime, "take_current", lambda *_: next(current))
    prime.prime(tmp_path, "1", config)
    assert len(started) == 1 and curl.cancelled


def test_the_primer_loads_the_model_where_cleanup_will_ask_for_it(monkeypatch):
    monkeypatch.delenv("PP_LOCAL_NUM_GPU", raising=False)
    s1 = "hf.co/superwhisper/s1-mini-GGUF:Q4_K_M"
    on_gpu = json.loads(prime.prime_body(s1, 'PP_LOCAL_NUM_GPU=gpu   # on the GPU\n'))
    assert "num_gpu" not in on_gpu["options"]
    layers = json.loads(prime.prime_body(s1, 'PP_LOCAL_NUM_GPU="20"\n'))
    assert layers["options"]["num_gpu"] == 20
    cpu = json.loads(prime.prime_body(s1, 'PP_LOCAL_NUM_GPU=0\n'))
    assert cpu["options"]["num_gpu"] == 0
    unset = json.loads(prime.prime_body(s1, 'PP_ORDER="local groq"\n'))
    assert unset["options"]["num_gpu"] == 0
