"""Test defaults: the suite exercises the full two-pass adjudication unless a test asks for a variant, and variant C's
Gemini-only ladder unless a test asks for another one (the window-ASR ladders have their own tests,
test_task11_witnesses_cover_lone.py).  The production defaults are stage_impl.DEFAULT_ADJUDICATE_MODE and
lane_rules listening.ladder (assets/manual_lane/lane_rules.json)."""

import pytest
from fakes import RealMediaHost


@pytest.fixture(autouse=True)
def _isolated_cover_history_root(tmp_path, monkeypatch):
    """On-host fakes must never use the media host's real shared cover lock or history."""
    from types import SimpleNamespace

    from src.autoslice.manual_lane import cover_scope

    work = tmp_path / "cover-work"
    (work / "lane").mkdir(parents=True)
    monkeypatch.setattr(cover_scope, "layout", lambda: SimpleNamespace(work_root=str(work)))


@pytest.fixture(autouse=True)
def _every_api_gate_starts_fresh():
    """An API provider's gate (parallel.py) learns from the pressure it meets and holds calls back for seconds; a test must
    not inherit what an earlier test made it learn."""
    from src.autoslice.manual_lane import parallel

    parallel.forget_gates()
    yield
    parallel.forget_gates()


@pytest.fixture(autouse=True)
def _adjudicate_full_by_default(monkeypatch):
    monkeypatch.setenv("MANUAL_LANE_ADJUDICATE_MODE", "full")
    monkeypatch.setenv("MANUAL_LANE_LADDER", "gemini")


@pytest.fixture(autouse=True)
def _one_agent_run_by_default(monkeypatch):
    """A test scripts one agent conversation; the production default (lane_rules subtitle_agent.samples, several
    independent runs and a per-cue majority) has its own tests in test_playbook_vote.py, which set the number."""
    from src.autoslice.manual_lane import playbook_step3

    monkeypatch.setattr(playbook_step3, "samples", lambda: 1)


@pytest.fixture(autouse=True)
def _ordinary_subtitle_models_by_default(monkeypatch):
    """The hybrid models (lane_rules subtitle_models mode hybrid: three Hydrogen drafts before the agents, three agent
    runs) need drafts to hear that a test scripting one agent conversation does not have, so the suite runs the Sol path;
    the tests that exercise the hybrid mode ask for it (MANUAL_LANE_SUBTITLE_HYBRID=1)."""
    monkeypatch.setenv("MANUAL_LANE_SUBTITLE_HYBRID", "0")


@pytest.fixture(autouse=True)
def _replay_rescue_off_by_default(monkeypatch):
    """The suite runs the lane with the recording-gap rescue off, whatever the shipped profile's switch is: its fake remotes know
    no rescue scripts, so a profile that turned the rescue on would make every round that finds a gap launch one.  The tests that
    exercise the rescue hand the loader their own configuration (replay_rescue_config.load_host_config, monkeypatched in
    discover) or set MANUAL_LANE_REPLAY_RESCUE_ENABLED themselves; this is the one place the pin is defined."""
    monkeypatch.setenv("MANUAL_LANE_REPLAY_RESCUE_ENABLED", "0")


@pytest.fixture
def real_media_host(tmp_path, monkeypatch):
    """The conditions of `run --on-media-host` on the real media host (fakes.RealMediaHost): the clip's local directory is
    its remote directory, and the publication registry / receipt are root-only.  Use it for the test of any command that
    creates a clip directory or puts a file on both sides."""
    return RealMediaHost(tmp_path, monkeypatch)


@pytest.fixture(autouse=True)
def _no_picture_reading_by_default(monkeypatch):
    """The shipped rules read the on-screen bar before the subtitle agent starts (lane_rules screen_work); a test that
    scripts an agent conversation has no picture to read, so the suite switches it off and test_work_context.py, which
    exercises it, switches it on."""
    from src.autoslice.manual_lane import work_context

    monkeypatch.setattr(work_context, "enabled", lambda: False)


@pytest.fixture(autouse=True)
def _no_dynamics_reading_by_default(monkeypatch):
    """Step 6 reads the Bilibili dynamics of the host and her registry peers when it asks who is in a call
    (collab_guests.read_dynamics, a network read on the media host); the suite reads none, and test_collab_guests.py,
    which exercises them, gives its own."""
    from src.autoslice.manual_lane import collab_guests

    monkeypatch.setattr(collab_guests, "read_dynamics", lambda _uids: ({}, []))


