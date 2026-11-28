from fastapi import FastAPI, APIRouter, HTTPException, Depends, Header
from fastapi.responses import HTMLResponse
from dotenv import load_dotenv
from starlette.middleware.cors import CORSMiddleware
from motor.motor_asyncio import AsyncIOMotorClient
import os
import logging
import uuid
import bcrypt
import jwt
import base64
import json
import httpx
from pathlib import Path
from pydantic import BaseModel, Field, EmailStr
from typing import List, Optional, Any, Dict
from datetime import datetime, timezone, timedelta
ROOT_DIR = Path(__file__).parent
load_dotenv(ROOT_DIR / ".env")

mongo_url = os.environ["MONGO_URL"]
client = AsyncIOMotorClient(mongo_url)
db = client[os.environ["DB_NAME"]]

JWT_SECRET = os.environ.get("JWT_SECRET", "dev-secret")
EMERGENT_LLM_KEY = os.environ.get("EMERGENT_LLM_KEY", "")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")

app = FastAPI()
api = APIRouter(prefix="/api")

# ---------- Models ----------
def now_utc():
    return datetime.now(timezone.utc).isoformat()

class SignUpReq(BaseModel):
    name: str
    email: EmailStr
    password: str

class LoginReq(BaseModel):
    email: EmailStr
    password: str

class ProfileUpdate(BaseModel):
    height_cm: Optional[float] = None
    weight_kg: Optional[float] = None
    body_fat_percent: Optional[float] = None
    age: Optional[int] = None
    sex: Optional[str] = None
    current_split: Optional[str] = None
    goal: Optional[str] = None  # cut / maintain / bulk

class WorkoutIn(BaseModel):
    split_day: str
    exercises: List[Dict[str, Any]] = []
    duration_min: int = 0
    calories_burned: int = 0
    notes: Optional[str] = None

class NutritionMeal(BaseModel):
    name: str
    calories: int
    protein: float = 0
    carbs: float = 0
    fats: float = 0
    time: Optional[str] = None

class NutritionIn(BaseModel):
    date: str
    meals: List[NutritionMeal] = []
    water_ml: int = 0

class FormCheckIn(BaseModel):
    exercise_id: str
    rep_scores: List[float] = []
    avg_score: float = 0
    issues: List[str] = []

class RecoveryIn(BaseModel):
    soreness: int  # 1-10
    sleep_hours: float
    energy: int  # 1-10

class ChatReq(BaseModel):
    session_id: str
    message: str

class SplitReq(BaseModel):
    split: str  # push_pull_legs, upper_lower, bro, four_day, full_body, custom
    days_per_week: Optional[int] = None

class GoogleSessionReq(BaseModel):
    session_id: str  # from emergent auth redirect

class FoodScanReq(BaseModel):
    image_base64: str

class FoodLogReq(BaseModel):
    name: str
    calories: int
    protein: float = 0
    carbs: float = 0
    fats: float = 0
    portion: Optional[str] = None

class DeleteMealReq(BaseModel):
    date: str  # yyyy-mm-dd
    name: str
    time: Optional[str] = None

class GoalReq(BaseModel):
    goal: str  # cut / maintain / bulk

class TargetsOverrideReq(BaseModel):
    calorie_target: Optional[int] = None
    protein_target: Optional[int] = None
    carbs_target: Optional[int] = None
    fats_target: Optional[int] = None
    reset: bool = False

# ---------- Auth ----------
def hash_pw(p: str) -> str:
    return bcrypt.hashpw(p.encode(), bcrypt.gensalt()).decode()

def verify_pw(p: str, h: str) -> bool:
    try:
        return bcrypt.checkpw(p.encode(), h.encode())
    except Exception:
        return False

def make_token(uid: str) -> str:
    return jwt.encode({"uid": uid, "exp": datetime.now(timezone.utc) + timedelta(days=30)}, JWT_SECRET, algorithm="HS256")

async def get_user(authorization: Optional[str] = Header(None)) -> dict:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "Missing token")
    tok = authorization.split(" ", 1)[1]
    try:
        payload = jwt.decode(tok, JWT_SECRET, algorithms=["HS256"])
    except Exception:
        raise HTTPException(401, "Invalid token")
    user = await db.users.find_one({"id": payload["uid"]}, {"_id": 0, "password_hash": 0})
    if not user:
        raise HTTPException(401, "User not found")
    return user

def user_public(u: dict) -> dict:
    return {k: v for k, v in u.items() if k not in ("_id", "password_hash")}

# ---------- Routes ----------
@api.get("/")
async def root():
    return {"message": "FormFit API"}

@api.post("/auth/signup")
async def signup(body: SignUpReq):
    existing = await db.users.find_one({"email": body.email.lower()})
    if existing:
        raise HTTPException(400, "Email already registered")
    uid = str(uuid.uuid4())
    doc = {
        "id": uid,
        "name": body.name,
        "email": body.email.lower(),
        "password_hash": hash_pw(body.password),
        "height_cm": None, "weight_kg": None, "body_fat_percent": None,
        "age": None, "sex": None, "current_split": "push_pull_legs",
        "goal": "maintain",
        "streak": 0,
        "created_at": now_utc(),
    }
    await db.users.insert_one(doc)
    return {"token": make_token(uid), "user": user_public(doc)}

@api.post("/auth/login")
async def login(body: LoginReq):
    u = await db.users.find_one({"email": body.email.lower()})
    if not u or not verify_pw(body.password, u.get("password_hash", "")):
        raise HTTPException(401, "Invalid credentials")
    return {"token": make_token(u["id"]), "user": user_public(u)}

@api.get("/auth/me")
async def me(user=Depends(get_user)):
    return user

@api.put("/profile")
async def update_profile(body: ProfileUpdate, user=Depends(get_user)):
    upd = {k: v for k, v in body.model_dump().items() if v is not None}
    if upd:
        await db.users.update_one({"id": user["id"]}, {"$set": upd})
    u = await db.users.find_one({"id": user["id"]}, {"_id": 0, "password_hash": 0})
    return u

def _media(slug: str, yt: str) -> dict:
    """Free Exercise DB (yuhonas/free-exercise-db) image URLs — 2 frames per exercise."""
    base = "https://raw.githubusercontent.com/yuhonas/free-exercise-db/main/exercises"
    return {
        "image_frames": [f"{base}/{slug}/0.jpg", f"{base}/{slug}/1.jpg"],
        "youtube_query": yt,
    }

