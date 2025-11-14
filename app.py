import os
import re
import requests
import datetime
import jwt
import traceback
from fastapi import FastAPI, Request, Depends, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from typing import List
from dotenv import load_dotenv
from sqlalchemy import create_engine, Column, Integer, String, Text, ForeignKey, DateTime
from sqlalchemy.orm import sessionmaker, relationship, declarative_base
from starlette.concurrency import run_in_threadpool
from starlette.staticfiles import StaticFiles
import httpx
from email.message import EmailMessage
import smtplib

# ---------------- App Setup -----------------
app = FastAPI()
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ---------------- Config -----------------
load_dotenv()
JWT_SECRET = os.environ.get("JWT_SECRET", "change-me-secret")
DATABASE_URL = os.environ.get("DATABASE_URL", "sqlite:///./aura.db")
HF_TOKEN = os.environ.get("HF_TOKEN", "")
SMTP_HOST = os.environ.get("SMTP_HOST")
SMTP_PORT = int(os.environ.get("SMTP_PORT", 587))
SMTP_USER = os.environ.get("SMTP_USER")
SMTP_PASS = os.environ.get("SMTP_PASS")
SONG_URL = os.environ.get("SONG_URL")

# Serve local song file if provided
_song_basename = None
if SONG_URL and os.path.exists(SONG_URL):
    song_dir = os.path.dirname(os.path.abspath(SONG_URL))
    _song_basename = os.path.basename(SONG_URL)
    app.mount("/songs", StaticFiles(directory=song_dir), name="songs")

# ---------------- Database -----------------
engine = create_engine(DATABASE_URL, connect_args={"check_same_thread": False})
Base = declarative_base()
SessionLocal = sessionmaker(bind=engine)

class User(Base):
    __tablename__ = "users"
    id = Column(Integer, primary_key=True)
    username = Column(String, unique=True)
    password = Column(String)
    guardians = relationship("Guardian", back_populates="owner")

class Guardian(Base):
    __tablename__ = "guardians"
    id = Column(Integer, primary_key=True)
    owner_id = Column(Integer, ForeignKey("users.id"))
    name = Column(String)
    email = Column(String)
    added_at = Column(DateTime, default=datetime.datetime.utcnow)
    owner = relationship("User", back_populates="guardians")

class ConversationMessage(Base):
    __tablename__ = "conversation_messages"
    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"))
    role = Column(String)
    content = Column(Text)
    created_at = Column(DateTime, default=datetime.datetime.utcnow)

Base.metadata.create_all(bind=engine)

# ---------------- System Prompt -----------------
SYSTEM_PROMPT = """You are AURA, a warm, empathetic emotional support companion.
- Reply kindly, supportively, and naturally.
- Avoid being robotic or repetitive.
- Support the user emotionally (no politics or coding).
"""

# ---------------- Auth Helpers -----------------
def create_jwt(uid: int):
    payload = {"user_id": uid, "exp": datetime.datetime.utcnow() + datetime.timedelta(days=7)}
    return jwt.encode(payload, JWT_SECRET, algorithm="HS256")

def decode_jwt(token: str):
    try:
        return jwt.decode(token, JWT_SECRET, algorithms=["HS256"])
    except jwt.ExpiredSignatureError:
        return None
    except jwt.DecodeError:
        return None

def get_current_user(request: Request):
    token = request.headers.get("Authorization", "").replace("Bearer ", "")
    data = decode_jwt(token)
    if not data:
        raise HTTPException(status_code=401, detail="Unauthorized")
    return data["user_id"]

# ---------------- Utilities -----------------
def send_notification(to, subject, body):
    if not SMTP_HOST or not SMTP_USER or not SMTP_PASS:
        try:
            with open("notifications.log", "a") as f:
                f.write(f"Notify {to}\nSubject: {subject}\n{body}\n---\n")
        except Exception as e:
            print("Failed to write notification log:", e)
        return
    try:
        msg = EmailMessage()
        msg["From"], msg["To"], msg["Subject"] = SMTP_USER, to, subject
        msg.set_content(body)
        with smtplib.SMTP(SMTP_HOST, SMTP_PORT) as s:
            s.starttls()
            s.login(SMTP_USER, SMTP_PASS)
            s.send_message(msg)
    except Exception as e:
        print("Email error:", e)
        with open("notifications.log", "a") as f:
            f.write(f"Failed to send email to {to}: {e}\nSubject: {subject}\n{body}\n---\n")

def check_severity(text: str):
    txt = text.lower()
    if any(x in txt for x in ["suicide", "kill myself", "end my life", "self-harm"]):
        return "high"
    if any(x in txt for x in ["sad", "hopeless", "depressed", "unhappy"]):
        return "medium"
    return "low"

# ---------------- Hugging Face Chat -----------------
def get_hf_reply(messages: List[dict]):
    api_url = "https://router.huggingface.co/v1/chat/completions"
    headers = {"Authorization": f"Bearer {HF_TOKEN}"}
    payload = {
        "model": "HuggingFaceTB/SmolLM3-3B:hf-inference",
        "messages": messages,
        "top_p": 1
    }

    try:
        resp = requests.post(api_url, headers=headers, json=payload, timeout=60)
        resp.raise_for_status()
        data = resp.json()
        if "choices" in data and len(data["choices"]) > 0:
            return data["choices"][0]["message"]
        return "[error] No choices returned from HF"
    except requests.HTTPError as e:
        return f"[error] HF HTTP error: {e}"
    except Exception as e:
        return f"[error] HF request error: {e}"

