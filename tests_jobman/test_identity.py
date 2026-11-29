import subprocess
import sys
import uuid

from jobman.model import JobPosting, content_hash, posting_id, posting_key, raw_content_hash
from jobman.model.identity import JOBMAN_NAMESPACE_UUID


def _posting(**overrides: object) -> JobPosting:
    data: dict[str, object] = {
        "source": "greenhouse",
        "namespace": "bitmovin",
        "external_id": "4012345",
        "title": "Engineer",
        "hiring_organization": {"name": "Bitmovin"},
        "url": "https://job-boards.greenhouse.io/bitmovin/jobs/4012345",
        "employment_types": ["FULL_TIME", "PART_TIME", "INTERN", "CONTRACTOR"],
    }
    data.update(overrides)
    return JobPosting.model_validate(data)


def test_posting_key_board_scope() -> None:
    assert posting_key("greenhouse", "bitmovin", "4012345") == "greenhouse:bitmovin:4012345"


def test_posting_key_source_scope_has_empty_namespace() -> None:
    assert posting_key("adzuna", "", "4987654321") == "adzuna::4987654321"


def test_posting_id_is_uuid5_of_the_key() -> None:
    key = "greenhouse:bitmovin:4012345"
    assert posting_id(key) == uuid.uuid5(JOBMAN_NAMESPACE_UUID, key)
    assert posting_id(key).version == 5
    assert posting_id(key) == posting_id(key)
    assert posting_id(key) != posting_id("greenhouse:bitmovin:4012346")


def test_posting_id_golden_value() -> None:
    # Fixed forever: changing the namespace would re-key every stored posting.
    assert str(JOBMAN_NAMESPACE_UUID) == "db78bac9-0b41-4110-b075-dc8e1725fe11"
    assert posting_id("greenhouse:bitmovin:4012345") == uuid.UUID("abe722eb-a660-5095-bfc5-02da446b11de")


def test_content_hash_is_stable_and_detects_changes() -> None:
    assert content_hash(_posting()) == content_hash(_posting())
    assert len(content_hash(_posting())) == 64
    assert content_hash(_posting()) != content_hash(_posting(title="Senior Engineer"))
    assert content_hash(_posting()) != content_hash(_posting(description_text="new"))


def test_content_hash_ignores_set_order() -> None:
    reordered = _posting(employment_types=["CONTRACTOR", "INTERN", "PART_TIME", "FULL_TIME"])
    assert content_hash(reordered) == content_hash(_posting())


def test_content_hash_independent_of_hash_seed() -> None:
    code = (
        "from tests_jobman.test_identity import _posting;"
        "from jobman.model import content_hash;"
        "print(content_hash(_posting()))"
    )
    digests = {
        subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True,
            text=True,
            check=True,
            env={"PYTHONHASHSEED": seed, "PATH": ""},
        ).stdout.strip()
        for seed in ("1", "2", "3")
    }
    assert digests == {content_hash(_posting())}


def test_raw_content_hash_ignores_key_order() -> None:
    assert raw_content_hash({"a": 1, "b": [1, 2]}) == raw_content_hash({"b": [1, 2], "a": 1})
    assert raw_content_hash({"a": 1}) != raw_content_hash({"a": 2})