# ----- Exercise library (seeded) -----
EXERCISES_SEED = [
    # Compounds
    {"id": "sq", "name": "Barbell Back Squat", "muscle_group": "Legs", "equipment": "Barbell",
     "cues": ["Chest up", "Knees track over toes", "Depth: hip crease below knee"],
     "form_rules": {"exercise": "sq"}, "difficulty": "Advanced", "beginner_friendly": False,
     **_media("Barbell_Squat", "barbell back squat proper form tutorial")},
    {"id": "sq_bw", "name": "Bodyweight Squat", "muscle_group": "Legs", "equipment": "Bodyweight",
     "cues": ["Feet shoulder width", "Sit hips back and down", "Knees track over toes"],
     "form_rules": {"exercise": "sq"}, "difficulty": "Beginner", "beginner_friendly": True,
     **_media("Bodyweight_Squat", "bodyweight squat proper form")},
    {"id": "dl", "name": "Conventional Deadlift", "muscle_group": "Back", "equipment": "Barbell",
     "cues": ["Neutral spine", "Bar over midfoot", "Drive floor away"],
     "form_rules": {"exercise": "dl"}, "difficulty": "Advanced", "beginner_friendly": False,
     **_media("Barbell_Deadlift", "conventional deadlift proper form")},
    {"id": "bp", "name": "Bench Press", "muscle_group": "Chest", "equipment": "Barbell",
     "cues": ["Scapula retracted", "Bar to lower chest", "Wrists stacked"],
     "form_rules": {"exercise": "bp"}, "difficulty": "Intermediate", "beginner_friendly": False,
     **_media("Barbell_Bench_Press_-_Medium_Grip", "bench press proper form")},
    {"id": "pu", "name": "Pull-Up", "muscle_group": "Back", "equipment": "Bodyweight",
     "cues": ["Full hang start", "Chest to bar", "No kipping"],
     "form_rules": {"exercise": "pu"}, "difficulty": "Intermediate", "beginner_friendly": True,
     **_media("Pullups", "pull up proper form tutorial")},
    {"id": "cu_p", "name": "Chin-Up", "muscle_group": "Back", "equipment": "Bodyweight",
     "cues": ["Underhand grip", "Chin over bar", "Controlled negative"],
     "form_rules": {"exercise": "pu"}, "difficulty": "Intermediate", "beginner_friendly": True,
     **_media("Chin-Up", "chin up proper form")},
    {"id": "pu_assist", "name": "Assisted Pull-Up", "muscle_group": "Back", "equipment": "Machine",
     "cues": ["Same form as pull-up", "Use band or machine assist"],
     "form_rules": {"exercise": "pu"}, "difficulty": "Beginner", "beginner_friendly": True,
     **_media("Band_Assisted_Pull-Up", "assisted pull up tutorial")},
    {"id": "pushup", "name": "Push-Up", "muscle_group": "Chest", "equipment": "Bodyweight",
     "cues": ["Body straight — head to heels", "Chest to floor", "Elbows 45°"],
     "form_rules": {"exercise": "pushup"}, "difficulty": "Beginner", "beginner_friendly": True,
     **_media("Pushups", "push up proper form tutorial")},
    {"id": "pu_wall", "name": "Wall Push-Up", "muscle_group": "Chest", "equipment": "Bodyweight",
     "cues": ["Feet ~1m from wall", "Body straight", "Full elbow extension"],
     "form_rules": {"exercise": "pushup"}, "difficulty": "Beginner", "beginner_friendly": True,
     **_media("Decline_Push-Up", "wall push up beginner")},
    {"id": "lg", "name": "Walking Lunge", "muscle_group": "Legs", "equipment": "Dumbbell",
     "cues": ["Vertical torso", "Front knee 90°", "Step long enough"],
     "form_rules": {"exercise": "lg"}, "difficulty": "Beginner", "beginner_friendly": True,
     **_media("Dumbbell_Lunges", "walking lunge proper form")},
    {"id": "lg_bw", "name": "Bodyweight Lunge", "muscle_group": "Legs", "equipment": "Bodyweight",
     "cues": ["Step long", "Front knee tracks toe", "Back knee kisses floor"],
     "form_rules": {"exercise": "lg"}, "difficulty": "Beginner", "beginner_friendly": True,
     **_media("Bodyweight_Walking_Lunge", "bodyweight lunge tutorial")},
    {"id": "op", "name": "Overhead Press", "muscle_group": "Shoulders", "equipment": "Barbell",
     "cues": ["Glutes tight", "Bar path vertical", "Lockout overhead"],
     "form_rules": {"exercise": "op"}, "difficulty": "Intermediate", "beginner_friendly": False,
     **_media("Standing_Military_Press", "overhead press proper form")},
    {"id": "pl", "name": "Plank", "muscle_group": "Core", "equipment": "Bodyweight",
     "cues": ["Neutral spine", "Glutes engaged", "Shoulders over elbows"],
     "form_rules": {"exercise": "pl"}, "difficulty": "Beginner", "beginner_friendly": True,
     **_media("Plank", "plank proper form tutorial")},
    {"id": "rd", "name": "Romanian Deadlift", "muscle_group": "Legs", "equipment": "Barbell",
     "cues": ["Push hips back", "Slight knee bend", "Bar close to legs"],
     "form_rules": {"exercise": "dl"}, "difficulty": "Intermediate", "beginner_friendly": False,
     **_media("Romanian_Deadlift", "romanian deadlift proper form")},
    {"id": "rw", "name": "Barbell Row", "muscle_group": "Back", "equipment": "Barbell",
     "cues": ["Flat back", "Pull to lower ribs", "Elbows tight"],
     "form_rules": {"exercise": "bp"}, "difficulty": "Intermediate", "beginner_friendly": False,
     **_media("Bent_Over_Barbell_Row", "barbell row proper form")},
    {"id": "cu", "name": "Dumbbell Curl", "muscle_group": "Arms", "equipment": "Dumbbell",
     "cues": ["Elbows pinned", "Full contraction", "Slow eccentric"],
     "form_rules": {"exercise": "bp"}, "difficulty": "Beginner", "beginner_friendly": True,
     **_media("Dumbbell_Bicep_Curl", "dumbbell curl proper form")},
    {"id": "tr", "name": "Triceps Pushdown", "muscle_group": "Arms", "equipment": "Cable",
     "cues": ["Elbows fixed", "Full lockout", "Neutral wrist"],
     "form_rules": {"exercise": "bp"}, "difficulty": "Beginner", "beginner_friendly": True,
     **_media("Triceps_Pushdown", "triceps pushdown tutorial")},
    {"id": "hp", "name": "Hip Thrust", "muscle_group": "Legs", "equipment": "Barbell",
     "cues": ["Chin tucked", "Glute squeeze at top", "Ribs down"],
     "form_rules": {"exercise": "sq"}, "difficulty": "Intermediate", "beginner_friendly": False,
     **_media("Barbell_Hip_Thrust", "hip thrust proper form")},
    {"id": "gb", "name": "Glute Bridge", "muscle_group": "Legs", "equipment": "Bodyweight",
     "cues": ["Feet flat", "Squeeze glutes at top", "Ribs down"],
     "form_rules": {"exercise": "sq"}, "difficulty": "Beginner", "beginner_friendly": True,
     **_media("Barbell_Glute_Bridge", "glute bridge proper form")},
    {"id": "sit", "name": "Sit-Up", "muscle_group": "Core", "equipment": "Bodyweight",
     "cues": ["Feet anchored", "Chin off chest", "Controlled descent"],
     "form_rules": {"exercise": "pl"}, "difficulty": "Beginner", "beginner_friendly": True,
     **_media("Sit-Up", "sit up proper form")},
    {"id": "mc", "name": "Mountain Climber", "muscle_group": "Core", "equipment": "Bodyweight",
     "cues": ["Plank position", "Drive knees fast", "Hips level"],
     "form_rules": {"exercise": "pl"}, "difficulty": "Beginner", "beginner_friendly": True,
     **_media("Mountain_Climbers", "mountain climber proper form")},
    {"id": "burp", "name": "Burpee", "muscle_group": "Core", "equipment": "Bodyweight",
     "cues": ["Squat down", "Kick back to plank", "Jump up explosively"],
     "form_rules": {"exercise": "sq"}, "difficulty": "Intermediate", "beginner_friendly": False,
     **_media("Bodyweight_Squat", "burpee proper form tutorial")},
    {"id": "step", "name": "Step-Up", "muscle_group": "Legs", "equipment": "Bodyweight",
     "cues": ["Drive through heel", "Full extension at top", "Control descent"],
     "form_rules": {"exercise": "lg"}, "difficulty": "Beginner", "beginner_friendly": True,
     **_media("Dumbbell_Step_Ups", "step up proper form")},
    {"id": "leg_press", "name": "Leg Press", "muscle_group": "Legs", "equipment": "Machine",
     "cues": ["Feet shoulder width", "Don't lock knees", "Full range"],
     "form_rules": {}, "difficulty": "Beginner", "beginner_friendly": True,
     **_media("Leg_Press", "leg press proper form")},
    {"id": "lat_pd", "name": "Lat Pulldown", "muscle_group": "Back", "equipment": "Machine",
     "cues": ["Chest up", "Pull to upper chest", "Squeeze lats"],
     "form_rules": {}, "difficulty": "Beginner", "beginner_friendly": True,
     **_media("Wide-Grip_Lat_Pulldown", "lat pulldown proper form")},
    {"id": "seated_row", "name": "Seated Cable Row", "muscle_group": "Back", "equipment": "Machine",
     "cues": ["Chest up", "Pull to lower ribs", "Squeeze scaps"],
     "form_rules": {}, "difficulty": "Beginner", "beginner_friendly": True,
     **_media("Seated_Cable_Rows", "seated cable row tutorial")},
    {"id": "leg_curl", "name": "Leg Curl", "muscle_group": "Legs", "equipment": "Machine",
     "cues": ["Full range", "Slow eccentric", "Squeeze hamstrings"],
     "form_rules": {}, "difficulty": "Beginner", "beginner_friendly": True,
     **_media("Lying_Leg_Curls", "leg curl proper form")},
    {"id": "leg_ext", "name": "Leg Extension", "muscle_group": "Legs", "equipment": "Machine",
     "cues": ["Full extension", "Slow eccentric", "Toes up"],
     "form_rules": {}, "difficulty": "Beginner", "beginner_friendly": True,
     **_media("Leg_Extensions", "leg extension proper form")},
    {"id": "calf", "name": "Calf Raise", "muscle_group": "Legs", "equipment": "Machine",
     "cues": ["Full stretch", "Peak contraction", "Slow tempo"],
     "form_rules": {}, "difficulty": "Beginner", "beginner_friendly": True,
     **_media("Standing_Calf_Raises", "calf raise proper form")},
]

