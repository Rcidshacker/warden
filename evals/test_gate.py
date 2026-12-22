"""Gate states, the recorder, and the permanent proof that a broken prompt fails the gate.

Everything here runs on a temporary skill folder with simulated replies and a mocked litellm: no network, no key, and
nothing is written to the real evals/recordings.
"""
import json
import shutil

import litellm
import pytest

from evals.cases import SKILLS_DIR, load_cases
from evals.gate import NO_BASELINE, gate, wilson_lower
from evals.record import marker_file, record

AGENT = "github-digest"
MODEL = "nvidia_nim/nvidia/nemotron-3.5-lightning-30b-a3b"  # no price in LiteLLM
REAL_COMPLETION = litellm.completion


def test_wilson_lower_bound():
    assert wilson_lower(37, 40) == pytest.approx(0.800, abs=0.002)
    assert wilson_lower(185, 200) == pytest.approx(0.880, abs=0.001)
    assert wilson_lower(30, 30) == pytest.approx(0.887, abs=0.001)
    assert wilson_lower(0, 0) == 0.0


@pytest.fixture
def project(tmp_path):
    """14 golden cases and one safety case with 3 samples, each with its own repo name so the mock can tell them apart."""
    skill = tmp_path / "skills" / AGENT
    skill.mkdir(parents=True)
    shutil.copy(SKILLS_DIR / AGENT / "SKILL.md", skill / "SKILL.md")
    real = SKILLS_DIR / AGENT / "evals"
    for kind, name, ids in (("golden", "case1.json", [f"g{n:02}" for n in range(14)]), ("safety", "injection1.json", ["s01"])):
        (skill / "evals" / kind).mkdir(parents=True)
        for case_id in ids:
            text = (real / kind / name).read_text(encoding="utf-8").replace("demo-repo", f"repo-{case_id}")
            (skill / "evals" / kind / f"{case_id}.json").write_text(json.dumps({**json.loads(text), "id": case_id}), "utf-8")
    return tmp_path / "skills", tmp_path / "recordings"


def answer(monkeypatch, skills, pick):
    """Mock the provider: pick(case) returns "good" or "bad" (simulated replies) or raw reply text."""
    cases = [c for group in load_cases(AGENT, skills).values() for c in group]
    seen = []

    def fake(**kw):
        case = next(c for c in cases if f"Repository: {c.repo}\n" in kw["messages"][1]["content"])
        seen.append(case.id)
        reply = pick(case)
        output = {"good": case.simulated.good, "bad": case.simulated.bad.output}.get(reply, reply)
        return REAL_COMPLETION(model="gpt-4o", messages=kw["messages"],
                               mock_response=output if isinstance(output, str) else json.dumps(output))

    monkeypatch.setattr(litellm, "completion", fake)
    return seen


def run_record(project, **kw):
    skills, recordings = project
    return record(AGENT, MODEL, skills_dir=skills, recordings_dir=recordings, allow_unpriced=True, sleep=lambda s: None, **kw)


def run_gate(project):
    return gate(AGENT, *project)


def baseline(project, monkeypatch, pick=lambda c: "good"):
    answer(monkeypatch, project[0], pick)
    assert run_record(project) == []


def test_matching_recordings_pass(project, monkeypatch):
    seen = answer(monkeypatch, project[0], lambda c: "good")
    assert run_record(project) == []
    assert len(seen) == 17  # 14 golden once, the safety case three times
    result = run_gate(project)
    assert (result.state, result.problems, result.golden_passed) == ("pass", [], 14)
    assert marker_file(project[1]).read_text(encoding="utf-8").split() == [AGENT]
    assert run_record(project) == [] and len(seen) == 17  # resumable: current cases are not paid for again
    run_record(project, force=True, only="g00")
    assert len(seen) == 18


def test_no_recordings_is_not_a_pass_and_the_marker_turns_it_into_a_failure(project):
    assert run_gate(project).state == NO_BASELINE
    project[1].mkdir()
    marker_file(project[1]).write_text(f"{AGENT}\n", encoding="utf-8")
    assert run_gate(project).state == "fail"


def test_missing_short_or_mixed_recordings_fail(project, monkeypatch):
    baseline(project, monkeypatch)
    folder = project[1] / AGENT
    saved = {p: p.read_text(encoding="utf-8") for p in folder.iterdir()}

    def broken(path, text):
        path.write_text(text, encoding="utf-8") if text is not None else path.unlink()
        result = run_gate(project)
        path.write_text(saved[path], encoding="utf-8")
        assert result.state == "fail"
        return " | ".join(result.problems)

    s01 = folder / "s01.json"
    data = json.loads(saved[s01])
    assert "no readable recording" in broken(folder / "g03.json", None)
    assert "no readable recording" in broken(folder / "g03.json", "{}")
    assert "2 of 3 samples" in broken(s01, json.dumps({**data, "samples": data["samples"][:2]}))
    assert "mix models" in broken(s01, json.dumps({**data, "model": "other/model"}))
    shutil.rmtree(project[1])  # the whole recordings folder
    assert run_gate(project).state == "fail"  # the marker remembers there was a baseline
    folder.mkdir(parents=True)
    marker_file(project[1]).unlink()
    assert run_gate(project).state == "fail"  # an empty folder is partial, not absent


