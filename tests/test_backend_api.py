import os
import sys
import uuid
import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from backend.server import app, db


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


@pytest.fixture(scope="module")
def auth_ctx(client):
    email = f"test_{uuid.uuid4().hex[:10]}@example.com"
    password = "TestPassword123!"
    res = client.post("/api/auth/signup", json={
        "name": "Test Tester",
        "email": email,
        "password": password,
    })
    assert res.status_code == 200, res.text
    data = res.json()
    token = data["token"]
    user_id = data["user"]["id"]
    headers = {"Authorization": f"Bearer {token}"}

    yield {"email": email, "password": password, "token": token, "user_id": user_id, "headers": headers}

    # Cleanup all test records from MongoDB
    import asyncio
    async def cleanup():
        await db.users.delete_many({"id": user_id})
        await db.workouts.delete_many({"user_id": user_id})
        await db.nutrition.delete_many({"user_id": user_id})
        await db.form_checks.delete_many({"user_id": user_id})
        await db.recovery.delete_many({"user_id": user_id})
        await db.coach_msgs.delete_many({"user_id": user_id})
        await db.user_schedule.delete_many({"user_id": user_id})
    try:
        asyncio.run(cleanup())
    except RuntimeError:
        pass


def test_root(client):
    r = client.get("/api/")
    assert r.status_code == 200
    assert r.json() == {"message": "FormFit API"}


def test_auth_flow(client, auth_ctx):
    # Duplicate signup -> 400
    r = client.post("/api/auth/signup", json={
        "name": "Dup", "email": auth_ctx["email"], "password": "x"
    })
    assert r.status_code == 400

    # Wrong password -> 401
    r = client.post("/api/auth/login", json={
        "email": auth_ctx["email"], "password": "wrong"
    })
    assert r.status_code == 401

    # Valid login
    r = client.post("/api/auth/login", json={
        "email": auth_ctx["email"], "password": auth_ctx["password"]
    })
    assert r.status_code == 200
    assert "token" in r.json()

    # /auth/me unauthorized
    assert client.get("/api/auth/me").status_code == 401

    # /auth/me authorized
    r = client.get("/api/auth/me", headers=auth_ctx["headers"])
    assert r.status_code == 200
    assert r.json()["email"] == auth_ctx["email"]


def test_profile_and_targets(client, auth_ctx):
    h = auth_ctx["headers"]
    r = client.put("/api/profile", headers=h, json={
        "height_cm": 178,
        "weight_kg": 76,
        "body_fat_percent": 14,
        "age": 27,
        "sex": "male",
        "goal": "maintain",
    })
    assert r.status_code == 200
    u = r.json()
    assert u["height_cm"] == 178
    assert u["weight_kg"] == 76

    r = client.get("/api/nutrition/targets", headers=h)
    assert r.status_code == 200
    t = r.json()
    assert t["ok"] is True
    assert t["calorie_target"] > 0

    r = client.put("/api/nutrition/goal", headers=h, json={"goal": "cut"})
    assert r.status_code == 200
    assert r.json()["goal"] == "cut"

    r = client.put("/api/nutrition/targets", headers=h, json={"calorie_target": 2100})
    assert r.status_code == 200
    assert r.json()["override"] is True
    assert r.json()["calorie_target"] == 2100

    r = client.put("/api/nutrition/targets", headers=h, json={"reset": True})
    assert r.status_code == 200
    assert r.json()["override"] is False


def test_exercises_and_splits(client, auth_ctx):
    r = client.get("/api/exercises")
    assert r.status_code == 200
    exs = r.json()
    assert len(exs) >= 25

    r = client.get("/api/exercises?muscle=Legs&beginner=true")
    assert r.status_code == 200
    assert all(e["muscle_group"] == "Legs" and e["beginner_friendly"] for e in r.json())

    r = client.get("/api/exercises/sq")
    assert r.status_code == 200
    assert r.json()["id"] == "sq"

    assert client.get("/api/exercises/does_not_exist").status_code == 404

    for sp in ["push_pull_legs", "upper_lower", "bro", "four_day", "full_body", "custom"]:
        r = client.get(f"/api/splits/{sp}")
        assert r.status_code == 200
        assert len(r.json()) == 7

    r = client.post("/api/splits/select", headers=auth_ctx["headers"], json={"split": "upper_lower", "days_per_week": 4})
    assert r.status_code == 200
    assert r.json()["ok"] is True