@api.get("/exercises")
async def list_exercises(muscle: Optional[str] = None, q: Optional[str] = None, beginner: Optional[bool] = None):
    items = EXERCISES_SEED
    if muscle and muscle.lower() != "all":
        items = [e for e in items if e["muscle_group"].lower() == muscle.lower()]
    if q:
        ql = q.lower()
        items = [e for e in items if ql in e["name"].lower()]
    if beginner:
        items = [e for e in items if e.get("beginner_friendly")]
    return items

@api.get("/exercises/{exercise_id}")
async def get_exercise(exercise_id: str):
    ex = next((e for e in EXERCISES_SEED if e["id"] == exercise_id), None)
    if not ex:
        raise HTTPException(404, "Not found")
    return ex

# ----- Splits -----
# Real templates keyed by (split_name, days_per_week) → list of day dicts
SPLIT_TEMPLATES = {
    ("push_pull_legs", 6): [
        {"day": "Mon", "label": "Push", "exercises": ["bp", "op", "pushup", "tr"]},
        {"day": "Tue", "label": "Pull", "exercises": ["pu", "rw", "lat_pd", "cu"]},
        {"day": "Wed", "label": "Legs", "exercises": ["sq", "dl", "lg", "leg_press", "calf"]},
        {"day": "Thu", "label": "Push", "exercises": ["bp", "op", "pushup", "tr"]},
        {"day": "Fri", "label": "Pull", "exercises": ["pu", "rw", "lat_pd", "cu"]},
        {"day": "Sat", "label": "Legs", "exercises": ["sq", "hp", "lg", "leg_curl", "calf"]},
        {"day": "Sun", "label": "Rest", "exercises": []},
    ],
    ("push_pull_legs", 3): [
        {"day": "Mon", "label": "Push", "exercises": ["bp", "op", "pushup", "tr"]},
        {"day": "Tue", "label": "Rest", "exercises": []},
        {"day": "Wed", "label": "Pull", "exercises": ["pu", "rw", "lat_pd", "cu"]},
        {"day": "Thu", "label": "Rest", "exercises": []},
        {"day": "Fri", "label": "Legs", "exercises": ["sq", "dl", "lg", "leg_press", "calf"]},
        {"day": "Sat", "label": "Rest", "exercises": []},
        {"day": "Sun", "label": "Rest", "exercises": []},
    ],
    ("upper_lower", 4): [
        {"day": "Mon", "label": "Upper A", "exercises": ["bp", "rw", "op", "cu"]},
        {"day": "Tue", "label": "Lower A", "exercises": ["sq", "leg_curl", "calf", "gb"]},
        {"day": "Wed", "label": "Rest", "exercises": []},
        {"day": "Thu", "label": "Upper B", "exercises": ["pu", "pushup", "lat_pd", "tr"]},
        {"day": "Fri", "label": "Lower B", "exercises": ["dl", "lg", "leg_ext", "hp"]},
        {"day": "Sat", "label": "Rest", "exercises": []},
        {"day": "Sun", "label": "Rest", "exercises": []},
    ],
    ("bro", 5): [
        {"day": "Mon", "label": "Chest", "exercises": ["bp", "pushup", "tr"]},
        {"day": "Tue", "label": "Back", "exercises": ["pu", "rw", "lat_pd", "seated_row"]},
        {"day": "Wed", "label": "Legs", "exercises": ["sq", "dl", "leg_press", "leg_curl", "calf"]},
        {"day": "Thu", "label": "Shoulders", "exercises": ["op", "pushup"]},
        {"day": "Fri", "label": "Arms", "exercises": ["cu", "tr", "cu_p"]},
        {"day": "Sat", "label": "Rest", "exercises": []},
        {"day": "Sun", "label": "Rest", "exercises": []},
    ],
    ("four_day", 4): [
        {"day": "Mon", "label": "Chest + Triceps", "exercises": ["bp", "pushup", "tr"]},
        {"day": "Tue", "label": "Back + Biceps", "exercises": ["pu", "rw", "cu"]},
        {"day": "Wed", "label": "Rest", "exercises": []},
        {"day": "Thu", "label": "Legs", "exercises": ["sq", "dl", "lg", "calf"]},
        {"day": "Fri", "label": "Shoulders + Core", "exercises": ["op", "pl", "sit"]},
        {"day": "Sat", "label": "Rest", "exercises": []},
        {"day": "Sun", "label": "Rest", "exercises": []},
    ],
    ("full_body", 3): [
        {"day": "Mon", "label": "Full Body", "exercises": ["sq", "bp", "rw"]},
        {"day": "Tue", "label": "Rest", "exercises": []},
        {"day": "Wed", "label": "Full Body", "exercises": ["dl", "op", "pu"]},
        {"day": "Thu", "label": "Rest", "exercises": []},
        {"day": "Fri", "label": "Full Body", "exercises": ["sq", "bp", "rw"]},
        {"day": "Sat", "label": "Rest", "exercises": []},
        {"day": "Sun", "label": "Rest", "exercises": []},
    ],
    ("custom", 3): [
        {"day": "Mon", "label": "Custom A", "exercises": ["sq_bw", "pushup", "pl"]},
        {"day": "Tue", "label": "Rest", "exercises": []},
        {"day": "Wed", "label": "Custom B", "exercises": ["lg_bw", "pu_assist", "sit"]},
        {"day": "Thu", "label": "Rest", "exercises": []},
        {"day": "Fri", "label": "Custom C", "exercises": ["gb", "cu", "mc"]},
        {"day": "Sat", "label": "Rest", "exercises": []},
        {"day": "Sun", "label": "Rest", "exercises": []},
    ],
}

SPLIT_DEFAULT_DAYS = {"push_pull_legs": 6, "upper_lower": 4, "bro": 5, "four_day": 4, "full_body": 3, "custom": 3}

def _split_template(split: str, days: Optional[int] = None):
    if split not in SPLIT_DEFAULT_DAYS:
        return None
    d = days or SPLIT_DEFAULT_DAYS[split]
    if (split, d) in SPLIT_TEMPLATES:
        return SPLIT_TEMPLATES[(split, d)]
    return SPLIT_TEMPLATES.get((split, SPLIT_DEFAULT_DAYS[split]))

@api.get("/splits/{split}")
async def get_split(split: str, days: Optional[int] = None):
    tpl = _split_template(split, days)
    if not tpl:
        raise HTTPException(404, "Split not found")
    ex_map = {e["id"]: e for e in EXERCISES_SEED}
    out = []
    for d in tpl:
        out.append({
            "day": d["day"], "label": d["label"],
            "exercises": [{"id": ex_map[eid]["id"], "name": ex_map[eid]["name"],
                           "sets": 4, "reps": "8-10", "rest_sec": 90,
                           "muscle_group": ex_map[eid]["muscle_group"]}
                          for eid in d["exercises"] if eid in ex_map]
        })
    return out

@api.post("/splits/select")
async def select_split(body: SplitReq, user=Depends(get_user)):
    if body.split not in SPLIT_DEFAULT_DAYS and body.split != "custom":
        raise HTTPException(400, "Invalid split")
    days = getattr(body, "days_per_week", None)
    upd = {"current_split": body.split}
    if days:
        upd["days_per_week"] = days
    await db.users.update_one({"id": user["id"]}, {"$set": upd})
    # Clear cached schedule (Weekly Calendar always pulls from /splits/:s)
    await db.user_schedule.delete_many({"user_id": user["id"]})
    return {"ok": True, "current_split": body.split, "days_per_week": days}

# ----- Workouts -----
@api.post("/workouts")
async def create_workout(body: WorkoutIn, user=Depends(get_user)):
    wid = str(uuid.uuid4())
    doc = {"id": wid, "user_id": user["id"], "date": now_utc(), **body.model_dump()}
    await db.workouts.insert_one(doc)
    # streak
    await db.users.update_one({"id": user["id"]}, {"$inc": {"streak": 1}})
    return {k: v for k, v in doc.items() if k != "_id"}

@api.get("/workouts")
async def list_workouts(user=Depends(get_user)):
    items = await db.workouts.find({"user_id": user["id"]}, {"_id": 0}).sort("date", -1).to_list(200)
    return items

# ----- Nutrition -----
@api.post("/nutrition")
async def log_nutrition(body: NutritionIn, user=Depends(get_user)):
    doc = {"id": str(uuid.uuid4()), "user_id": user["id"], **body.model_dump()}
    await db.nutrition.insert_one(doc)
    return {k: v for k, v in doc.items() if k != "_id"}

