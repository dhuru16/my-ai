import os, time, json, uuid, secrets
from datetime import datetime
from urllib.parse import quote
from zoneinfo import ZoneInfo
from dotenv import load_dotenv
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel
import httpx
from ddgs import DDGS

load_dotenv()
app = FastAPI()

PROVIDER = os.getenv("LLM_PROVIDER", "gemini").lower()
BASE_URL = os.getenv("LLM_BASE_URL", "https://generativelanguage.googleapis.com/v1beta" if PROVIDER == "gemini" else "").rstrip("/")
API_KEY = os.getenv("LLM_API_KEY", "")
MODEL = os.getenv("LLM_MODEL", "gemini-2.5-flash")
TZ = ZoneInfo(os.getenv("TIMEZONE", "Asia/Kolkata"))

SYSTEM = (
    "You are OrangeSoda, my personal assistant. "
    "Be short and direct. Use tools when the request needs them. "
    "Answer well-known facts, people and general knowledge directly without searching. "
    "Only call web_search for news, prices, sports scores, or things that may have changed recently. "
    "For the time or date, always call get_time again, never reuse an earlier answer. "
    "For weather, always call get_weather. "
    "If search results do not contain the answer, say you could not find it. "
    "Never tell me to go check a website. "
    "Never say you did something unless a tool result confirms it. "
    "Never invent results."
)

history = [{"role": "system", "content": SYSTEM}]
pending = None
fails = {}

# ---------- tools ----------
def get_time():
    return datetime.now(TZ).strftime("%A %d %B %Y, %I:%M %p")

def set_timer(minutes, label="timer"):
    return "Timers cannot ring in this web version yet. Tell the user to use their phone's clock app for now."

def web_search(query):
    results, err = None, None
    for _ in range(3):
        try:
            results = DDGS().text(query, max_results=3)
            if results:
                break
        except Exception as e:
            err = e
        time.sleep(1.5)
    if not results:
        return f"search failed: {err}" if err else "no results"
    return "\n\n".join(f"{r['title']}\n{r['body']}\n{r['href']}" for r in results)

WMO = {0:"clear sky",1:"mainly clear",2:"partly cloudy",3:"overcast",45:"fog",48:"fog",51:"light drizzle",53:"drizzle",55:"heavy drizzle",61:"light rain",63:"rain",65:"heavy rain",80:"rain showers",81:"rain showers",82:"violent rain showers",95:"thunderstorm",96:"thunderstorm with hail",99:"thunderstorm with hail"}

def _get_json(url, params=None):
    r = httpx.get(url, params=params, timeout=20, headers={"User-Agent": "OrangeSoda/1.0"})
    r.raise_for_status()
    return r.json()

def weather_openmeteo(city):
    g = _get_json("https://geocoding-api.open-meteo.com/v1/search", {"name": city, "count": 1})
    if not g.get("results"):
        raise ValueError("place not found")
    p = g["results"][0]
    w = _get_json("https://api.open-meteo.com/v1/forecast", {
        "latitude": p["latitude"], "longitude": p["longitude"],
        "current": "temperature_2m,apparent_temperature,relative_humidity_2m,weather_code,wind_speed_10m",
        "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max",
        "timezone": "auto", "forecast_days": 1})
    c, d = w["current"], w["daily"]
    return (f"{p['name']}: {WMO.get(c['weather_code'], 'unknown conditions')}, {c['temperature_2m']} C "
            f"(feels like {c['apparent_temperature']} C), humidity {c['relative_humidity_2m']}%, wind {c['wind_speed_10m']} km/h. "
            f"Today: high {d['temperature_2m_max'][0]} C, low {d['temperature_2m_min'][0]} C, "
            f"chance of rain {d['precipitation_probability_max'][0]}%.")

def weather_wttr(city):
    d = _get_json("https://wttr.in/" + quote(city), {"format": "j1"})
    c, t = d["current_condition"][0], d["weather"][0]
    rain = max(int(h.get("chanceofrain", 0)) for h in t["hourly"])
    return (f"{city}: {c['weatherDesc'][0]['value']}, {c['temp_C']} C (feels like {c['FeelsLikeC']} C), "
            f"humidity {c['humidity']}%, wind {c['windspeedKmph']} km/h. "
            f"Today: high {t['maxtempC']} C, low {t['mintempC']} C, chance of rain {rain}%.")