@pytest.fixture(autouse=True)
def _no_other_recognisers_by_default(monkeypatch):
    """The subtitle agent starts with the whole clip as MAI and MOSS heard it (playbook_step3.other_recognitions, one
    remote pass per clip); a test that scripts an agent conversation has no such pass, so the suite gives none and the
    test that exercises it supplies its own."""
    from src.autoslice.manual_lane import playbook_step3

    monkeypatch.setattr(playbook_step3, "_asr_witnesses", lambda _ctx: ({}, {}))


@pytest.fixture(autouse=True)
def _no_voiceprint_answer_by_default(monkeypatch):
    """Before the whole clip goes to the paid recognisers the lane asks the host's voiceprint whether anyone else is
    heard (voices.others_heard, a run on the media host); a test without that run gets no answer, which leaves the
    recognisers as configured.  test_voices_gate.py supplies the answers it tests."""
    from src.autoslice.manual_lane import voices

    monkeypatch.setattr(voices, "others_heard", lambda _ctx: {"others": None, "basis": "", "share": None, "longest_run": None})


@pytest.fixture(autouse=True)
def _no_reference_reading_by_default(request, monkeypatch):
    """The shipped lane reads the recognisers' draft for references before the subtitle agent starts (references.py: a
    model call and web searches); a test that scripts an agent conversation has neither, so the suite gives the agent
    no leads and test_references.py, which exercises the reading, keeps the real one."""
    if request.module.__name__.endswith("test_references"):
        return
    from src.autoslice.manual_lane import references

    monkeypatch.setattr(references, "for_subtitles", lambda _ctx, _draft: {"leads": [], "cpa": [], "line": ""})


@pytest.fixture(autouse=True)
def _no_persona_observation_by_default(request, monkeypatch):
    """Every run of a clip ends by reading the sealed clip for what it shows of the host (persona_observe.after_run: a
    model call); a test that counts a run's calls or its printed lines has no such call, so the suite switches it off
    and test_persona_observe.py, which exercises it, keeps the real one."""
    from src.autoslice.manual_lane import knowledge_observe, persona_observe

    for module in (persona_observe, knowledge_observe):     # knowledge_observe: the names, read the same way
        if not request.module.__name__.endswith("test_" + module.__name__.rsplit(".", 1)[-1]):
            monkeypatch.setattr(module, "after_run", lambda _ctx: "")


@pytest.fixture(autouse=True)
def _no_compliance_gate_by_default(request, monkeypatch):
    """Step 8 runs the orthogonal compliance gate (`compliance_gate.run_step8_compliance_guard`, a model call)
    and Step 10 checks `step10_check.compliance_verified`; legacy tests that script a fixed CPA queue or synthetic
    step-10 package without compliance fixtures bypass it here, while compliance test modules exercise the real gate."""
    if "compliance" in request.module.__name__:
        return
    from src.autoslice.manual_lane import compliance_gate, step10_check, step10_run

    monkeypatch.setattr(compliance_gate, "run_step8_compliance_guard", lambda _ctx, **_kw: (None, []))
    monkeypatch.setattr(step10_check, "compliance_verified", lambda _ctx, _pkg: None)
    monkeypatch.setattr(step10_run, "compliance_verified", lambda _ctx, _pkg: None)


@pytest.fixture(autouse=True)
def _reference_seeds_in_a_temporary_place(_new_isolated_dir, monkeypatch):
    """The lane leaves what its clips looked up for the news crawler in a file of the media host's shared assets
    (references.seeds_path); no test writes there."""
    from src.autoslice.manual_lane import references

    place = _new_isolated_dir("reference-seeds") / "reference_seeds.json"
    monkeypatch.setattr(references, "seeds_path", lambda: place)


@pytest.fixture
def legacy_linked_step3(monkeypatch):
    """Pins the legacy batch-adjudication path (modes A/B/C/full) for a linked clip whatever the shipped switch says, and always
    with its reason on the line above: the test is about that path, which a linked clip takes by default (lane_rules
    subtitle_agent.linked_sessions is false) and whenever the clip has 维护者's speaker labels."""
    from src.autoslice.manual_lane import step3_materials

    monkeypatch.setattr(step3_materials, "linked_playbook_enabled", lambda: False)


@pytest.fixture
def linked_playbook_step3(monkeypatch):
    """Turns the linked-clip playbook on for one test: the shipped rules keep lane_rules subtitle_agent.linked_sessions false
    until the playbook is no worse than the legacy path on a linked clip (h1211 3x3), so a test of the playbook on a linked
    clip opts in here and does not rely on the shipped default."""
    from src.autoslice.manual_lane import step3_materials

    monkeypatch.setattr(step3_materials, "linked_playbook_enabled", lambda: True)
