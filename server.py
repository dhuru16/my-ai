import os, time, threading
from datetime import datetime
from dotenv import load_dotenv
from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel
import ollama
import httpx
from ddgs import DDGS

load_dotenv()
app = FastAPI()

MODEL = "qwen2.5:7b"

SYSTEM = (
    "You are OrangeSoda, my personal assistant running privately on my own PC. "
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
timers = []

# ---------- tools ----------
def get_time():
    return datetime.now().strftime("%A %d %B %Y, %I:%M %p")

def set_timer(minutes, label="timer"):
    timers.append({"label": label, "due": time.time() + float(minutes) * 60})
    return f"Timer '{label}' set for {minutes} minutes."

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

def get_weather(city):
    try:
        g = httpx.get("https://geocoding-api.open-meteo.com/v1/search", params={"name": city, "count": 1}, timeout=15).json()
        if not g.get("results"):
            return f"Could not find a place called {city}."
        p = g["results"][0]
        w = httpx.get("https://api.open-meteo.com/v1/forecast", params={
            "latitude": p["latitude"], "longitude": p["longitude"],
            "current": "temperature_2m,apparent_temperature,relative_humidity_2m,weather_code,wind_speed_10m",
            "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max",
            "timezone": "auto", "forecast_days": 1}, timeout=15).json()
        c, d = w["current"], w["daily"]
        return (f"{p['name']}: {WMO.get(c['weather_code'], 'unknown conditions')}, {c['temperature_2m']} C "
                f"(feels like {c['apparent_temperature']} C), humidity {c['relative_humidity_2m']}%, wind {c['wind_speed_10m']} km/h. "
                f"Today: high {d['temperature_2m_max'][0]} C, low {d['temperature_2m_min'][0]} C, "
                f"chance of rain {d['precipitation_probability_max'][0]}%.")
    except Exception as e:
        return f"weather lookup failed: {e}"

def call_contact(name):
    return f"(demo) Would call {name} now."

SAFE = {"get_time": get_time, "set_timer": set_timer, "web_search": web_search, "get_weather": get_weather}
RISKY = {"call_contact": call_contact}

TOOLS = [
    {"type": "function", "function": {
        "name": "get_time", "description": "Get the current date and time",
        "parameters": {"type": "object", "properties": {}}}},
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

# ---------- timers ----------
def watcher():
    while True:
        now = time.time()
        for t in timers[:]:
            if now >= t["due"]:
                print(f"\n*** TIMER DONE: {t['label']} ***\n", flush=True)
                timers.remove(t)
        time.sleep(1)

threading.Thread(target=watcher, daemon=True).start()

# ---------- memory trimming ----------
def trim():
    def role(x):
        return x["role"] if isinstance(x, dict) else x.role
    while len(history) > 13:
        del history[1]
    while len(history) > 1 and role(history[1]) != "user":
        del history[1]

# ---------- chat ----------
class Msg(BaseModel):
    text: str

@app.post("/chat")
def chat(msg: Msg, authorization: str = Header(None)):
    global pending
    if authorization != f"Bearer {os.getenv('APP_TOKEN')}":
        raise HTTPException(status_code=401, detail="Unauthorized")

    text = msg.text.strip()

    if pending:
        call, pending = pending, None
        if text.lower() in ("yes", "y", "confirm", "ok"):
            result = RISKY[call["name"]](**call["args"])
        else:
            result = "Cancelled."
        history.append({"role": "user", "content": text})
        history.append({"role": "assistant", "content": result})
        return {"reply": result}

    history.append({"role": "user", "content": text})
    trim()
    for _ in range(4):
        reply = ollama.chat(model=MODEL, messages=history, tools=TOOLS, options={"num_ctx": 3072})
        m = reply.message
        history.append(m)
        if not m.tool_calls:
            return {"reply": m.content}
        for tc in m.tool_calls:
            name = tc.function.name
            args = dict(tc.function.arguments)
            if name in RISKY:
                pending = {"name": name, "args": args}
                history.append({"role": "tool", "content": "awaiting user confirmation", "tool_name": name})
                return {"reply": f"Confirm: {name}({args})? Reply yes or no."}
            if name in SAFE:
                try:
                    result = SAFE[name](**args)
                except Exception as e:
                    result = f"error: {e}"
            else:
                result = "unknown tool"
            history.append({"role": "tool", "content": str(result), "tool_name": name})
    return {"reply": "Sorry, I got stuck."}

# ---------- chat page ----------
@app.get("/")
def home():
    return FileResponse(os.path.join(os.path.dirname(os.path.abspath(__file__)), "chat.html"))