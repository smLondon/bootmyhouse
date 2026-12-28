#!/bin/sh
# The face finder on our own server (Ubuntu, Python 3.12; ARM or x86), for backend/providers/faces.py.
# Run there from this folder: sh setup.sh   (needs sudo). Shared on Tailscale only, port 5001.
# Safe to run again: it updates app.py and keeps the models and the key.
set -e
# The Pi's key, read first, before anything else can take from stdin (see below).
[ -z "${FROM_STDIN:-}" ] || { read -r line; KEY_IN="${line#FACES_KEY=}"; [ -n "$KEY_IN" ] || { echo "no FACES_KEY on stdin"; exit 1; }; }
sudo mkdir -p /opt/faces/models && sudo chown -R "$USER" /opt/faces
cp app.py /opt/faces/
python3 -m venv /opt/faces/venv
/opt/faces/venv/bin/pip install -q "opencv-python-headless==4.10.0.84" "numpy<2.3" "fastapi==0.115.*" "uvicorn==0.32.*"
cd /opt/faces/models
for m in face_detection_yunet/face_detection_yunet_2023mar.onnx face_recognition_sface/face_recognition_sface_2021dec.onnx; do
  [ -f "$(basename $m)" ] || curl -sSL -o "$(basename $m)" "https://github.com/opencv/opencv_zoo/raw/main/models/$m"
done
# The key the Pi sends (FACES_KEY in the Pi's .env), readable by root only. On a rebuilt server,
# give the Pi's key so the Pi needs no change (read on the Pi, never typed into a file here):
#   ssh <pi> 'grep ^FACES_KEY= ~/family-dashboard/.env' | ssh <server> 'cd <this folder> && FROM_STDIN=1 sh setup.sh'
# Otherwise a new one is made (first time only); put it in the Pi's .env as FACES_KEY.
if [ -n "${KEY_IN:-}" ]; then
  echo "FACES_KEY=$KEY_IN" | sudo tee /etc/faces.env >/dev/null; sudo chmod 600 /etc/faces.env
elif ! sudo test -f /etc/faces.env; then
  echo "FACES_KEY=$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')" | sudo tee /etc/faces.env >/dev/null; sudo chmod 600 /etc/faces.env
  echo "A new key: put it in the Pi's .env as FACES_KEY (sudo cat /etc/faces.env)"
fi
cd - >/dev/null
sed "s/^User=.*/User=$USER/" faces.service | sudo tee /etc/systemd/system/faces.service >/dev/null
sudo systemctl daemon-reload && sudo systemctl enable faces && sudo systemctl restart faces
sleep 4
sudo tailscale serve --bg --tcp 5001 tcp://127.0.0.1:5001
curl -s localhost:5001/health && echo
