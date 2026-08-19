# JAY Trivia Addon

**Author: SugaredHat15159** · A [JAY](https://github.com/SugaredHat15159/Jay) addon.

A voice trivia game powered by the [Open Trivia Database](https://opentdb.com).
Say "hey jay, trivia" and play — multiple choice by default, or hard open-answer
mode. Pick a category by voice.

## Playing

- **"trivia"** — start a random multiple-choice game
- **"trivia about science"** — pick a category (history, geography, movies, music, sports, and many more)
- **"trivia about movies hard mode"** — open-answer mode, no choices read out
- **"quiz me on geography"** — another way to start

Once a game starts, just answer out loud — no wake word needed each turn:

- Multiple choice: say the letter ("B", "the answer is B") or the answer itself ("London")
- Hard mode: say the answer

Say **"stop"** (or "cancel", "quit", "never mind") any time to end the game.

Score is tracked and read out at the end, and shown live on the JAY dashboard.

## Requires the session-claim core hook

This addon needs the `session-claim-v1` hook in JAY's NLP router. That hook lets an
addon "own" your spoken answers during a game so you don't have to say the wake word
before every answer. It's a one-time core patch — see the JAY repo. Without it, the
game can start but won't capture your answers.

## Install

```
./addon.sh add https://github.com/SugaredHat15159/jay-trivia-addon
```

## How it plugs into JAY

Communicates over MQTT:

- Subscribes: `skill/trivia/request`
- Publishes: `tts/request`, `skill/trivia/state`, and `session/claim` (to own/release your answers during a game)

Questions come from the Open Trivia Database's free API — no key needed. An internet
connection is required to fetch questions.

## License

JAY Personal-Use License — see [LICENSE](LICENSE). Free for personal and
non-commercial use with attribution to **SugaredHat15159**.
