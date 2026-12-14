"""Outside collaborators as members of the community-name crawler (维护者).  Invented names; no network, no model.
Each case names the old behaviour it fails on: the crawler took its members from the official roster only, so a friend of the
host from outside the group, who has no official account, was never looked up."""
import dataclasses
import datetime as dt
import json

import pytest

from src.autoslice import community_collab_members as cm
from src.autoslice.community_name_crawler import CommunityNameError, crawl, digest_payload, empty_state, validate_snapshot
from src.autoslice.manual_lane import outside_collab
from tests.test_community_name_crawler import NOW, FakeClient, _config, _judge, _registry

HOST = "宿主某"
SPECS = [(11, "2026-08-01"), (11, "2026-08-02"), (22, "2026-08-03"), (33, "2026-08-04")]


def _unconfigured():
    return {"schema_version": "vtuber-slice.streamer-registry.v1", "status": "unconfigured", "authority": "runtime_crawler_required",
            "occurrence_policy": "ENTITY_EXISTENCE_ONLY_NOT_CUE_OCCURRENCE_EVIDENCE", "generated_at": "2026-08-01T00:00:00+00:00",
            "expires_at": "2099-01-01T00:00:00+00:00", "sources": [], "members": []}


def _search(name, surface, with_host=True):
    rows = []
    for i, (mid, day) in enumerate(SPECS, start=1):
        at = int(dt.datetime.fromisoformat(day + "T12:00:00+00:00").timestamp())
        title = f"【{name}】{HOST + '联动，' if with_host else ''}大家叫她{surface}"
        rows.append({"bvid": f"BV1{i:09d}", "aid": i, "mid": mid, "pubdate": at, "title": title, "description": f"{name}", "tag": name})
    return {"code": 0, "data": {"result": rows}}


def _run(registry, collaborators, payload, surface="小球", forced=None):
    return crawl(client=FakeClient([payload]), registry=registry, config=_config(), state=empty_state(), now=NOW,
                 llm_call=lambda _: _judge(cm.PREFIX + "外联某", surface, "alias_of", 4), collaborators=tuple(collaborators), forced_entities=forced)


def test_a_collaborator_with_no_roster_at_all_is_crawled_and_their_nickname_accepted():
    people = cm.members(["外联某"], [], [HOST])
    result = _run(_unconfigured(), people, _search("外联某", "小球"))
    assert [(r["entity_id"], r["canonical"], r["surface"]) for r in result["snapshot"]["relations"]] == [("collab:外联某", "外联某", "小球")]
    validate_snapshot(result["snapshot"], as_of=NOW)


def test_the_roster_is_never_changed_by_its_collaborators():
    roster = _registry()
    before = json.dumps(roster, sort_keys=True)
    plain = crawl(client=FakeClient([_search("花礼Harei", "鼠鼠")]), registry=roster, config=_config(), state=empty_state(), now=NOW,
                  llm_call=lambda _: _judge("bilibili:1048135385", "鼠鼠", "alias_of", 4), forced_entities=["花礼Harei"])
    mixed = _run(roster, cm.members(["外联某"], roster["members"], [HOST]), _search("外联某", "小球"), forced=["外联某"])
    assert json.dumps(roster, sort_keys=True) == before
    assert mixed["state"]["registry_sha256"] == plain["state"]["registry_sha256"] == digest_payload(roster)
    assert not any(cm.is_collaborator(m) for m in roster["members"])


def test_a_video_that_does_not_name_the_host_is_no_evidence_for_a_collaborators_nickname():
    stranger = _run(_unconfigured(), cm.members(["外联某"], [], [HOST]), _search("外联某", "小球", with_host=False))
    assert stranger["state"]["mappings"] == []


def test_no_roster_and_no_collaborators_still_refuses_to_crawl():
    with pytest.raises(CommunityNameError, match="collaborators"):
        crawl(client=FakeClient([]), registry=_unconfigured(), config=_config(), state=empty_state(), now=NOW, llm_call=None)


def test_members_leave_out_the_roster_the_host_duplicates_and_what_is_over_the_limit():
    roster = _registry()["members"]
    got = cm.members(["花礼", HOST, "甲某", "乙某", "甲某", "丙某", "丁", "Ｚ某"], roster, [HOST], limit=3)
    assert [m["canonical"] for m in got] == ["甲某", "乙某", "丙某"]
    assert all(m["collab"] and m["official_mid"] is None and m["official_sources"] == [] and m["hosts"] == [HOST] and m["entity_id"].startswith("collab:") for m in got)
    assert cm.members(["甲某"], roster, []) == []            # no host name: nobody is somebody's collaborator


def test_the_lanes_seeds_name_the_collaborators_newest_first_and_a_bad_file_names_nobody(tmp_path):
    seeds = tmp_path / "seeds.json"
    seeds.write_text(json.dumps([{"name": "旧某", "kind": outside_collab.COLLAB_KIND, "seen": "2026-12-01"},
                                 {"name": "新某", "kind": outside_collab.COLLAB_KIND, "seen": "2026-12-09"},
                                 {"name": "地点", "kind": "knowledge_entity", "seen": "2026-12-10"}]), encoding="utf-8")
    assert cm.names_from_seeds(seeds) == ["新某", "旧某"]
    seeds.write_text("{", encoding="utf-8")
    assert cm.names_from_seeds(seeds) == [] == cm.names_from_seeds(tmp_path / "missing.json") == cm.names_from_seeds(None)


def test_the_hosts_names_are_every_spelling_of_the_graph_person_and_their_alias_group():
    @dataclasses.dataclass
    class Node:
        id: str
        status: str
        spellings: tuple

        def surfaces(self):
            return self.spellings

    host, short = Node("person:h", "accepted", (HOST, "宿宿")), Node("person:s", "accepted", ("某某",))

    class G:
        nodes = {"person:h": host, "person:s": short}

        def find(self, name):
            return [host] if name == HOST else []

        def alias_groups(self):
            return [["person:h", "person:s"]]

    assert cm.host_names(HOST, G()) == [HOST, "宿宿", "某某"]


def test_collaborators_are_searched_before_the_roster_so_the_requests_budget_never_starves_them():
    from src.autoslice.community_name_crawler import _selected_members

    roster = _registry()
    pool = cm.with_collaborators(roster, cm.members(["外联某"], roster["members"], [HOST]))
    assert len(pool["members"]) == len(roster["members"]) + 1 and len(roster["members"]) == 20
    assert _selected_members(pool, _config(), None)[0]["entity_id"] == "collab:外联某"