def get_weather(city):
    errs = []
    for fn in (weather_openmeteo, weather_wttr):
        try:
            return fn(city)
        except Exception as e:
            print("weather error", fn.__name__, repr(e), flush=True)
            errs.append(f"{fn.__name__}: {e!r}")
    return "weather lookup failed: " + "; ".join(errs)

def call_contact(name):
    return f"(demo) Would call {name} now. Real calling needs the Android app."

SAFE = {"get_time": get_time, "set_timer": set_timer, "web_search": web_search, "get_weather": get_weather}
RISKY = {"call_contact": call_contact}

TOOLS = [
    {"type": "function", "function": {
        "name": "get_time", "description": "Get the current date and time"}},
    {"type": "function", "function": {
        "name": "set_timer", "description": "Set a countdown timer",
        "parameters": {"type": "object",
            "properties": {"minutes": {"type": "number", "description": "Length in minutes"},
                           "label": {"type": "string", "description": "What the timer is for"}},
            "required": ["minutes"]}}},
    {"type": "function", "function": {
        "name": "web_search", "description": "Search the web for recent news, scores, prices or things that may have changed. Not for well-known facts.",
        "parameters": {"type": "object",
            "properties": {"query": {"type": "string", "description": "Short search query"}},
            "required": ["query"]}}},
    {"type": "function", "function": {
        "name": "get_weather", "description": "Get the current weather and today's forecast for a city",
        "parameters": {"type": "object",
            "properties": {"city": {"type": "string", "description": "City name, e.g. Mumbai"}},
            "required": ["city"]}}},
    {"type": "function", "function": {
        "name": "call_contact", "description": "Phone a contact by name",
        "parameters": {"type": "object",
            "properties": {"name": {"type": "string", "description": "Contact name"}},
            "required": ["name"]}}},
]

# ---------- talking to the cloud model ----------
def post(url, body, headers):
    r = None
    for attempt in range(2):
        r = httpx.post(url, json=body, headers=headers, timeout=60)
        if r.status_code in (429, 500, 502, 503) and attempt == 0:
            time.sleep(3)
            continue
        break
    if r.status_code == 429:
        raise RuntimeError("The free AI limit was reached. Try again in a minute, or tomorrow if it was the daily cap.")
    if r.status_code in (401, 403):
        raise RuntimeError(f"The AI key was rejected ({r.status_code}). Check LLM_API_KEY on Render. Details: {r.text[:200]}")
    if r.status_code == 404 and PROVIDER == "gemini":
        try:
            ms = httpx.get(BASE_URL + "/models", headers={"x-goog-api-key": API_KEY}, params={"pageSize": 100}, timeout=20).json().get("models", [])
            names = [m["name"].replace("models/", "") for m in ms if "flash" in m["name"] and "generateContent" in m.get("supportedGenerationMethods", [])][:8]
        except Exception:
            names = []
        raise RuntimeError(f"Model '{MODEL}' was not found. Set LLM_MODEL on Render to one of: " + (", ".join(names) or "(could not load the list)"))
    if r.status_code != 200:
        raise RuntimeError(f"AI provider error {r.status_code}: {r.text[:300]}")
    return r.json()

def to_gemini(messages):
    system, contents = "", []
    def add(role, parts):
        if contents and contents[-1]["role"] == role:
            contents[-1]["parts"].extend(parts)
        else:
            contents.append({"role": role, "parts": parts})
    for m in messages:
        role = m["role"]
        if role == "system":
            system = m["content"]
        elif role == "user":
            add("user", [{"text": m["content"]}])
        elif role == "assistant":
            parts = []
            if m.get("content"):
                parts.append({"text": m["content"]})
            for c in m.get("tool_calls") or []:
                if "_part" in c:
                    parts.append(c["_part"])
                else:
                    try:
                        a = json.loads(c["function"].get("arguments") or "{}")
                    except Exception:
                        a = {}
                    parts.append({"functionCall": {"name": c["function"]["name"], "args": a}})
            if parts:
                add("model", parts)
        elif role == "tool":
            add("user", [{"functionResponse": {"name": m.get("name", ""), "response": {"result": m["content"]}}}])
    return system, contents