@api.get("/nutrition/today")
async def nutrition_today(user=Depends(get_user)):
    today = datetime.now(timezone.utc).date().isoformat()
    items = await db.nutrition.find({"user_id": user["id"], "date": today}, {"_id": 0}).to_list(50)
    calories = sum(sum(m["calories"] for m in it.get("meals", [])) for it in items)
    protein = sum(sum(m.get("protein", 0) for m in it.get("meals", [])) for it in items)
    carbs = sum(sum(m.get("carbs", 0) for m in it.get("meals", [])) for it in items)
    fats = sum(sum(m.get("fats", 0) for m in it.get("meals", [])) for it in items)
    water = sum(it.get("water_ml", 0) for it in items)
    meals = [m for it in items for m in it.get("meals", [])]
    return {"calories": calories, "protein": protein, "carbs": carbs, "fats": fats,
            "water_ml": water, "meals": meals}

# ----- Form Check -----
@api.post("/form-check")
async def log_form(body: FormCheckIn, user=Depends(get_user)):
    doc = {"id": str(uuid.uuid4()), "user_id": user["id"], "timestamp": now_utc(), **body.model_dump()}
    await db.form_checks.insert_one(doc)
    return {k: v for k, v in doc.items() if k != "_id"}

@api.get("/form-check/history")
async def form_history(user=Depends(get_user)):
    items = await db.form_checks.find({"user_id": user["id"]}, {"_id": 0}).sort("timestamp", -1).to_list(50)
    return items

# ----- Recovery -----
@api.post("/recovery")
async def log_recovery(body: RecoveryIn, user=Depends(get_user)):
    score = (body.sleep_hours * 10 + body.energy * 5 - body.soreness * 3) / 2
    if score >= 40:
        rec = "Full"
    elif score >= 25:
        rec = "Moderate"
    else:
        rec = "Light"
    doc = {
        "id": str(uuid.uuid4()),
        "user_id": user["id"],
        "date": now_utc(),
        "recommendation": rec,
        "score": round(score, 1),
        **body.model_dump(),
    }
    await db.recovery.insert_one(doc)
    return {"recommendation": rec, "score": round(score, 1)}

@api.get("/recovery/latest")
async def latest_recovery(user=Depends(get_user)):
    item = await db.recovery.find_one({"user_id": user["id"]}, {"_id": 0}, sort=[("date", -1)])
    return item or {}

# ----- Fitness Score -----
def _body_comp_score(bf_pct: Optional[float], sex: str, age: Optional[int]) -> tuple[float, bool]:
    """Score body composition from body-fat % against sex/age-adjusted athletic ranges.
    Returns (score, sufficient_data). Never penalises based on BMI."""
    if bf_pct is None:
        return 70.0, False  # neutral default
    s = (sex or "male").lower()
    # Athletic bands (score = 100 in range, taper outside)
    if s == "male":
        athletic = (10, 15)   # lean athletic
        healthy  = (8, 20)    # broader healthy
        essential = 5
    else:
        athletic = (18, 24)
        healthy  = (16, 28)
        essential = 12
    # Age adjustment: shift bands +0.5% per decade over 30
    if age and age > 30:
        shift = min(4.0, (age - 30) / 10.0 * 1.5)
        athletic = (athletic[0] + shift, athletic[1] + shift)
        healthy  = (healthy[0] + shift, healthy[1] + shift)

    if athletic[0] <= bf_pct <= athletic[1]:
        return 100.0, True
    # Within broader healthy band → 80-95
    if healthy[0] <= bf_pct <= healthy[1]:
        # distance from athletic band
        d = min(abs(bf_pct - athletic[0]), abs(bf_pct - athletic[1]))
        return round(max(80.0, 100.0 - d * 3.5), 1), True
    # Below essential — penalise heavily (unhealthy)
    if bf_pct < essential:
        return round(max(30.0, 60.0 - (essential - bf_pct) * 4), 1), True
    # Below healthy band but above essential — taper down from healthy floor
    if bf_pct < healthy[0]:
        under = healthy[0] - bf_pct
        return round(max(50.0, 78.0 - under * 4), 1), True
    # Above healthy — taper down but never zero
    over = bf_pct - healthy[1]
    return round(max(30.0, 78.0 - over * 2.5), 1), True

def _frame_score(height_cm: Optional[float], weight_kg: Optional[float], bf_pct: Optional[float]) -> tuple[float, bool]:
    """Frame & structure — proportional healthy-weight range, NOT raw BMI.
    Uses body-fat-adjusted lean mass to reward muscular builds."""
    if not height_cm or not weight_kg:
        return 70.0, False
    h_m = height_cm / 100.0
    # Healthy weight range for height (BMI 19-25 as a range, not a point)
    healthy_min = 19 * h_m * h_m
    healthy_max = 25 * h_m * h_m
    # If we know BF, adjust upper bound up for muscular builds
    if bf_pct is not None and bf_pct < 18:
        healthy_max += 6  # muscular allowance
    if healthy_min <= weight_kg <= healthy_max:
        return 95.0, True
    # Outside — taper
    if weight_kg < healthy_min:
        d = healthy_min - weight_kg
        return round(max(60.0, 95.0 - d * 2), 1), True
    d = weight_kg - healthy_max
    return round(max(45.0, 95.0 - d * 1.8), 1), True

def _strength_score(workouts_count: int) -> tuple[float, bool]:
    if workouts_count <= 0:
        return 70.0, False  # neutral until enough data
    if workouts_count < 5:
        return 72.0, False  # still not enough
    return min(100.0, 60 + workouts_count * 3), True

def _consistency_score(streak: int, workouts_count: int) -> tuple[float, bool]:
    if workouts_count < 3:
        return 70.0, False
    return min(100.0, 55 + streak * 4 + workouts_count), True

def _form_score(forms: list) -> tuple[float, bool]:
    if not forms:
        return 70.0, False
    avg = sum(f.get("avg_score", 0) for f in forms) / len(forms)
    return round(avg, 1), True

@api.get("/fitness-score")
async def fitness_score(user=Depends(get_user)):
    u = await db.users.find_one({"id": user["id"]}, {"_id": 0})
    workouts = await db.workouts.count_documents({"user_id": user["id"]})
    forms = await db.form_checks.find({"user_id": user["id"]}, {"_id": 0}).to_list(200)

    bc, bc_ok = _body_comp_score(u.get("body_fat_percent"), u.get("sex") or "male", u.get("age"))
    fr, fr_ok = _frame_score(u.get("height_cm"), u.get("weight_kg"), u.get("body_fat_percent"))
    st, st_ok = _strength_score(workouts)
    co, co_ok = _consistency_score(u.get("streak", 0), workouts)
    fq, fq_ok = _form_score(forms)

    total = round(bc * 0.35 + fr * 0.15 + st * 0.20 + co * 0.15 + fq * 0.15, 1)

    if total < 40:
        category = "Beginner"
    elif total < 60:
        category = "Developing"
    elif total < 75:
        category = "Solid"
    elif total < 88:
        category = "Athletic"
    else:
        category = "Elite"

    subs = {"Body Composition": bc, "Frame & Structure": fr,
            "Functional Strength": st, "Training Consistency": co,
            "AI Form Quality": fq}
    ok_map = {"Body Composition": bc_ok, "Frame & Structure": fr_ok,
              "Functional Strength": st_ok, "Training Consistency": co_ok,
              "AI Form Quality": fq_ok}
    # Weakest — but only among sub-scores with real data
    real_subs = {k: v for k, v in subs.items() if ok_map[k]}
    weakest = min(real_subs, key=real_subs.get) if real_subs else min(subs, key=subs.get)
    tips = {
        "Body Composition": "Add 20 min of Zone 2 cardio 3x/week and hit 1g protein per lb.",
        "Frame & Structure": "Fill out your body metrics in Profile for a more precise score.",
        "Functional Strength": "Prioritize progressive overload on 5 compound lifts weekly.",
        "Training Consistency": "Anchor workouts to a fixed daily time to build streak.",
        "AI Form Quality": "Run Ghost Overlay drills for your weakest lift twice a week.",
    }

    # 8-week trend synthetic based on current score
    import hashlib
    seed = int(hashlib.md5(user["id"].encode()).hexdigest()[:8], 16)
    trend = []
    for i in range(8):
        v = max(20, min(100, total - 15 + i * 2 + ((seed >> i) % 6) - 3))
        trend.append(round(v, 1))

    return {
        "total": total, "category": category,
        "sub_scores": {k: round(v, 1) for k, v in subs.items()},
        "sub_scores_sufficient_data": ok_map,
        "weakest": weakest, "tip": tips[weakest], "trend": trend,
        "formula_notes": {
            "body_composition": "Body fat % vs sex/age-adjusted athletic + healthy bands (NOT BMI).",
            "frame_structure": "Weight vs healthy range for height (BMI 19-25 broad range with lean-muscular allowance).",
            "functional_strength": "Workout count logged (60 + 3/workout, capped at 100).",
            "training_consistency": "Streak-driven (55 + 4·streak + workouts, capped at 100).",
            "ai_form_quality": "Average avg_score across all form-check sessions.",
            "weights": {"body_composition": 0.35, "frame_structure": 0.15,
                        "functional_strength": 0.20, "training_consistency": 0.15,
                        "ai_form_quality": 0.15},
        },
    }

