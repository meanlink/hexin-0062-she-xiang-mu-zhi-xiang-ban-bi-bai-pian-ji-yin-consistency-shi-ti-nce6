"""备用片路由的 HTTP 层测试（不依赖 PostgreSQL/Redis）。"""
import threading

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core import access, errors
from domain import spare_routes
from domain.spare_store import MemorySpareStore



def _build_client(store: MemorySpareStore) -> TestClient:
    app = FastAPI()
    errors.install(app)
    app.include_router(spare_routes.router)

    fake_user = {"id": 1, "username": "t", "role": "admin"}
    # 所有 allow(...) 闭包都通过 Depends(identity) 取用户；覆盖 identity 即整体放行
    app.dependency_overrides[access.identity] = lambda: fake_user

    # 让路由使用本测试隔离的 store 实例
    import domain.spare_service as service

    service.backend = store
    return TestClient(app)


@pytest.fixture
def client():
    store = MemorySpareStore(apply_timeout=5)
    return _build_client(store)


def _body(role, clamp, points, round_no=1, key=None, limit=8.0):
    payload = {
        "spare_set_code": "SP-DEMO", "round_no": round_no, "class_role": role,
        "clamp_id": clamp, "bass_delta_points": points, "bass_limit_points": limit,
    }
    if key:
        payload["idempotency_key"] = key
    return payload


def test_apply_and_query_by_clamp_full_flow(client):
    barrier = threading.Barrier(3)
    responses = []

    def post(payload):
        barrier.wait()
        r = client.post("/spare-loans/applications", json=payload)
        assert r.status_code == 201, r.text
        responses.append(r.json())

    threads = [
        threading.Thread(target=post, args=(_body("morning", "CL-M", 5.0),)),
        threading.Thread(target=post, args=(_body("evening_a", "CL-A", 6.0),)),
        threading.Thread(target=post, args=(_body("evening_b", "CL-B", 7.0),)),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)

    by_role = {r["class_role"]: r for r in responses}
    assert set(by_role) == {"morning", "evening_a", "evening_b"}
    assert by_role["morning"]["decision"] == "granted"
    assert by_role["morning"]["granted_pieces"] == ["left", "right"]

    # 按夹座查资格与借片结果
    got = client.get("/spare-loans/rounds/SP-DEMO/1/clamps/CL-A").json()
    assert got["eligible"] is True and got["decision"] == "empty"
    assert got["bass_delta_points"] == 6.0 and got["bass_limit_points"] == 8.0

    overview = client.get("/spare-loans/rounds/SP-DEMO/1").json()
    assert len(overview["applications"]) == 3


def test_limit_inclusive_and_over_limit_excluded(client):
    # 8.0 压线：合格；8.1 超一点：不合格
    client.post("/spare-loans/applications",
                json=_body("morning", "CL-M", 8.1, round_no=2))
    client.post("/spare-loans/applications",
                json=_body("evening_a", "CL-A", 8.0, round_no=2))
    client.post("/spare-loans/applications",
                json=_body("evening_b", "CL-B", 7.9, round_no=2))

    m = client.get("/spare-loans/rounds/SP-DEMO/2/clamps/CL-M").json()
    a = client.get("/spare-loans/rounds/SP-DEMO/2/clamps/CL-A").json()
    b = client.get("/spare-loans/rounds/SP-DEMO/2/clamps/CL-B").json()
    assert m["eligible"] is False and m["ineligible_reason"] == "bass_delta_over_limit"
    assert m["decision"] == "ineligible"
    assert a["eligible"] is True and a["granted_pieces"] == ["left"]
    assert b["eligible"] is True and b["granted_pieces"] == ["right"]


def test_retry_with_same_idempotency_key_is_stable(client):
    first = client.post(
        "/spare-loans/applications",
        json=_body("morning", "CL-M", 5.0, round_no=3, key="stable-key-0001"),
    ).json()
    client.post("/spare-loans/applications", json=_body("evening_a", "CL-A", 5, 3))
    client.post("/spare-loans/applications", json=_body("evening_b", "CL-B", 5, 3))
    retry = client.post(
        "/spare-loans/applications",
        json=_body("morning", "CL-M-CHANGED", 2.0, round_no=3, key="stable-key-0001"),
    )
    assert retry.status_code == 201
    assert retry.json()["id"] == first["id"]
    assert retry.json()["clamp_id"] == "CL-M"
    assert retry.json()["decision"] == "granted"


def test_validation_errors(client):
    bad_measure = {
        "spare_set_code": "SP-DEMO", "round_no": 1, "class_role": "morning",
        "clamp_id": "C", "bass_delta": 0.05, "bass_delta_points": 5.0,
    }
    assert client.post("/spare-loans/applications", json=bad_measure).status_code == 422
    bad_role = {
        "spare_set_code": "SP-DEMO", "round_no": 1, "class_role": "night",
        "clamp_id": "C", "bass_delta": 0.05,
    }
    assert client.post("/spare-loans/applications", json=bad_role).status_code == 422


def test_missing_application_returns_404(client):
    assert client.get("/spare-loans/rounds/SP-DEMO/99/clamps/NOPE").status_code == 404


def test_register_and_list_spare_sets(client):
    created = client.post("/spare-loans/sets", json={
        "code": "SP-NEW", "left_piece": "NL", "right_piece": "NR",
    })
    assert created.status_code == 201
    # 重复 code 冲突
    dup = client.post("/spare-loans/sets", json={
        "code": "SP-NEW", "left_piece": "NL2", "right_piece": "NR2",
    })
    assert dup.status_code == 409
    # 左右同片被契约拒绝
    same = client.post("/spare-loans/sets", json={
        "code": "SP-X", "left_piece": "SAME", "right_piece": "SAME",
    })
    assert same.status_code == 422
    codes = {s["code"] for s in client.get("/spare-loans/sets").json()}
    assert "SP-NEW" in codes