def llm_gemini(messages):
    system, contents = to_gemini(messages)
    body = {"contents": contents,
            "tools": [{"functionDeclarations": [t["function"] for t in TOOLS]}],
            "generationConfig": {"temperature": 0.4}}
    if system:
        body["systemInstruction"] = {"parts": [{"text": system}]}
    data = post(f"{BASE_URL}/models/{MODEL}:generateContent", body,
                {"x-goog-api-key": API_KEY, "Content-Type": "application/json"})
    cands = data.get("candidates") or [{}]
    parts = (cands[0].get("content") or {}).get("parts") or []
    text = "".join(p.get("text", "") for p in parts if "text" in p and not p.get("thought"))
    calls = []
    for p in parts:
        fc = p.get("functionCall")
        if fc:
            calls.append({"id": "call_" + uuid.uuid4().hex[:8], "type": "function",
                          "function": {"name": fc["name"], "arguments": json.dumps(fc.get("args") or {})},
                          "_part": p})
    return {"content": text, "tool_calls": calls}

def llm_openai(messages):
    body = {"model": MODEL, "messages": messages, "tools": TOOLS, "temperature": 0.4}
    data = post(BASE_URL + "/chat/completions", body, {"Authorization": "Bearer " + API_KEY})
    return data["choices"][0]["message"]

def llm(messages):
    if not API_KEY:
        raise RuntimeError("LLM_API_KEY is not set on the server.")
    return llm_gemini(messages) if PROVIDER == "gemini" else llm_openai(messages)

# ---------- memory trimming ----------
def trim():
    while len(history) > 13:
        del history[1]
    while len(history) > 1 and history[1]["role"] != "user":
        del history[1]

# ---------- security ----------
def check_auth(request, authorization):
    fwd = request.headers.get("x-forwarded-for", "")
    ip = fwd.split(",")[0].strip() if fwd else (request.client.host if request.client else "?")
    now = time.time()
    recent = [t for t in fails.get(ip, []) if now - t < 600]
    if len(recent) >= 8:
        raise HTTPException(status_code=429, detail="Too many wrong passwords. Try again in 10 minutes.")
    token = os.getenv("APP_TOKEN", "")
    expected = ("Bearer " + token).encode()
    if not token or not secrets.compare_digest((authorization or "").encode(), expected):
        recent.append(now)
        fails[ip] = recent
        raise HTTPException(status_code=401, detail="Unauthorized")
    fails.pop(ip, None)

# ---------- chat ----------
class Msg(BaseModel):
    text: str

@app.post("/chat")
def chat(msg: Msg, request: Request, authorization: str = Header(None)):
    global pending
    check_auth(request, authorization)
    text = msg.text.strip()

    if pending:
        call, pending = pending, None
        if text.lower() in ("yes", "y", "confirm", "ok"):
            try:
                result = RISKY[call["name"]](**call["args"])
            except Exception as e:
                result = f"error: {e}"
        else:
            result = "Cancelled."
        history.append({"role": "user", "content": text})
        history.append({"role": "assistant", "content": result})
        return {"reply": result}

    history.append({"role": "user", "content": text})
    trim()
    for _ in range(4):
        try:
            m = llm(history)
        except Exception as e:
            return {"reply": str(e)}
        calls = m.get("tool_calls") or []
        for c in calls:
            if not c.get("id"):
                c["id"] = "call_" + uuid.uuid4().hex[:8]
        entry = {"role": "assistant", "content": m.get("content") or ""}
        if calls:
            entry["tool_calls"] = calls
        history.append(entry)
        if not calls:
            return {"reply": entry["content"] or "(no reply)"}
        for i, c in enumerate(calls):
            name = c["function"]["name"]
            try:
                args = json.loads(c["function"].get("arguments") or "{}")
            except Exception:
                args = {}
            if name in RISKY:
                pending = {"name": name, "args": args}
                for c2 in calls[i:]:
                    history.append({"role": "tool", "tool_call_id": c2["id"], "name": c2["function"]["name"], "content": "awaiting user confirmation"})
                return {"reply": f"Confirm: {name}({args})? Reply yes or no."}
            if name in SAFE:
                try:
                    result = SAFE[name](**args)
                except Exception as e:
                    result = f"error: {e}"
            else:
                result = "unknown tool"
            history.append({"role": "tool", "tool_call_id": c["id"], "name": name, "content": str(result)})
    return {"reply": "Sorry, I got stuck."}

# ---------- chat page ----------
@app.get("/")
def home():
    return FileResponse(os.path.join(os.path.dirname(os.path.abspath(__file__)), "chat.html"))