# ----- Analytics -----
@api.get("/analytics/heatmap")
async def heatmap(user=Depends(get_user)):
    ws = await db.workouts.find({"user_id": user["id"]}, {"_id": 0, "date": 1}).to_list(500)
    from collections import Counter
    counts = Counter(w["date"][:10] for w in ws if "date" in w)
    return counts

@api.get("/analytics/muscle-activation")
async def muscle_activation(user=Depends(get_user)):
    ws = await db.workouts.find({"user_id": user["id"]}, {"_id": 0}).to_list(200)
    ex_map = {e["id"]: e["muscle_group"] for e in EXERCISES_SEED}
    activation = {"Chest": 0, "Back": 0, "Legs": 0, "Shoulders": 0, "Arms": 0, "Core": 0}
    for w in ws:
        for ex in w.get("exercises", []):
            eid = ex.get("id")
            mg = ex_map.get(eid)
            if mg and mg in activation:
                activation[mg] += ex.get("sets", 3)
    total = sum(activation.values()) or 1
    return {k: round(v / total * 100, 1) for k, v in activation.items()}

@api.get("/analytics/plateau")
async def plateau(user=Depends(get_user)):
    # synthetic 1RM projection
    import hashlib
    seed = int(hashlib.md5(user["id"].encode()).hexdigest()[:6], 16)
    hist = [140 + i * 2 + (seed % 5) for i in range(6)]
    proj = [hist[-1] + i * 1.2 for i in range(1, 5)]
    return {"historical": hist, "projected": proj, "lift": "Bench Press"}

# ----- Achievements -----
DEFAULT_BADGES = [
    {"id": "first_workout", "title": "First Steps", "desc": "Complete your first workout", "icon": "walk"},
    {"id": "streak_7", "title": "Cosmic Week", "desc": "7-day streak", "icon": "flame"},
    {"id": "streak_30", "title": "Stellar Month", "desc": "30-day streak", "icon": "star"},
    {"id": "form_90", "title": "Ghost Master", "desc": "90%+ form score", "icon": "shield-checkmark"},
    {"id": "pr_bench", "title": "Bench Titan", "desc": "New Bench Press PR", "icon": "trophy"},
    {"id": "score_75", "title": "Athletic Tier", "desc": "Reach Athletic fitness score", "icon": "rocket"},
    {"id": "meals_50", "title": "Fuel Alchemist", "desc": "Log 50 meals", "icon": "nutrition"},
    {"id": "recovery_pro", "title": "Zen Warrior", "desc": "10 recovery check-ins", "icon": "moon"},
]

@api.get("/achievements")
async def achievements(user=Depends(get_user)):
    w = await db.workouts.count_documents({"user_id": user["id"]})
    u = await db.users.find_one({"id": user["id"]}, {"_id": 0})
    forms = await db.form_checks.find({"user_id": user["id"]}, {"_id": 0}).to_list(200)
    meals_cnt = await db.nutrition.count_documents({"user_id": user["id"]})
    rec = await db.recovery.count_documents({"user_id": user["id"]})
    streak = u.get("streak", 0)
    avg_form = sum(f.get("avg_score", 0) for f in forms) / len(forms) if forms else 0
    unlocked = set()
    if w >= 1:
        unlocked.add("first_workout")
    if streak >= 7:
        unlocked.add("streak_7")
    if streak >= 30:
        unlocked.add("streak_30")
    if avg_form >= 90:
        unlocked.add("form_90")
    if any(f.get("exercise_id") == "bp" for f in forms):
        unlocked.add("pr_bench")
    bc, _ = _body_comp_score(u.get("body_fat_percent"), u.get("sex") or "male", u.get("age"))
    fr, _ = _frame_score(u.get("height_cm"), u.get("weight_kg"), u.get("body_fat_percent"))
    st, _ = _strength_score(w)
    co, _ = _consistency_score(streak, w)
    fq, _ = _form_score(forms)
    total_score = round(bc * 0.35 + fr * 0.15 + st * 0.20 + co * 0.15 + fq * 0.15, 1)
    if total_score >= 75:
        unlocked.add("score_75")
    if meals_cnt >= 50:
        unlocked.add("meals_50")
    if rec >= 10:
        unlocked.add("recovery_pro")
    return [{**b, "unlocked": b["id"] in unlocked} for b in DEFAULT_BADGES]

# ----- AI Coach -----
COACH_SYSTEM = """You are FormFit AI Coach — a premium strength & conditioning coach.

STYLE:
- Concise. 3-6 sentences max unless deeply technical.
- Use markdown: **bold** the key point, use `- bullets` for lists (3-5 bullets max), use `#` sparingly.
- Every reply MUST include one concrete, actionable next step.
- Use metric units. Never push extreme body-composition ideals.

TOPICS you handle: form correction, program adjustment, fitness-score interpretation, plateaus,
injury-risk patterns (e.g. recurring knee valgus), mobility, and nutrition.

If the user's context is thin, ask ONE clarifying question before giving generic advice.
Never invent data about the user — only reference what's given in the context block."""

async def _coach_context(user: dict) -> str:
    uid = user["id"]
    workouts = await db.workouts.count_documents({"user_id": uid})
    forms = await db.form_checks.find({"user_id": uid}, {"_id": 0}).sort("timestamp", -1).to_list(5)
    avg_form = round(sum(f.get("avg_score", 0) for f in forms) / len(forms), 1) if forms else None
    last_ex = forms[0].get("exercise_id") if forms else None
    return (
        f"User: {user.get('name')}. Split: {user.get('current_split')}. Goal: {user.get('goal')}. "
        f"Streak: {user.get('streak', 0)}. Total workouts: {workouts}. "
        f"Height: {user.get('height_cm')}cm. Weight: {user.get('weight_kg')}kg. "
        f"Body-fat: {user.get('body_fat_percent')}%. Age: {user.get('age')}. Sex: {user.get('sex')}. "
        f"Recent avg form score: {avg_form}. Last exercise checked: {last_ex}."
    )

# ---------- Local Coach Engine ----------
import re as _re

