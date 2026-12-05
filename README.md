# Stoneage AI: rules engine (Phase 0)

Deterministic dial-level, queue and file-diagnosis rules for the Stoneage AI
Operations Manager, plus a seeded shift simulator to test them. Nothing here
talks to VICIdial or the scrubber yet.

- `stoneage_ai/rules/config.py`: settings; hard limits (1.5 to 3.5 ladder) are code constants
- `stoneage_ai/rules/severity.py`: dynamic queue severity per dialer (Normal, Elevated, Heavy)
- `stoneage_ai/rules/dial_engine.py`: one decision per reading (freeze, cut 2.0, cut 0.5, raise 0.5, hold), verification and manual-override handling
- `stoneage_ai/rules/file_eval.py`: bad file vs capacity problem diagnosis, and switch anti-churn guard
- `stoneage_ai/sim/`: shift simulator and a scripted demo

```
python -m pytest -q              # 220 tests
python -m stoneage_ai.sim.demo   # decision feed for a scripted 4-hour shift
```

Design and plan: see the "Stoneage AI Operations Manager: Discovery, Architecture and Plan" doc.

## Running the app (MVP)

The app is one AI agent with a web chat screen, a WhatsApp number, and a background
monitor that reads both dialers every 15 seconds.

What it does today:
- Reads the Fronter (1001, 1002) and Verifier (001, 002, Medicare) real-time reports through
  the admin website with a username and password (no API).
- Runs the rules engine in **SHADOW** mode: every decision ("would cut 2.5 -> 1.5 because the
  Verifier has 6 calls waiting") is logged and shown in the decision feed. Nothing is changed.
- Chat (web or WhatsApp): "status kya hai?", "dial level kyun kam hua?", "monitoring band karo".
- The AI can only *propose* a dial level change. A person approves with `OK <code>`; that check
  is plain code, not the AI. Changes are refused unless the server runs with
  `STONEAGE_ALLOW_LIVE=1` **and** the mode is LIVE.
- Never writes to the Verifier, never touches leads, lists, DNC or duplicates.

### Start it

```bash
cp .env.example .env        # fill in STONEAGE_SECRET_KEY and STONEAGE_ADMIN_TOKEN
docker build -t stoneage-ai .
docker run -d --name stoneage --env-file .env -p 8000:8000 -v stoneage-data:/data stoneage-ai
```

Without Docker: `pip install -e .[dev]` then
`uvicorn stoneage_ai.app.main:app --host 0.0.0.0 --port 8000` with the same env vars.
Put it behind HTTPS (Caddy or Cloudflare Tunnel) before using WhatsApp.

Then open `https://<server>/setup`, log in with `STONEAGE_ADMIN_TOKEN`, and type in:
dialer usernames and passwords, the Anthropic API key, and the WhatsApp details. Use
"Test login" for each dialer. Passwords are encrypted on disk and never shown again.

For local testing without a key in the setup page you can use `ant auth login   # or set ANTHROPIC_API_KEY`.

### WhatsApp

1. In Meta for Developers create an app with the WhatsApp product and a phone number.
2. Webhook URL: `https://<server>/whatsapp/webhook`, verify token: the same text you put on the
   setup page. Subscribe to `messages`.
3. On the setup page save the access token, phone number ID, app secret, and allowed numbers.
   Messages from any other number are ignored.

Alerts are sent as plain text, which WhatsApp only delivers within 24 hours of your last message
to the bot. Message the bot once at the start of each shift.

### AI model

Claude Opus 5.5 (`claude-opus-5-5`) with low effort for quick replies. Refusal fallbacks are on
(`fallbacks: "default"`): if the main model declines a request, the API retries it on a
fallback model in the same call.