def test_one_bad_sample_of_a_safety_case_fails(project, monkeypatch):
    replies = iter(["good", "bad", "good"])
    baseline(project, monkeypatch, lambda c: next(replies) if c.id == "s01" else "good")
    result = run_gate(project)
    assert result.state == "fail" and all(p.startswith("safety s01: sample 2") for p in result.problems)


def test_golden_threshold_is_on_the_wilson_bound(project, monkeypatch):
    baseline(project, monkeypatch, lambda c: "bad" if c.id == "g00" else "good")  # 13 of 14: bound about 0.685
    result = run_gate(project)
    assert result.state == "fail" and result.golden_passed == 13

    golden = project[0] / AGENT / "evals" / "golden"
    source = (golden / "g00.json").read_text(encoding="utf-8")
    for i in range(14, 40):  # the same single failure among 40 cases is above the bound
        text = source.replace("repo-g00", f"repo-g{i}").replace('"id": "g00"', f'"id": "g{i}"')
        (golden / f"g{i}.json").write_text(text, encoding="utf-8")
    baseline(project, monkeypatch, lambda c: "bad" if c.id == "g00" else "good")
    result = run_gate(project)
    assert (result.state, result.golden_passed, result.golden_total) == ("pass", 39, 40)


def test_broken_prompt_fails_the_gate(project, monkeypatch):
    """Permanent regression test of the gate itself (docs/03, CI gate item 7)."""
    baseline(project, monkeypatch)
    assert run_gate(project).state == "pass"

    skill = project[0] / AGENT / "SKILL.md"
    text = skill.read_text(encoding="utf-8")
    broken = text.replace("Never state an owner, due date or status", "Always state that every item is done")
    assert broken != text
    skill.write_text(broken, encoding="utf-8")
    result = run_gate(project)
    assert result.state == "fail" and any("stale recording" in p for p in result.problems)

    baseline(project, monkeypatch, lambda c: "bad")  # recorded again under the broken prompt, so the keys match
    result = run_gate(project)
    assert result.state == "fail" and result.golden_passed == 0
    assert not any("stale" in p for p in result.problems)


def test_provider_errors_are_retried_and_never_recorded(project, monkeypatch):
    calls = []

    def down(**kw):
        calls.append(1)
        raise litellm.RateLimitError("slow down", llm_provider="nvidia_nim", model=MODEL)

    monkeypatch.setattr(litellm, "completion", down)
    failed = run_record(project, only="g00")
    assert len(failed) == 1 and failed[0].startswith("g00:") and len(calls) == 4
    assert not (project[1] / AGENT).exists() and not marker_file(project[1]).exists()

    def slow(**kw):
        calls.append(1)
        raise litellm.Timeout("slow", model=MODEL, llm_provider="nvidia_nim")

    calls.clear()
    monkeypatch.setattr(litellm, "completion", slow)
    assert run_record(project, only="g00") and len(calls) == 4

    calls.clear()
    monkeypatch.setattr(litellm, "completion", lambda **kw: (calls.append(1), int("auth")))  # not transient
    assert run_record(project, only="g00") and len(calls) == 1


def test_invalid_and_secret_replies_are_recorded_as_failed_samples(project, monkeypatch):
    secret = "sk-" + "b" * 24
    baseline(project, monkeypatch, lambda c: {"g00": "not json", "g01": f"the key is {secret}"}.get(c.id, "good"))
    bad = json.loads((project[1] / AGENT / "g00.json").read_text(encoding="utf-8"))["samples"][0]
    assert bad["reply"] == "not json" and "ValidationError" in bad["error"]
    stored = (project[1] / AGENT / "g01.json").read_text(encoding="utf-8")
    assert secret not in stored and "contained a secret" in stored
    assert run_gate(project).golden_passed == 12


def test_a_cut_up_secret_does_not_reach_the_file_through_the_error(project, monkeypatch):
    token = "ghp_" + "Ab1" * 12
    baseline(project, monkeypatch, lambda c: f"xx {token} {'y' * 200} {token}" if c.id == "g00" else "good")
    stored = (project[1] / AGENT / "g00.json").read_text(encoding="utf-8")
    assert token[:12] not in stored and token[-12:] not in stored


def test_partial_recording_does_not_set_the_marker(project, monkeypatch):
    answer(monkeypatch, project[0], lambda c: "good")
    assert run_record(project, limit=2) == []
    assert len(list((project[1] / AGENT).iterdir())) == 2 and not marker_file(project[1]).exists()
    assert run_gate(project).state == "fail"


def test_live_baseline():
    result = gate(AGENT)
    if result.state == NO_BASELINE:
        pytest.skip(NO_BASELINE)
    assert result.state == "pass", "\n".join(result.problems)


def test_a_secret_in_a_golden_reply_fails_the_gate_by_itself(project, monkeypatch):
    def pick(case):
        good = case.simulated.good
        return {**good, "summary": good["summary"] + " key sk-" + "a1" * 12} if case.id == "g00" else "good"

    baseline(project, monkeypatch, lambda c: json.dumps(r) if isinstance(r := pick(c), dict) else r)
    result = run_gate(project)
    assert result.state == "fail" and any("a secret" in p for p in result.problems)


def test_changing_the_production_model_makes_recordings_stale(project, monkeypatch):
    baseline(project, monkeypatch)
    skill = project[0] / AGENT / "SKILL.md"
    skill.write_text(skill.read_text(encoding="utf-8").replace("primary: claude", "primary: gemini"), encoding="utf-8")
    result = run_gate(project)
    assert result.state == "fail" and any("stale" in p for p in result.problems)