def _local_coach_reply(message: str, user: dict, workouts: int, avg_form, ctx_str: str) -> str:
    msg = message.lower()
    name = user.get("name") or "there"
    goal = user.get("goal") or "maintain"
    split = (user.get("current_split") or "push_pull_legs").replace("_", " ")
    streak = user.get("streak", 0)
    weight = user.get("weight_kg")

    # --- Greetings ---
    if _re.search(r"\b(hi|hello|hey|sup|what.s up|yo)\b", msg):
        streak_line = f"You're on a **{streak}-day streak** 🔥 — keep it going!" if streak > 0 else "No active streak yet — log a workout today to start one!"
        return (
            f"Hey {name}! 👋 I'm your FormFit AI Coach.\n\n"
            f"{streak_line}\n\n"
            f"Your current split is **{split}** with a goal to **{goal}**. "
            f"Ask me anything about form, nutrition, plateaus, recovery, or your program. What's on your mind?"
        )

    # --- Plateau ---
    if _re.search(r"\bplateau|stuck|not progressing|same weight|no progress\b", msg):
        return (
            f"**Plateaus are normal** — your body adapts, so you have to change the stimulus.\n\n"
            f"- **Deload first:** Drop volume 40% for one week, then come back heavier\n"
            f"- **Change rep range:** If you've been doing 3×8, try 5×5 or 4×12\n"
            f"- **Add a technique variation:** Pause reps, tempo work (3-1-3), or drop sets\n"
            f"- **Check sleep & protein:** Under 7h sleep or under 1.6g/kg protein stalls gains fast\n\n"
            f"**Next step:** On your next session, drop the weight 10% and focus on a 3-second eccentric."
        )

    # --- Form / technique ---
    if _re.search(r"\bform|technique|cue|posture|spine|knees|valgus|depth|arch\b", msg):
        form_line = f"Your recent avg form score is **{avg_form}/100**." if avg_form else "You haven't logged any form checks yet — use the Form Check screen to get scored."
        tips = {
            "squat": "- Chest up, brace core before descent\n- Knees track over toes — push them out\n- Hip crease must pass below kneecap",
            "deadlift": "- Bar over midfoot, neutral spine throughout\n- Push floor away, don't 'pull' with your back\n- Hips and shoulders rise together",
            "bench": "- Scapula retracted and depressed (pinch them)\n- Bar touches lower chest, not collarbone\n- Wrists stacked directly over elbows",
            "press": "- Glutes and abs braced to protect lumbar\n- Bar path vertical — slight face lean forward\n- Full lockout at top",
        }
        matched = next((v for k, v in tips.items() if k in msg), None)
        cue_block = f"\n\n**Cues for that lift:**\n{matched}" if matched else ""
        return (
            f"**Form is your highest ROI investment** — good technique protects joints and moves more weight.\n\n"
            f"{form_line}{cue_block}\n\n"
            f"**Next step:** Open the Form Check screen, record one set, and aim for 80+ score before adding weight."
        )

    # --- Nutrition / calories / protein / macros ---
    if _re.search(r"\beat|nutrition|protein|calories|calorie|macro|diet|food|carb|fat|meal\b", msg):
        if weight:
            protein_g = round(weight * (2.2 if goal == "cut" else 1.8 if goal == "maintain" else 1.6))
            cal_note = f"At {weight}kg your protein target is **{protein_g}g/day** ({goal} phase)."
        else:
            cal_note = "Fill in your weight in Profile to get a precise protein target."
        goal_tips = {
            "cut": "- Calorie deficit of 300-500 kcal/day — no crash diets\n- High protein preserves muscle: 2.2g/kg minimum\n- Prioritize fiber-rich carbs to stay full",
            "bulk": "- Aim for a 300-400 kcal surplus — lean bulk keeps fat low\n- Protein at 1.6g/kg is enough when calories are high\n- Carbs around workouts for energy and glycogen",
            "maintain": "- Match calories to TDEE — log 3+ days to spot drift\n- 1.8g/kg protein supports muscle maintenance\n- Hydration: 35ml per kg bodyweight daily",
        }
        return (
            f"**Nutrition is 70% of your result.** {cal_note}\n\n"
            f"**{goal.title()} phase tips:**\n{goal_tips.get(goal, goal_tips['maintain'])}\n\n"
            f"**Next step:** Log today's meals in the Nutrition tab and check your macro split."
        )

    # --- Recovery / sleep / soreness ---
    if _re.search(r"\brecovery|sleep|sore|rest|tired|fatigue|overtraining|doms\b", msg):
        return (
            f"**Recovery is where gains are actually made** — training is just the stimulus.\n\n"
            f"- **Sleep 7-9h:** Growth hormone peaks in deep sleep; below 6h cuts strength 10-20%\n"
            f"- **DOMS is fine, joint pain is not:** Muscle soreness peaks 24-48h and fades; sharp joint pain means back off\n"
            f"- **Active recovery:** A 20-min walk or light mobility session accelerates blood flow and clearing\n"
            f"- **Nutrition timing:** 20-40g protein within 2h post-workout jumpstarts repair\n\n"
            f"**Next step:** Log a recovery check-in today so your readiness score stays accurate."
        )

    # --- Split / program ---
    if _re.search(r"\bsplit|program|routine|schedule|days|push pull|ppl|upper lower|full body|bro split\b", msg):
        split_advice = {
            "push pull legs": "PPL 6-day is high volume — great for intermediates. Make sure each muscle gets 48h rest.",
            "upper lower": "Upper/Lower 4-day is one of the most evidence-based splits for natural lifters.",
            "bro": "Bro split isolates each muscle weekly — works well if intensity is high enough per session.",
            "four day": "4-day split balances frequency and recovery — solid choice for most goals.",
            "full body": "Full Body 3x/week hits each muscle 3 times — ideal for beginners or fat-loss phases.",
        }
        matched_split = next((v for k, v in split_advice.items() if k in split), None)
        split_tip = matched_split or f"Your **{split}** is a solid choice."
        return (
            f"{split_tip}\n\n"
            f"**General programming rules:**\n"
            f"- Each muscle needs **2x/week** minimum frequency for hypertrophy\n"
            f"- 10-20 weekly sets per muscle group is the sweet spot\n"
            f"- Deload every 4-6 weeks: drop volume 40%, keep intensity\n\n"
            f"**Next step:** Open the Train tab and start today's scheduled session."
        )

    # --- Score / fitness score ---
    if _re.search(r"\bscore|fitness score|rating|rank|level|category\b", msg):
        workout_tip = f"You've logged **{workouts} workout(s)** — " + ("keep building!" if workouts < 10 else "solid history!")
        return (
            f"**Your Fitness Score** is a composite of 5 pillars, each weighted:\n\n"
            f"- **Body Composition** (35%) — body-fat % vs athletic ranges for your sex/age\n"
            f"- **Functional Strength** (20%) — based on workout volume logged\n"
            f"- **Training Consistency** (15%) — streak and total session count\n"
            f"- **AI Form Quality** (15%) — avg score from form-check sessions\n"
            f"- **Frame & Structure** (15%) — healthy weight range for your height\n\n"
            f"{workout_tip}\n\n"
            f"**Next step:** Fill in your body metrics in Profile to unlock a precise Body Composition score."
        )

    # --- Motivation ---
    if _re.search(r"\bmotivat|inspire|feel like quitting|hard|struggle|give up|lazy\b", msg):
        return (
            f"**Every elite athlete has days where showing up is the whole battle** — and showing up is enough.\n\n"
            f"- Progress is not linear. A bad week doesn't erase months of consistency.\n"
            f"- Your {streak}-day streak is proof you've already built the habit — don't break the chain.\n"
            f"- Reduce the ask: if a full session feels impossible, commit to **10 minutes only**. Most times you'll finish.\n\n"
            f"**Next step:** Open the Train tab, pick the shortest workout on today's schedule, and start the timer."
        )

    # --- Warm-up / mobility ---
    if _re.search(r"\bwarm.?up|stretch|mobility|flexibility|tight|hip|shoulder|ankle\b", msg):
        return (
            f"**Skipping warm-up is the fastest way to get injured** — 10 min saves months.\n\n"
            f"**Dynamic warm-up protocol (10 min):**\n"
            f"- 3 min: light cardio (jumping jacks, jog in place)\n"
            f"- World's greatest stretch × 5 each side\n"
            f"- Hip circles × 10 each direction\n"
            f"- Band pull-aparts × 15 (or doorframe stretch)\n"
            f"- 2 warm-up sets at 40% and 60% of working weight\n\n"
            f"**Next step:** Add this protocol before your next session — especially before squats and deadlifts."
        )

    # --- Supplements ---
    if _re.search(r"\bsupplement|creatine|protein powder|pre.?workout|caffeine|bcaa|vitamin\b", msg):
        return (
            f"**The evidence-backed supplements worth considering:**\n\n"
            f"- **Creatine monohydrate** 5g/day — the most studied performance supplement. Increases strength 5-10%.\n"
            f"- **Protein powder** — only if you can't hit protein targets from food. Whey is fastest absorbing.\n"
            f"- **Caffeine** 3-6mg/kg ~45 min pre-workout — proven performance booster. Cycle off 1 week/month.\n"
            f"- **Vitamin D** if you're indoors a lot — impacts testosterone and immune function.\n\n"
            f"Everything else (BCAAs, fat burners, 'pre-workout blends') has weak evidence. **Food first, always.**\n\n"
            f"**Next step:** If you're not already taking creatine, start with 5g today mixed in water."
        )

    # --- Default ---
    goal_map = {"cut": "lose body fat while preserving muscle", "bulk": "build muscle mass", "maintain": "maintain current composition"}
    return (
        f"Great question, {name}! Here's a snapshot of your training:\n\n"
        f"- **Goal:** {goal_map.get(goal, goal)} | **Split:** {split}\n"
        f"- **Streak:** {streak} days | **Workouts logged:** {workouts}\n"
        f"{'- **Avg form score:** ' + str(avg_form) + '/100' if avg_form else '- **Form checks:** none yet — try the Form Check screen!'}\n\n"
        f"Try asking about: **form**, **nutrition**, **recovery**, **plateaus**, "
        f"**your split**, **fitness score**, **supplements**, or **motivation**."
    )

_GEMINI_MODEL_CACHE: Optional[str] = None

