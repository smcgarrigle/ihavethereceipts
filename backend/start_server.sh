#!/bin/bash
# Ensure we are in the script's directory
cd "$(dirname "$0")"

# Load existing ../.env to read current default
CURRENT_BACKEND=$(grep -E '^OCR_BACKEND=' ../.env 2>/dev/null | cut -d= -f2 | tr -d ' ' || echo "local")

echo ""
cat << 'EOF'
                                                  :-===::..
                                                ::-::+***######*++==-::..
                                               -*-.        .::--==+++*****#**++==--::.::
                                              :#=.                       ..::-==++*+===...
                                              =:::-==-::...                       :-.-..
                                        .::-----:  ::-===+++++==--:...            *=*.
                                  .:---=---..**+-:.-..:  :  :..---====++++===-::.*-*=
                           ..:--===-:- :. - :+==- .:.:-:-=--=-:-:...  .   -:::=+*+.*.
                      .::-====--. :  :.:::-.=-:=:..: ..  .  . .-::=---=--:-  .:::--=
                .:--=====-: :  :..-::- :. : ----..:-:-----:::..:  .  .:.-=----:-==*.
         ..::--====-:.:  .  ::::. :  : ::.:.-.::.       ...::.---==--=-===-.  .=-=+
      ==-::::::-. ..  :.:::... .. ::.-.:  : ::::.::::-:.:  ...:-===-:-..:.-:-:=-:+.
     .*#**++-..:  .:..:  .  .:.::.:  : :::-.::--  .  ::-==-=====-=+=--::--- :-= =+
      -#@@@@%%%##*+=:.:..::... .  :..-::. . .:::  ..:-=======:.=  =+=-:::---=+:.=:
        +*=+**#%%%%%%%%##*+---.::.:. : .  :-----==++++=--..:--==:--=:. . :.-=: ++
      .+++: :  --==++*#%%%%%%%##*+=:.::--=-++++++++=-::.-:--:::: :.---=:=--== :+-
       :=*+-==--: ::..-:.-==*#%%%%+::.:...-*%*+=..  .:-=-==--:-: -::. : .-=++:-+
         += --:==-=+-.-. .. .----++--::::-=++---=--:-. . :.-:==---:::.:.-==: .+:
       ::+=::: :: :=:.-======-.  .: .-:-:-:-===::--:-::-:---..: -:.:----===. -+
       -+++-.-  - .=:.::..-.:----=--=-::.:.--:-:.-.:-:--:--..:-.=-:: . .-=::.=-
         .*+=+--=---: .:  : ::-::--:==--:::=-.====++=-=-:==-:-:.:..:.---=:  :=
        ::+=:=:.=-:+=:--::-:.::..:-:::--:::==-=======+=+++++==-:::--:::--...--
        ======. -: ==--==++-:--:::=::.-:::-==---=========+=======++=+-.=:...-
          -==+==+=::-  -:-=--=+++=---:--:--==-======================+:-=.  ::
        .:--::-.-=-=+=-=::=:::-::==-=-----======================----..--=+-.
        :==----.:-:-=-==+++=--=====-=======================-=----::::=---:.
           +==+===-==-===+++**+***==++=====================--------:.    .-*-
         :==+==+*+**++*+=++=++=++*=++=----=-=-=========-=====-==-==-::.    :=:
         .=++#=-+++*+*#++**=**=+**==+++==+===---------==-----:.    .::-===---=
            .:-=*+=*+-**+**=**=+**==+++++==---===-::::::.::               .::::
                 .:==+**-+*++*++**==+=-----=====-==-:.   .++.               :*=
                      .:-=*++**-+*+=++++++=----=-:.        -=.           .:---.
                         :-++++=*#+=+-:::--==:.             -=       .:---=-.
                    :-++=--:.   .:::-:::::..                 -- .::---:.---.
                  .%%=-:.....                                =-==-:.    .--
                  .+%#+*:::.                             :-===-:         --
                   :*%%%#+=-                         .:-==-:.
                      -=*#%%#*-.                  .:---:.
                         .--+#####+-.         .:--=-:                            .
                               :-+###+-...:-=+++-.
                                    .::::---==--
                                            ----
                                          . :---
                                             ..
