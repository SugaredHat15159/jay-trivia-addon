"""JAY Trivia Addon — voice trivia game powered by the Open Trivia Database.

A stateful game skill. When you say "hey jay trivia", it claims the session (via
the core session-claim-v1 hook) so your spoken answers route straight here without
needing a wake word each turn. Multiple choice by default ("say A, B, C, or D"),
or open-answer hard mode. Pick a category by voice ("trivia about science").

Plugs into JAY over MQTT:
  subscribes: skill/trivia/request
  publishes:  tts/request, skill/trivia/state, session/claim (to own/release input)

Author: SugaredHat15159
"""
import os
import re
import csv
import json
import html
import time
import random
import logging
import threading
import urllib.request
import urllib.parse
from datetime import datetime, timezone

import paho.mqtt.client as mqtt

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("trivia-addon")

MQTT_HOST = os.getenv("MQTT_HOST", "127.0.0.1")
MQTT_PORT = int(os.getenv("MQTT_PORT", "1883"))
SKILL = os.getenv("TRIVIA_SKILL_TOPIC", "trivia")
QUESTIONS_PER_GAME = int(os.getenv("TRIVIA_QUESTIONS", "5"))
OPENTDB = "https://opentdb.com"

# OpenTDB category name -> id, for voice category selection. A spoken category is
# matched loosely against these keys.
CATEGORIES = {
    "general knowledge": 9, "books": 10, "film": 11, "movies": 11, "music": 12,
    "musicals": 13, "theatre": 13, "television": 14, "tv": 14, "video games": 15,
    "games": 15, "science": 17, "nature": 17, "computers": 18, "computing": 18,
    "technology": 18, "maths": 19, "math": 19, "mathematics": 19, "mythology": 20,
    "sports": 21, "sport": 21, "geography": 22, "history": 23, "politics": 24,
    "art": 25, "celebrities": 26, "animals": 27, "vehicles": 28, "comics": 29,
    "anime": 31, "cartoons": 32,
}
LETTERS = ["A", "B", "C", "D"]
# Spoken/heard forms of each answer letter.
LETTER_WORDS = {
    "a": "A", "ay": "A", "eh": "A",
    "b": "B", "bee": "B", "be": "B",
    "c": "C", "see": "C", "sea": "C",
    "d": "D", "dee": "D",
}

# Whole-utterance quit phrases (checked against normalized text: lowercased,
# punctuation/apostrophes stripped). Anchored so a longer answer that merely
# contains "stop" is still treated as an answer — only a bare quit phrase exits.
_QUIT_RE = re.compile(
    r"^(?:please\s+)?"
    r"(?:stop|quit|cancel|exit|abort|enough|nevermind|never\s+mind|forget\s+it"
    r"|end(?:\s+(?:the\s+)?(?:game|quiz|trivia))?"
    r"|i\s+quit|i\s+give\s+up|im\s+done|i\s+am\s+done|were\s+done)"
    r"(?:\s+(?:the\s+)?(?:game|quiz|trivia|it|now|please))?$"
)


def is_quit(text):
    return bool(_QUIT_RE.match(normalize_answer(text)))


def utc_now_iso():
    return datetime.now(timezone.utc).isoformat()


class Game:
    """Holds one in-progress game's state."""
    def __init__(self, hard=False, category=None, category_id=None):
        self.hard = hard
        self.category = category
        self.category_id = category_id
        self.questions = []
        self.idx = 0
        self.score = 0
        self.current = None           # the current question dict
        self.current_options = []     # ordered [(letter, answer_text), ...]

    @property
    def total(self):
        return len(self.questions)


client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="jay-trivia-addon")

_LOCK = threading.Lock()
_GAME = None            # the single active game, or None


def speak(text):
    client.publish("tts/request", json.dumps({"text": text}), qos=1)


def claim_session():
    """Tell the NLP router that trivia owns the next utterances."""
    client.publish("session/claim",
                   json.dumps({"owner": "trivia", "topic": f"skill/{SKILL}/request"}),
                   qos=1, retain=True)