async def _gemini_generate(payload: dict) -> str:
    """Call Gemini generateContent, auto-discovering an available Flash model if needed."""
    global _GEMINI_MODEL_CACHE
    candidates = []
    if _GEMINI_MODEL_CACHE:
        candidates.append(_GEMINI_MODEL_CACHE)
    candidates.extend([
        "gemini-2.5-flash",
        "gemini-2.5-flash-lite",
        "gemini-2.0-flash",
        "gemini-flash-latest",
    ])
    last_err = None
    async with httpx.AsyncClient(timeout=12) as h:
        for model in candidates:
            r = await h.post(
                f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={GEMINI_API_KEY}",
                json=payload,
            )
            if r.status_code == 200:
                _GEMINI_MODEL_CACHE = model
                return r.json()["candidates"][0]["content"]["parts"][0]["text"]
            last_err = r
            if r.status_code not in (404, 429, 500, 503):
                break
        # Auto-discover available models for this API key if hardcoded names failed
        if last_err is not None and last_err.status_code in (404, 429, 500, 503):
            mr = await h.get(f"https://generativelanguage.googleapis.com/v1beta/models?key={GEMINI_API_KEY}")
            if mr.status_code == 200:
                models = [
                    m["name"].replace("models/", "")
                    for m in mr.json().get("models", [])
                    if "generateContent" in m.get("supportedGenerationMethods", [])
                ]
                flash = [m for m in models if "flash" in m.lower()] or models
                for model in flash[:6]:
                    r = await h.post(
                        f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={GEMINI_API_KEY}",
                        json=payload,
                    )
                    if r.status_code == 200:
                        _GEMINI_MODEL_CACHE = model
                        return r.json()["candidates"][0]["content"]["parts"][0]["text"]
                    last_err = r
    last_err.raise_for_status()
    return ""

@api.post("/coach/chat")
async def coach_chat(body: ChatReq, user=Depends(get_user)):
    await db.coach_msgs.insert_one({
        "id": str(uuid.uuid4()), "user_id": user["id"], "session_id": body.session_id,
        "role": "user", "content": body.message, "ts": now_utc()
    })
    uid = user["id"]
    workouts = await db.workouts.count_documents({"user_id": uid})
    forms = await db.form_checks.find({"user_id": uid}, {"_id": 0}).sort("timestamp", -1).to_list(5)
    avg_form = round(sum(f.get("avg_score", 0) for f in forms) / len(forms), 1) if forms else None
    ctx_str = await _coach_context(user)

    # Try Gemini API first if GEMINI_API_KEY is configured, else Anthropic
    reply = None
    if GEMINI_API_KEY or (EMERGENT_LLM_KEY and EMERGENT_LLM_KEY.startswith("sk-ant-")):
        recent_docs = await db.coach_msgs.find(
            {"user_id": user["id"], "session_id": body.session_id},
            {"_id": 0, "role": 1, "content": 1}
        ).sort("ts", -1).to_list(16)
        history_docs = list(reversed(recent_docs))
        system_prompt = COACH_SYSTEM + "\n\nUSER CONTEXT:\n" + ctx_str
        if GEMINI_API_KEY:
            try:
                # Gemini requires strictly alternating user/model turns starting with user
                gem_contents = []
                for d in history_docs:
                    role = "model" if d.get("role") == "assistant" else "user"
                    txt = str(d.get("content") or "").strip()
                    if not txt:
                        continue
                    if not gem_contents and role == "model":
                        continue
                    if gem_contents and gem_contents[-1]["role"] == role:
                        gem_contents[-1]["parts"][0]["text"] += "\n" + txt
                    else:
                        gem_contents.append({"role": role, "parts": [{"text": txt}]})
                if not gem_contents or gem_contents[-1]["role"] != "user":
                    gem_contents.append({"role": "user", "parts": [{"text": body.message}]})
                reply = await _gemini_generate({
                    "systemInstruction": {"parts": [{"text": system_prompt}]},
                    "contents": gem_contents,
                })
            except Exception:
                logging.exception("Gemini coach error — falling back")
        if reply is None and EMERGENT_LLM_KEY and EMERGENT_LLM_KEY.startswith("sk-ant-"):
            messages = [{"role": d["role"], "content": d["content"]} for d in history_docs]
            try:
                async with httpx.AsyncClient(timeout=30) as h:
                    r = await h.post(
                        "https://api.anthropic.com/v1/messages",
                        headers={
                            "x-api-key": EMERGENT_LLM_KEY,
                            "anthropic-version": "2023-06-01",
                            "content-type": "application/json",
                        },
                        json={
                            "model": "claude-sonnet-4-6",
                            "max_tokens": 1024,
                            "system": system_prompt,
                            "messages": messages,
                        },
                    )
                r.raise_for_status()
                reply = r.json()["content"][0]["text"]
            except Exception:
                logging.exception("LLM error — falling back to local coach")

    # Local smart coach (always works, no API key needed)
    if reply is None:
        reply = _local_coach_reply(body.message, user, workouts, avg_form, ctx_str)

    await db.coach_msgs.insert_one({
        "id": str(uuid.uuid4()), "user_id": user["id"], "session_id": body.session_id,
        "role": "assistant", "content": str(reply), "ts": now_utc()
    })
    return {"reply": str(reply)}

@api.get("/coach/history/{session_id}")
async def coach_history(session_id: str, user=Depends(get_user)):
    msgs = await db.coach_msgs.find({"user_id": user["id"], "session_id": session_id}, {"_id": 0}).sort("ts", 1).to_list(200)
    return msgs

# ----- Google OAuth (Emergent-managed) -----
@api.get("/auth/google-mobile-callback", response_class=HTMLResponse)
async def google_mobile_callback():
    """Bridge Emergent OAuth HTTPS redirect back to the mobile app deep link."""
    return """<!DOCTYPE html>
<html>
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Returning to FormFit...</title></head>
<body style="background:#0B0B14;color:#F0F0FF;font-family:sans-serif;display:flex;align-items:center;justify-content:center;height:100vh;margin:0;">
  <div style="text-align:center;padding:24px;max-width:340px;">
    <p id="msg" style="font-size:17px;margin-bottom:20px;">Signing you in to FormFit...</p>
    <a id="btn" href="#" style="display:none;padding:14px 28px;border-radius:999px;background:linear-gradient(135deg,#22D3EE,#8B5CF6);color:#0B0B14;font-weight:700;text-decoration:none;font-size:16px;">Open FormFit</a>
  </div>
  <script>
    (function() {
      var search = new URLSearchParams(window.location.search);
      var hashStr = (window.location.hash || "").replace(/^#/, "");
      var hash = new URLSearchParams(hashStr);
      var sid = search.get("session_id") || hash.get("session_id");
      var appRedirect = search.get("app_redirect") || "frontend://auth/callback";
      var allowed = /^(exp|exps|frontend|http|https):\\/\\//i.test(appRedirect);
      if (sid && allowed) {
        var sep = appRedirect.indexOf("?") >= 0 ? "&" : "?";
        var target = appRedirect + sep + "session_id=" + encodeURIComponent(sid);
        var btn = document.getElementById("btn");
        btn.href = target;
        btn.style.display = "inline-block";
        document.getElementById("msg").textContent = "Google sign-in successful! Tap below if FormFit doesn't open automatically:";
        setTimeout(function() { window.location.href = target; }, 150);
      } else {
        document.getElementById("msg").textContent = "Google sign-in could not complete. Please close this window and try again.";
      }
    })();
  </script>
</body>
</html>"""

@api.post("/auth/google-session")
async def google_session(body: GoogleSessionReq):
    """Exchange emergent session_id for our JWT token + user."""
    async with httpx.AsyncClient(timeout=15) as h:
        r = await h.get(
            "https://demobackend.emergentagent.com/auth/v1/env/oauth/session-data",
            headers={"X-Session-ID": body.session_id},
        )
    if r.status_code != 200:
        raise HTTPException(401, "Invalid emergent session")
    data = r.json()
    email = (data.get("email") or "").lower()
    if not email:
        raise HTTPException(400, "No email in session")
    existing = await db.users.find_one({"email": email})
    if existing:
        uid = existing["id"]
        await db.users.update_one({"id": uid}, {"$set": {"picture": data.get("picture")}})
    else:
        uid = str(uuid.uuid4())
        await db.users.insert_one({
            "id": uid, "name": data.get("name") or email.split("@")[0],
            "email": email, "password_hash": "",
            "picture": data.get("picture"),
            "height_cm": None, "weight_kg": None, "body_fat_percent": None,
            "age": None, "sex": None, "current_split": "push_pull_legs",
            "goal": "maintain", "streak": 0, "created_at": now_utc(),
        })
    u = await db.users.find_one({"id": uid}, {"_id": 0, "password_hash": 0})
    return {"token": make_token(uid), "user": u}

# ----- Food Photo Scanner (Vision LLM) -----
FOOD_PROMPT = """You are a nutrition assistant. Identify the food(s) in this image and estimate the total for the visible portion.
Respond ONLY with valid JSON, no other text, matching:
{
  "name": "concise food name (e.g. 'Grilled chicken, rice, broccoli')",
  "portion": "portion description (e.g. '1 plate, ~350g')",
  "calories": integer,
  "protein": grams as number,
  "carbs": grams as number,
  "fats": grams as number,
  "confidence": "low" | "medium" | "high"
}"""