EOF
echo "╔══════════════════════════════════════════════════════════════╗"
echo "║           I have the receipts – OCR Backend                  ║"
echo "╠══════════════════════════════════════════════════════════════╣"
echo "║  1) Local   – LM Studio (Port 1234)          private         ║"
echo "║  2) Local   – Ollama    (Port 11434)         private         ║"
echo "║  3) Cloud   – Google Gemini API              needs key       ║"
echo "║  4) Cloud   – OpenRouter connector           needs key       ║"
echo "╠══════════════════════════════════════════════════════════════╣"
echo "║  4 runs your receipts through your own OpenRouter account,   ║"
echo "║    on a model you choose. See README.md for details.         ║"
echo "╚══════════════════════════════════════════════════════════════╝"
echo ""
echo -n "  Choose backend [current: $CURRENT_BACKEND] (press Enter to keep): "
read -r CHOICE

case "$CHOICE" in
  1)
    NEW_BACKEND="local"
    NEW_MODEL="qwen/qwen2.5-vl-7b"
    NEW_URL="http://localhost:1234/v1"
    ;;
  2)
    NEW_BACKEND="local"
    NEW_MODEL="llama3.2-vision:11b"
    NEW_URL="http://localhost:11434/v1"
    ;;
  3)
    NEW_BACKEND="gemini"
    NEW_URL=""
    # Gemini reads GEMINI_MODEL_NAME, not OCR_MODEL. "auto" (or unset) lets the
    # app pick the newest flash model from Google's live list at startup, so
    # nothing here goes stale when Google ships a new version.
    CURRENT_GEMINI=$(grep -E '^GEMINI_MODEL_NAME=' ../.env 2>/dev/null | cut -d= -f2- | tr -d ' ')
    echo ""
    echo "  Gemini model — 'auto' picks the newest flash model at startup;"
    echo "  or pin one, e.g. gemini-3.1-flash-lite. List: https://ai.google.dev/gemini-api/docs/models"
    echo -n "  Model [current: ${CURRENT_GEMINI:-auto}] (press Enter to keep): "
    read -r ENTERED_GEMINI
    NEW_GEMINI="${ENTERED_GEMINI:-${CURRENT_GEMINI:-auto}}"
    ;;
  4)
    NEW_BACKEND="openrouter"
    NEW_URL=""   # OpenRouter ignores OCR_BACKEND_URL — see ocr._local_backend_url
    # No default model: OpenRouter serves hundreds at wildly different prices
    # and capabilities, so the choice has to be the user's.
    CURRENT_MODEL=$(grep -E '^OCR_MODEL=' ../.env 2>/dev/null | cut -d= -f2- | tr -d ' ')
    case "$CURRENT_MODEL" in
      */*) ;;                # already an OpenRouter-style id
      *) CURRENT_MODEL="" ;; # a local model name (llava:7b) is not a valid one
    esac
    echo ""
    echo "  Model ID — must accept image input. Free, image-capable and"
    echo "  zero-retention options are listed at:"
    echo "  https://openrouter.ai/models?zdr=true&max_price=0&input_modalities=image"
    echo -n "  Model${CURRENT_MODEL:+ [current: $CURRENT_MODEL]}: "
    read -r ENTERED_MODEL
    NEW_MODEL="${ENTERED_MODEL:-$CURRENT_MODEL}"
    if [ -z "$NEW_MODEL" ]; then
      echo -e "\033[1;31m  ✗ No model given — OCR will fail until OCR_MODEL is set in .env.\033[0m"
    fi
    # A model the user typed by hand is a deliberate choice, so record the
    # paid opt-in rather than making them discover a second env var. The
    # code-level guard stays for anyone hand-editing .env.
    case "$NEW_MODEL" in
      "" ) ;;
      *:free ) NEW_PAID="0" ;;
      * ) NEW_PAID="1" ;;
    esac
    ;;
  "")
    NEW_BACKEND="$CURRENT_BACKEND"
    NEW_MODEL=$(grep -E '^OCR_MODEL=' ../.env 2>/dev/null | cut -d= -f2 || echo "llava:7b")
    NEW_URL=$(grep -E '^OCR_BACKEND_URL=' ../.env 2>/dev/null | cut -d= -f2 || echo "http://localhost:1234/v1")
    ;;
  *)
    echo "  Invalid choice — keeping current backend: $CURRENT_BACKEND"
    NEW_BACKEND="$CURRENT_BACKEND"
    NEW_MODEL=$(grep -E '^OCR_MODEL=' ../.env 2>/dev/null | cut -d= -f2 || echo "llava:7b")
    NEW_URL=$(grep -E '^OCR_BACKEND_URL=' ../.env 2>/dev/null | cut -d= -f2 || echo "http://localhost:1234/v1")
    ;;
esac

# Update ../.env
if [ -f "../.env" ]; then
  # Replace in place (macOS + Linux compatible)
  if grep -q "^OCR_BACKEND=" ../.env; then
    sed "s/^OCR_BACKEND=.*/OCR_BACKEND=$NEW_BACKEND/" ../.env > ../.env.tmp && mv ../.env.tmp ../.env
  else
    echo "OCR_BACKEND=$NEW_BACKEND" >> ../.env
  fi

  if [ "$NEW_BACKEND" = "gemini" ]; then
    # Gemini ignores OCR_MODEL, so keep any local/OpenRouter model on file. Drop
    # a bare gemini-* value: older versions of this script wrote one here, and
    # it only ever made the active model look like something it wasn't.
    grep -v '^OCR_MODEL=gemini-' ../.env > ../.env.tmp; mv ../.env.tmp ../.env
  elif grep -q "^OCR_MODEL=" ../.env; then
    sed "s|^OCR_MODEL=.*|OCR_MODEL=$NEW_MODEL|" ../.env > ../.env.tmp && mv ../.env.tmp ../.env
  else
    echo "OCR_MODEL=$NEW_MODEL" >> ../.env
  fi

  if [ -n "$NEW_URL" ]; then
    if grep -q "^OCR_BACKEND_URL=" ../.env; then
      sed "s|^OCR_BACKEND_URL=.*|OCR_BACKEND_URL=$NEW_URL|" ../.env > ../.env.tmp && mv ../.env.tmp ../.env
    else
      echo "OCR_BACKEND_URL=$NEW_URL" >> ../.env
    fi
  fi