def test_workouts_analytics_score(client, auth_ctx):
    h = auth_ctx["headers"]
    r = client.post("/api/workouts", headers=h, json={
        "split_day": "Push",
        "exercises": [{"id": "bp", "sets": 4}, {"id": "op", "sets": 3}],
        "duration_min": 45,
        "calories_burned": 320,
    })
    assert r.status_code == 200
    assert r.json()["split_day"] == "Push"

    r = client.get("/api/workouts", headers=h)
    assert r.status_code == 200
    assert len(r.json()) >= 1

    assert client.get("/api/analytics/heatmap", headers=h).status_code == 200
    ma = client.get("/api/analytics/muscle-activation", headers=h)
    assert ma.status_code == 200
    assert ma.json()["Chest"] > 0

    pl = client.get("/api/analytics/plateau", headers=h)
    assert pl.status_code == 200
    assert "projected" in pl.json()

    fs = client.get("/api/fitness-score", headers=h)
    assert fs.status_code == 200
    assert "total" in fs.json()


def test_nutrition_log_and_delete(client, auth_ctx):
    h = auth_ctx["headers"]
    r = client.post("/api/nutrition/log-food", headers=h, json={
        "name": "Test Oats",
        "calories": 350,
        "protein": 15,
        "carbs": 55,
        "fats": 7,
        "portion": "1 bowl",
    })
    assert r.status_code == 200
    meal_time = r.json()["meal"]["time"]

    r = client.get("/api/nutrition/today", headers=h)
    assert r.status_code == 200
    assert r.json()["calories"] >= 350

    from datetime import datetime, timezone
    today = datetime.now(timezone.utc).date().isoformat()
    r = client.post("/api/nutrition/delete-meal", headers=h, json={
        "date": today, "name": "Test Oats", "time": meal_time
    })
    assert r.status_code == 200
    assert r.json()["removed"] == 1


def test_form_recovery_achievements_coach_pose(client, auth_ctx):
    h = auth_ctx["headers"]
    r = client.post("/api/form-check", headers=h, json={
        "exercise_id": "bp", "rep_scores": [92, 95], "avg_score": 93.5, "issues": []
    })
    assert r.status_code == 200
    assert len(client.get("/api/form-check/history", headers=h).json()) >= 1

    r = client.post("/api/recovery", headers=h, json={"soreness": 3, "sleep_hours": 8, "energy": 8})
    assert r.status_code == 200
    assert r.json()["recommendation"] in ("Full", "Moderate", "Light")
    latest_rec = client.get("/api/recovery/latest", headers=h)
    assert latest_rec.status_code == 200
    assert latest_rec.json()["recommendation"] == r.json()["recommendation"]
    assert "score" in latest_rec.json()

    ach = client.get("/api/achievements", headers=h).json()
    unlocked_ids = {a["id"] for a in ach if a["unlocked"]}
    assert "first_workout" in unlocked_ids
    assert "form_90" in unlocked_ids
    assert "score_75" in unlocked_ids

    sid = f"sess_{uuid.uuid4().hex[:8]}"
    r = client.post("/api/coach/chat", headers=h, json={"session_id": sid, "message": "How is my squat form?"})
    assert r.status_code == 200
    assert len(r.json()["reply"]) > 10
    hist = client.get(f"/api/coach/history/{sid}", headers=h).json()
    assert len(hist) == 2

    pv = client.get("/api/pose-view")
    assert pv.status_code == 200
    assert "<html" in pv.text.lower() or "<!doctype html" in pv.text.lower()