def release_session():
    client.publish("session/claim", "", qos=1, retain=True)


def publish_state(status, **extra):
    payload = {"skill": SKILL, "timestamp": utc_now_iso(), "status": status}
    if _GAME:
        payload.update({
            "score": _GAME.score,
            "question_number": _GAME.idx,
            "total": _GAME.total,
            "hard": _GAME.hard,
            "category": _GAME.category or "mixed",
        })
    payload.update(extra)
    client.publish(f"skill/{SKILL}/state", json.dumps(payload), qos=1, retain=True)


def fetch_questions(n, category_id=None):
    """Pull questions from OpenTDB. Returns a list of normalized question dicts."""
    params = {"amount": n, "type": "multiple"}
    if category_id:
        params["category"] = category_id
    url = f"{OPENTDB}/api.php?" + urllib.parse.urlencode(params)
    with urllib.request.urlopen(url, timeout=10) as resp:
        data = json.loads(resp.read().decode())
    out = []
    for r in data.get("results", []):
        out.append({
            "question": html.unescape(r["question"]),
            "correct": html.unescape(r["correct_answer"]),
            "incorrect": [html.unescape(x) for x in r["incorrect_answers"]],
            "category": html.unescape(r.get("category", "")),
        })
    return out


def match_category(text):
    """Loosely map spoken text to an OpenTDB category (name, id) or (None, None)."""
    t = (text or "").lower()
    for name, cid in CATEGORIES.items():
        if name in t:
            return name, cid
    return None, None


def normalize_answer(s):
    return re.sub(r"[^a-z0-9 ]", "", (s or "").lower()).strip()


def start_game(text, source=None):
    global _GAME
    hard = bool(re.search(r"\b(hard|expert|difficult|open answer|no choices)\b", text or "", re.I))
    cat_name, cat_id = match_category(text)
    try:
        questions = fetch_questions(QUESTIONS_PER_GAME, cat_id)
    except Exception as exc:
        logger.exception("fetch failed: %s", exc)
        speak("I couldn't reach the trivia database right now. Try again in a moment.")
        publish_state("error", error=str(exc))
        return
    if not questions:
        speak("I couldn't find any questions for that. Try a different category.")
        return
    with _LOCK:
        _GAME = Game(hard=hard, category=cat_name, category_id=cat_id)
        _GAME.questions = questions
    claim_session()
    mode = "hard mode, open answers" if hard else "multiple choice"
    cat = f" about {cat_name}" if cat_name else ""
    speak(f"Starting a trivia game{cat}, {mode}. {QUESTIONS_PER_GAME} questions. "
          f"Say stop any time to quit. Here's your first question.")
    time.sleep(0.2)
    ask_current()


def ask_current():
    """Speak the current question (and options if not hard mode)."""
    with _LOCK:
        g = _GAME
        if not g:
            return
        q = g.questions[g.idx]
        g.current = q
        if g.hard:
            g.current_options = []
        else:
            answers = q["incorrect"] + [q["correct"]]
            random.shuffle(answers)
            g.current_options = list(zip(LETTERS, answers))
    num = g.idx + 1
    if g.hard:
        speak(f"Question {num}. {q['question']}")
    else:
        opts = ". ".join(f"{letter}: {ans}" for letter, ans in g.current_options)
        speak(f"Question {num}. {q['question']}. Your options: {opts}.")
    publish_state("asking", question=q["question"])