else
  echo "OCR_BACKEND=$NEW_BACKEND" >> ../.env
  if [ "$NEW_BACKEND" != "gemini" ]; then echo "OCR_MODEL=$NEW_MODEL" >> ../.env; fi
  if [ -n "$NEW_URL" ]; then echo "OCR_BACKEND_URL=$NEW_URL" >> ../.env; fi
fi

# Only written when option 3 was chosen.
if [ -n "$NEW_GEMINI" ]; then
  if grep -q "^GEMINI_MODEL_NAME=" ../.env 2>/dev/null; then
    sed "s|^GEMINI_MODEL_NAME=.*|GEMINI_MODEL_NAME=$NEW_GEMINI|" ../.env > ../.env.tmp && mv ../.env.tmp ../.env
  else
    echo "GEMINI_MODEL_NAME=$NEW_GEMINI" >> ../.env
  fi
fi

# Only written when option 4 was chosen with a model — pressing Enter to keep
# the current backend leaves whatever is already on file untouched.
if [ -n "$NEW_PAID" ]; then
  if grep -q "^OPENROUTER_ALLOW_PAID=" ../.env 2>/dev/null; then
    sed "s|^OPENROUTER_ALLOW_PAID=.*|OPENROUTER_ALLOW_PAID=$NEW_PAID|" ../.env > ../.env.tmp && mv ../.env.tmp ../.env
  else
    echo "OPENROUTER_ALLOW_PAID=$NEW_PAID" >> ../.env
  fi
fi

if [ "$NEW_BACKEND" = "gemini" ]; then
  # Report what Gemini will actually use, which is not OCR_MODEL.
  NEW_MODEL=$(grep -E '^GEMINI_MODEL_NAME=' ../.env 2>/dev/null | cut -d= -f2- | tr -d ' ')
  case "$NEW_MODEL" in
    ""|auto|AUTO) NEW_MODEL="auto — newest flash model on Google's list" ;;
  esac
