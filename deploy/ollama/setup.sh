#!/bin/sh
# The backup model and the daily triage on our own server, for OLLAMA_URL in the Pi's .env
# (backend/core/ollama.py, backend/providers/triage.py). Run there: sh setup.sh  (needs sudo).
# Ollama's own installer, the models config.yaml names, kept loaded 30 minutes after use (a
# cold start is slow), and port 11434 shared on Tailscale only.
set -e
command -v ollama >/dev/null || curl -fsSL https://ollama.com/install.sh | sh
sudo mkdir -p /etc/systemd/system/ollama.service.d
printf '[Service]\nEnvironment="OLLAMA_KEEP_ALIVE=30m"\n' | sudo tee /etc/systemd/system/ollama.service.d/keep-alive.conf >/dev/null
sudo systemctl daemon-reload && sudo systemctl restart ollama
sleep 3
# config.yaml's ollama: model, and the smaller one it has been tried with (think: false).
ollama pull qwen3:4b-instruct-2507-q4_K_M
ollama pull qwen3:1.7b-q8_0
sudo tailscale serve --bg --tcp 11434 tcp://127.0.0.1:11434
curl -s localhost:11434/api/version && echo
