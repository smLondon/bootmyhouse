#!/bin/sh
# The speaker's voice on our own server (Ubuntu, Python 3.12; ARM or x86), for PIPER_URL in the
# Pi's .env (backend/providers/speaker.py). Run there from this folder: sh setup.sh  (needs sudo).
# Piper's web server on 127.0.0.1:5000, shared on Tailscale only. The voice is the public
# southern_english_female (medium, and low as a spare) from rhasspy/piper-voices.
set -e
sudo mkdir -p /opt/piper/voices && sudo chown -R "$USER" /opt/piper
python3 -m venv /opt/piper/venv
/opt/piper/venv/bin/pip install -q "piper-tts==1.9.2" "Flask==3.1.*"
V=https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_GB/southern_english_female
for q in medium low; do
  for f in "en_GB-southern_english_female-$q.onnx" "en_GB-southern_english_female-$q.onnx.json"; do
    [ -f "/opt/piper/voices/$f" ] || curl -sSL -o "/opt/piper/voices/$f" "$V/$q/$f"
  done
done
sed "s/^User=.*/User=$USER/" piper.service | sudo tee /etc/systemd/system/piper.service >/dev/null
sudo systemctl daemon-reload && sudo systemctl enable --now piper
sudo tailscale serve --bg --tcp 5000 tcp://127.0.0.1:5000
sleep 5
curl -s -o /dev/null -w "piper: %{http_code}\n" -X POST -H "Content-Type: application/json" -d '{"text": "Hello"}' localhost:5000/synthesize