def check_answer(text):
    """Grade the user's spoken answer against the current question."""
    global _GAME
    with _LOCK:
        g = _GAME
        if not g or not g.current:
            return
        q = g.current
        correct = q["correct"]
        got_it = False

        if g.hard:
            # Open answer: compare normalized text.
            got_it = normalize_answer(text) == normalize_answer(correct)
        else:
            # Multiple choice: accept a letter (A-D), a letter-word, or the answer text.
            said = normalize_answer(text)
            picked_letter = None
            # direct single letter or letter-word
            first = said.split()[0] if said.split() else ""
            if first in LETTER_WORDS:
                picked_letter = LETTER_WORDS[first]
            else:
                for w in said.split():
                    if w in LETTER_WORDS:
                        picked_letter = LETTER_WORDS[w]
                        break
            if picked_letter:
                chosen = dict(g.current_options).get(picked_letter)
                got_it = (chosen == correct)
            else:
                # maybe they said the answer text itself
                for letter, ans in g.current_options:
                    if normalize_answer(ans) == said:
                        got_it = (ans == correct)
                        break

        if got_it:
            g.score += 1
        g.idx += 1
        g.current = None
        done = g.idx >= g.total
        score, total, idx = g.score, g.total, g.idx

    if got_it:
        speak(random.choice(["Correct!", "That's right!", "Nice one!", "Spot on!"])
              + (f" The answer was {correct}." if False else ""))
    else:
        speak(f"Not quite. The correct answer was {correct}.")

    if done:
        finish_game(score, total)
    else:
        time.sleep(0.2)
        ask_current()


def finish_game(score, total):
    global _GAME
    release_session()
    if score == total:
        tail = "A perfect score! Well done."
    elif score >= total / 2:
        tail = "Not bad at all."
    else:
        tail = "Better luck next time."
    speak(f"That's the end of the game. You got {score} out of {total}. {tail}")
    publish_state("finished", score=score, total=total)
    with _LOCK:
        _GAME = None


def quit_game():
    global _GAME
    release_session()
    with _LOCK:
        had = _GAME is not None
        score = _GAME.score if _GAME else 0
        idx = _GAME.idx if _GAME else 0
        _GAME = None
    if had:
        if idx == 0:
            speak("No problem, stopping the quiz.")
        else:
            speak(f"Okay, stopping there. You scored {score} out of {idx}. Thanks for playing.")
    publish_state("quit")


def handle_request(req):
    intent = req.get("intent", "")
    text = req.get("text", "") or ""
    source = req.get("source")

    # Quit/stop on any incoming utterance ends the game immediately — checked
    # first so "stop" never gets graded as a wrong answer. Covers the escape
    # arriving as session_input, session_escape, or a fresh re-woken request.
    with _LOCK:
        active = _GAME is not None
    if active and is_quit(text):
        quit_game()
        return

    # Escape word from the session hook -> quit the game.
    if intent == "session_escape":
        quit_game()
        return

    # A raw utterance forwarded by the session claim -> it's an answer.
    if intent == "session_input":
        with _LOCK:
            active = _GAME is not None
        if active:
            check_answer(text)
        return

    # Otherwise it's a start request (matched by the addon's regex intents).
    with _LOCK:
        active = _GAME is not None
    if active:
        # already playing — treat as an answer
        check_answer(text)
    else:
        start_game(text, source)


def on_connect(client, userdata, flags, reason_code, properties):
    logger.info("Connected to MQTT %s:%s", MQTT_HOST, MQTT_PORT)
    client.subscribe(f"skill/{SKILL}/request", qos=1)
    logger.info("Subscribed to skill/%s/request", SKILL)
    # Clear any stale session claim from a previous crash.
    release_session()
    publish_state("ready")


def on_message(client, userdata, msg):
    try:
        if msg.topic == f"skill/{SKILL}/request":
            req = json.loads(msg.payload.decode() or "{}")
            threading.Thread(target=handle_request, args=(req,), daemon=True).start()
    except Exception as e:
        logger.exception("on_message: %s", e)


if __name__ == "__main__":
    logger.info("JAY Trivia Addon starting (questions/game=%d)", QUESTIONS_PER_GAME)
    client.on_connect = on_connect
    client.on_message = on_message
    _dl = time.time() + 60
    while True:
        try:
            client.connect(MQTT_HOST, MQTT_PORT, keepalive=60)
            break
        except (ConnectionRefusedError, OSError):
            if time.time() >= _dl:
                raise
            time.sleep(1)
    client.loop_forever()