fi

echo ""
echo "  ✓ OCR backend set to: $NEW_BACKEND ($NEW_MODEL)"
echo ""

if [ "$NEW_BACKEND" = "gemini" ]; then
  GEMINI_KEY_VAL="${GEMINI_API_KEY:-$(grep -E '^GEMINI_API_KEY=' ../.env 2>/dev/null | tail -n1 | cut -d= -f2- | tr -d ' "'"'"'')}"
  case "$GEMINI_KEY_VAL" in
    ""|your_api_key_here|your_key_here|your-api-key|your_api_key)
      echo -e "\033[1;31m  ✗ GEMINI_API_KEY is not set in .env — OCR will fail.\033[0m"
      echo "    Get a free key at https://aistudio.google.com/apikey and add GEMINI_API_KEY=... to .env."
      echo ""
      ;;
  esac
fi

if [ "$NEW_BACKEND" = "openrouter" ]; then
  if ! grep -qE '^OPENROUTER_API_KEY=.+' ../.env 2>/dev/null; then
    echo -e "\033[1;31m  ✗ OPENROUTER_API_KEY is not set in .env — OCR will fail.\033[0m"
    echo "    Get a free key at https://openrouter.ai/keys (no payment method needed)."
    echo ""
  fi

  CURRENT_TRAINING=$(grep -E '^OPENROUTER_ALLOW_TRAINING=' ../.env 2>/dev/null | cut -d= -f2 | tr -d ' ')
  if [ "$CURRENT_TRAINING" = "1" ]; then
    echo -e "\033[1;33m  ⚠ OPENROUTER_ALLOW_TRAINING=1 — the serving provider may retain\033[0m"
    echo -e "\033[1;33m    and train on your receipts.\033[0m"
  else
    echo "  🔒 Sending provider.data_collection=deny — providers that train on"
    echo "     your data are refused."
  fi

  case "$NEW_MODEL" in
    *:free) ;;
    ?*) echo "  💳 $NEW_MODEL is a paid model — it bills your OpenRouter credits." ;;
  esac
  echo ""
fi

if [ "$NEW_BACKEND" = "local" ]; then
  while true; do
    echo "  Checking if local OCR backend is running at $NEW_URL..."
    if curl -s -f --max-time 3 "$NEW_URL/models" > /dev/null; then
      echo "  ✓ Local backend is responding."
      echo ""
      break
    else
      echo -e "\033[1;31m  ✗ Local backend is NOT responding.\033[0m"
      echo "  Please start LM Studio / Ollama, load a vision model, and ensure the local server is running."
      echo -n "  Press Enter to check again, or type 'skip' to ignore: "
      read -r CHECK_CHOICE
      if [ "$CHECK_CHOICE" = "skip" ]; then
        echo ""
        break
      fi
      echo ""
    fi
  done
fi

# The app has no authentication, so bind to loopback by default. To reach it
# from a phone or another machine, put Tailscale in front rather than widening
# the bind: `tailscale serve --bg 8000` publishes it to your tailnet over HTTPS
# and proxies to 127.0.0.1, so loopback is all it needs.
# Widen deliberately with:  HOST=0.0.0.0 ./start_server.sh
HOST="${HOST:-127.0.0.1}"

echo "Starting server on ${HOST}:8000..."
if [ "$HOST" = "0.0.0.0" ]; then
    echo -e "\033[1;33m  ⚠ Bound to all interfaces — the app has no authentication.\033[0m"
fi
# Check for SSL certificates
if [ -f "certs/server.crt" ] && [ -f "certs/server.key" ]; then
    echo "  [SSL] Certificates detected. Starting in HTTPS mode..."
    ./.venv/bin/python -m uvicorn app.main:app --reload --host "$HOST" --port 8000 \
        --ssl-certfile certs/server.crt \
        --ssl-keyfile certs/server.key
else
    echo "  [HTTP] No certificates detected. Starting in standard mode."
    ./.venv/bin/python -m uvicorn app.main:app --reload --host "$HOST" --port 8000
fi