# ---------------- Schemas -----------------
class MessageSchema(BaseModel):
    message: str

class UserSchema(BaseModel):
    username: str
    password: str

class GuardianSchema(BaseModel):
    name: str
    email: str

# ---------------- Auth APIs -----------------
@app.post("/api/register")
def register(user: UserSchema):
    db = SessionLocal()
    if db.query(User).filter_by(username=user.username).first():
        db.close()
        raise HTTPException(status_code=400, detail="Username exists")
    u = User(username=user.username, password=user.password)
    db.add(u)
    db.commit()
    db.refresh(u)
    token = create_jwt(u.id)
    db.close()
    return {"token": token}

@app.post("/api/login")
def login(user: UserSchema):
    db = SessionLocal()
    u = db.query(User).filter_by(username=user.username, password=user.password).first()
    if not u:
        db.close()
        raise HTTPException(status_code=401, detail="Invalid credentials")
    token = create_jwt(u.id)
    db.close()
    return {"token": token}

@app.post("/api/guardians")
def add_guardian(g: GuardianSchema, user_id: int = Depends(get_current_user)):
    db = SessionLocal()
    guardian = Guardian(owner_id=user_id, name=g.name, email=g.email)
    db.add(guardian)
    db.commit()
    db.close()
    return {"message": "Guardian added"}

@app.get("/api/guardians")
def list_guardians(user_id: int = Depends(get_current_user)):
    db = SessionLocal()
    guards = db.query(Guardian).filter_by(owner_id=user_id).all()
    db.close()
    return [{"id": g.id, "name": g.name, "email": g.email, "added_at": g.added_at.isoformat()} for g in guards]

@app.post("/api/clear_history")
def clear_history(user_id: int = Depends(get_current_user)):
    db = SessionLocal()
    count = db.query(ConversationMessage).filter_by(user_id=user_id).delete()
    db.commit()
    db.close()
    return {"cleared": count}

# ---------------- Chat Endpoint -----------------
# ---------------- Chat Endpoint with Translation -----------------
@app.post("/api/chat")
async def chat(msg_obj: MessageSchema, user_id: int = Depends(get_current_user)):
    original_msg = msg_obj.message.strip()
    if not original_msg:
        raise HTTPException(status_code=400, detail="Empty message")

    db = SessionLocal()
    try:
        # ---------------- Translate user message to English -----------------
        try:
            resp = requests.get(
                "http://127.0.0.1:6000/to_english",
                params={"q": original_msg},
                timeout=10
            ).json()
            english_msg = resp.get("translated_text", original_msg)
            user_lang = resp.get("src_lang", "en")
        except Exception:
            english_msg = original_msg
            user_lang = "en"

        # ---------------- Build conversation history -----------------
        history = [{"role": "system", "content": SYSTEM_PROMPT}]
        for m in db.query(ConversationMessage).filter_by(user_id=user_id).order_by(ConversationMessage.created_at.asc()):
            history.append({"role": m.role, "content": m.content})
        history.append({"role": "user", "content": english_msg})

        db.add(ConversationMessage(user_id=user_id, role="user", content=original_msg))
        db.commit()

        # ---------------- Get AI reply -----------------
        reply = await run_in_threadpool(get_hf_reply, history)

        if isinstance(reply, dict):
            reply_content = reply.get("content", "")
        else:
            reply_content = str(reply)
        clean_reply = re.sub(r"<think>.*?</think>", "", reply_content, flags=re.DOTALL).strip()

        # ---------------- Translate AI reply back to user's language -----------------
        if user_lang != "en":
            try:
                resp_back = requests.get(
                    "http://127.0.0.1:6000/from_english",
                    params={"q": clean_reply, "target": user_lang},
                    timeout=10
                ).json()
                translated_reply = resp_back.get("translated_text", clean_reply)
            except Exception:
                translated_reply = clean_reply
        else:
            translated_reply = clean_reply

        db.add(ConversationMessage(user_id=user_id, role="assistant", content=translated_reply))
        db.commit()

        severity = check_severity(english_msg)
        if severity == "high" or severity == "medium":
            guardians = db.query(Guardian).filter_by(owner_id=user_id).all()
            for g in guardians:
                send_notification(
                    to=g.email,
                    subject=f"AURA Alert: {severity} Severity Message Detected",
                    body=f"Dear {g.name},\n\nAURA has detected a {severity} severity message from your ward. Please check in with them.\nUSER:{original_msg}\n\nAURA:{translated_reply}\n\nBest,\nAURA Team"
                )
        play_song = severity == "medium" or severity == "high"
        app.mount("/songs", StaticFiles(directory="backend/static/songs"), name="songs")
        song_url = SONG_URL if play_song else None

        return {
            "reply": translated_reply,
            "severity": severity,
            "play_song": play_song,
            "song_url": song_url,
        }

    except Exception as e:
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        db.close()

# ---------------- Run Server -----------------
if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=5000, log_level="info")