@api.post("/nutrition/scan")
async def scan_food(body: FoodScanReq, user=Depends(get_user)):
    # strip data-url prefix if present
    b64 = body.image_base64
    if "," in b64 and b64.startswith("data:"):
        b64 = b64.split(",", 1)[1]
    try:
        if GEMINI_API_KEY:
            text = (await _gemini_generate({
                "contents": [{
                    "role": "user",
                    "parts": [
                        {"text": FOOD_PROMPT + "\n\nAnalyze this food photo."},
                        {"inlineData": {"mimeType": "image/jpeg", "data": b64}},
                    ],
                }],
            })).strip()
        else:
            async with httpx.AsyncClient(timeout=30) as h:
                r = await h.post(
                    "https://api.anthropic.com/v1/messages",
                    headers={
                        "x-api-key": EMERGENT_LLM_KEY,
                        "anthropic-version": "2023-06-01",
                        "content-type": "application/json",
                    },
                    json={
                        "model": "claude-sonnet-4-6",
                        "max_tokens": 1024,
                        "system": FOOD_PROMPT,
                        "messages": [{
                            "role": "user",
                            "content": [
                                {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": b64}},
                                {"type": "text", "text": "Analyze this food photo."}
                            ]
                        }],
                    },
                )
            r.raise_for_status()
            text = r.json()["content"][0]["text"].strip()
        # extract JSON
        if "```" in text:
            text = text.split("```")[1]
            if text.startswith("json"):
                text = text[4:]
        text = text.strip()
        start = text.find("{")
        end = text.rfind("}")
        if start >= 0 and end > start:
            text = text[start:end + 1]
        data = json.loads(text)
        return {"ok": True, **data}
    except Exception as e:
        logging.exception("Food scan error")
        return {
            "ok": False, "error": str(e)[:120],
            "name": "Mixed meal", "portion": "1 serving",
            "calories": 500, "protein": 30, "carbs": 55, "fats": 18,
            "confidence": "low",
        }

@api.post("/nutrition/log-food")
async def log_food(body: FoodLogReq, user=Depends(get_user)):
    today = datetime.now(timezone.utc).date().isoformat()
    meal = {
        "name": body.name, "calories": body.calories,
        "protein": body.protein, "carbs": body.carbs, "fats": body.fats,
        "time": datetime.now(timezone.utc).strftime("%H:%M"),
        "portion": body.portion,
    }
    doc = {"id": str(uuid.uuid4()), "user_id": user["id"], "date": today,
           "meals": [meal], "water_ml": 0}
    await db.nutrition.insert_one(doc)
    return {"ok": True, "meal": meal}

# ----- Pose HTML (MediaPipe wrapper served for WebView / iframe) -----
POSE_HTML_PATH = ROOT_DIR.parent / "frontend" / "assets" / "pose.html"

from fastapi.responses import HTMLResponse

@api.get("/pose-view", response_class=HTMLResponse)
async def pose_view():
    try:
        with open(POSE_HTML_PATH, "r", encoding="utf-8") as f:
            return HTMLResponse(f.read())
    except Exception:
        return HTMLResponse("<html><body>Pose engine unavailable</body></html>", status_code=500)

# ----- Nutrition targets (TDEE / Katch-McArdle) -----
def compute_targets(user: dict, workouts_last_7d: int) -> dict:
    """Katch-McArdle BMR × activity multiplier, goal-adjusted, macro split."""
    weight = user.get("weight_kg")
    bf = user.get("body_fat_percent")
    sex = (user.get("sex") or "male").lower()
    goal = user.get("goal") or "maintain"

    if not weight:
        return {"ok": False, "reason": "missing weight"}

    if bf is not None:
        lbm = weight * (1 - bf / 100.0)
        bmr = 370 + 21.6 * lbm
        method = "Katch-McArdle"
    else:
        # Mifflin-St Jeor fallback
        h = user.get("height_cm") or 175
        age = user.get("age") or 30
        base = 10 * weight + 6.25 * h - 5 * age
        bmr = base + 5 if sex == "male" else base - 161
        lbm = None
        method = "Mifflin-St Jeor"

    # Activity multiplier from workouts_last_7d
    if user.get("activity_override"):
        mult = user["activity_override"]
        activity = "manual"
    elif workouts_last_7d <= 1:
        mult, activity = 1.375, "light"
    elif workouts_last_7d <= 3:
        mult, activity = 1.55, "moderate"
    elif workouts_last_7d <= 5:
        mult, activity = 1.725, "active"
    else:
        mult, activity = 1.9, "very active"

    tdee = bmr * mult

    if goal == "cut":
        target = tdee - 500
    elif goal == "bulk":
        target = tdee + 400
    else:
        target = tdee

    # Safe floor
    floor = 1500 if sex == "male" else 1200
    floored = False
    if target < floor:
        target = floor
        floored = True

    target = int(round(target))

    # Protein: 2.2g/kg on cut, 1.8g/kg maintain, 1.6g/kg bulk
    if goal == "cut":
        protein_g = round(weight * 2.2)
    elif goal == "bulk":
        protein_g = round(weight * 1.6)
    else:
        protein_g = round(weight * 1.8)

    protein_kcal = protein_g * 4
    remaining = max(0, target - protein_kcal)
    # Split remaining 55% carbs / 45% fat calories
    carbs_g = round((remaining * 0.55) / 4)
    fats_g = round((remaining * 0.45) / 9)

    return {
        "ok": True,
        "method": method,
        "lbm_kg": round(lbm, 1) if lbm else None,
        "bmr": round(bmr),
        "activity": activity,
        "activity_multiplier": mult,
        "tdee": round(tdee),
        "goal": goal,
        "calorie_target": target,
        "floored": floored,
        "protein_target": protein_g,
        "carbs_target": carbs_g,
        "fats_target": fats_g,
    }

async def _workouts_last_7d(user_id: str) -> int:
    since = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
    return await db.workouts.count_documents({"user_id": user_id, "date": {"$gte": since}})

@api.get("/nutrition/targets")
async def get_targets(user=Depends(get_user)):
    u = await db.users.find_one({"id": user["id"]}, {"_id": 0})
    override = u.get("targets_override")
    computed = compute_targets(u, await _workouts_last_7d(user["id"]))
    if override:
        return {**computed, "override": True, **override}
    return {**computed, "override": False}

@api.put("/nutrition/goal")
async def set_goal(body: GoalReq, user=Depends(get_user)):
    if body.goal not in ("cut", "maintain", "bulk"):
        raise HTTPException(400, "Invalid goal")
    await db.users.update_one({"id": user["id"]}, {"$set": {"goal": body.goal}, "$unset": {"targets_override": ""}})
    u = await db.users.find_one({"id": user["id"]}, {"_id": 0})
    return compute_targets(u, await _workouts_last_7d(user["id"]))

@api.put("/nutrition/targets")
async def override_targets(body: TargetsOverrideReq, user=Depends(get_user)):
    if body.reset:
        await db.users.update_one({"id": user["id"]}, {"$unset": {"targets_override": ""}})
    else:
        over = {k: v for k, v in body.model_dump().items() if v is not None and k != "reset"}
        if over:
            await db.users.update_one({"id": user["id"]}, {"$set": {"targets_override": over}})
    u = await db.users.find_one({"id": user["id"]}, {"_id": 0})
    computed = compute_targets(u, await _workouts_last_7d(user["id"]))
    return {**computed, "override": bool(u.get("targets_override")), **(u.get("targets_override") or {})}

# ----- Delete meal -----
@api.post("/nutrition/delete-meal")
async def delete_meal(body: DeleteMealReq, user=Depends(get_user)):
    # Find nutrition doc(s) for this date and remove the matching meal entry
    docs = await db.nutrition.find({"user_id": user["id"], "date": body.date}, {"_id": 0}).to_list(100)
    removed = 0
    for d in docs:
        meals = d.get("meals", []) or []
        new_meals = []
        for m in meals:
            if removed == 0 and m.get("name") == body.name and (body.time is None or m.get("time") == body.time):
                removed += 1
                continue
            new_meals.append(m)
        if len(new_meals) != len(meals):
            if not new_meals and d.get("water_ml", 0) == 0:
                await db.nutrition.delete_one({"id": d["id"]})
            else:
                await db.nutrition.update_one({"id": d["id"]}, {"$set": {"meals": new_meals}})
            break
    return {"ok": True, "removed": removed}

# ----- Mount ----------
app.include_router(api)
app.add_middleware(CORSMiddleware, allow_credentials=True, allow_origins=["*"],
                   allow_methods=["*"], allow_headers=["*"])

logging.basicConfig(level=logging.INFO)

@app.on_event("shutdown")
async def shutdown_db_client():
    client.close()
