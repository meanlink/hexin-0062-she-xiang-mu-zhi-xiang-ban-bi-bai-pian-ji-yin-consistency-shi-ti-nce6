"""内存存储后端的并发、幂等与互斥测试。"""
import threading

import pytest

from domain import spare_policy
from domain.spare_store import MemorySpareStore

SET = "SP-TEST"


def _send(store, round_no, role, clamp, points=5.0, key=None):
    eligible, reason = spare_policy.evaluate_eligibility(points / 100, 0.08)
    return store.apply(
        spare_set_code=SET, round_no=round_no, class_role=role, clamp_id=clamp,
        bass_delta=points / 100, bass_limit=0.08, eligible=eligible,
        ineligible_reason=reason, idempotency_key=key,
    )


@pytest.fixture
def store():
    return MemorySpareStore(apply_timeout=0.5)


def test_round_blocks_until_three_applications_then_decides(store):
    barrier = threading.Barrier(3)
    results = []

    def worker(role, clamp):
        barrier.wait()
        results.append(_send(store, 1, role, clamp))

    threads = [
        threading.Thread(target=worker, args=("morning", "C-M")),
        threading.Thread(target=worker, args=("evening_a", "C-A")),
        threading.Thread(target=worker, args=("evening_b", "C-B")),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5)

    assert all(t.is_alive() is False for t in threads)
    by_role = {r["class_role"]: r for r in results}
    assert by_role["morning"]["decision"] == "granted"
    assert set(by_role["morning"]["granted_pieces"]) == {"left", "right"}
    assert by_role["evening_a"]["decision"] == "empty"
    assert by_role["evening_b"]["decision"] == "empty"


def test_retry_same_class_returns_same_application_and_never_changes(store):
    first = _send(store, 2, "morning", "C-1", key="key-morning-001")
    _send(store, 2, "evening_a", "C-2")
    _send(store, 2, "evening_b", "C-3")
    # 模拟回执丢失：同班、同键、甚至换了夹座号/读数重试，都必须返回原记录
    retry = _send(store, 2, "morning", "C-OTHER", points=1.0, key="key-morning-001")
    retry_after = _send(store, 2, "morning", "C-OTHER", key="key-morning-001")

    assert retry["id"] == first["id"] == retry_after["id"]
    assert retry_after["clamp_id"] == "C-1"  # 首条申请不被重试改写
    assert retry_after["decision"] == "granted"


def test_idempotency_key_retry_does_not_reassign_class(store):
    _send(store, 3, "morning", "C-M")
    _send(store, 3, "evening_a", "C-A", key="idem-A-xyz")
    # 晚课 B 尚未建立自己的申请，却拿着 A 的回执键重试：
    # 必须返回 A 的那条记录，不能新建 B 的申请、不能换班
    replay = _send(store, 3, "evening_b", "C-B", key="idem-A-xyz")
    assert replay["class_role"] == "evening_a"
    assert replay["clamp_id"] == "C-A"
    # 之后 B 用自己的身份正常申请，拿到的是独立记录
    _send(store, 3, "evening_b", "C-B", key="idem-B-own-key")
    rows = store.list_round(spare_set_code=SET, round_no=3)
    assert {r["class_role"] for r in rows} == {"morning", "evening_a", "evening_b"}
    b = store.get(spare_set_code=SET, round_no=3, clamp_id="C-B")
    assert b["class_role"] == "evening_b"


def test_over_limit_application_is_ineligible_and_others_still_equipped(store):
    _send(store, 4, "morning", "C-M", points=8.5)          # 超一点
    _send(store, 4, "evening_a", "C-A", points=8.0)       # 压线合格
    b = _send(store, 4, "evening_b", "C-B", points=7.0)
    m = store.get(spare_set_code=SET, round_no=4, clamp_id="C-M")
    a = store.get(spare_set_code=SET, round_no=4, clamp_id="C-A")

    assert m["eligible"] is False and m["decision"] == "ineligible"
    assert a["eligible"] is True and a["decision"] == "granted"
    assert a["granted_pieces"] == ["left"]
    assert b["decision"] == "granted" and b["granted_pieces"] == ["right"]
    # 两片各只许诺一次
    rows = store.list_round(spare_set_code=SET, round_no=4)
    granted = [p for r in rows for p in r["granted_pieces"]]
    assert sorted(granted) == ["left", "right"]


def test_concurrent_duplicate_applications_create_one_row(store):
    errors = []
    barrier = threading.Barrier(5)

    def hammer():
        barrier.wait()
        try:
            _send(store, 5, "morning", "C-M", key="same-key-12345")
        except Exception as exc:  # pragma: no cover - 失败时暴露
            errors.append(exc)

    threads = [threading.Thread(target=hammer) for _ in range(5)]
    for t in threads:
        t.start()
    # 补齐另外两班，保证轮次裁决
    _send(store, 5, "evening_a", "C-A")
    _send(store, 5, "evening_b", "C-B")
    for t in threads:
        t.join(timeout=5)

    assert not errors
    rows = store.list_round(spare_set_code=SET, round_no=5)
    morning_rows = [r for r in rows if r["class_role"] == "morning"]
    assert len(morning_rows) == 1


def test_thirty_two_rounds_each_three_concurrent_classes(store):
    for round_no in range(1, 33):
        barrier = threading.Barrier(3)
        outcomes = []

        def worker(role, clamp):
            barrier.wait()
            outcomes.append(_send(store, round_no, role, clamp))

        ts = [
            threading.Thread(target=worker, args=("morning", f"R{round_no}-M")),
            threading.Thread(target=worker, args=("evening_a", f"R{round_no}-A")),
            threading.Thread(target=worker, args=("evening_b", f"R{round_no}-B")),
        ]
        for t in ts:
            t.start()
        for t in ts:
            t.join(timeout=5)
        rows = store.list_round(spare_set_code=SET, round_no=round_no)
        granted = [p for r in rows for p in r["granted_pieces"]]
        # 每轮至少配齐一个班，且无片被许诺两次
        assert rows and sum(1 for r in rows if r["decision"] == "granted") >= 1
        assert len(granted) == len(set(granted))
