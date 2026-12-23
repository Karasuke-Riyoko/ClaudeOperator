Paste everything below the line into Antigravity.

---
You are helping set up free AI tools on this Windows PC for my project at C:\Users\Asus\ClaudeOperator.
Rules: tell me the exact command before running it and wait for my OK for each install. Only do the steps below. Do not touch other files, settings or accounts, and never enter passwords or API keys.

1. Check what is already installed and report it: `winget --version`, `node --version`, `ollama --version`, `opencode --version`.
2. If Ollama is missing: `winget install Ollama.Ollama`. Then open a NEW terminal and run `ollama --version`.
3. Download a small free model: `ollama pull llama3.2:3b`. Then test it: `ollama run llama3.2:3b "reply with the word OK"`.
4. If OpenCode is missing (needs Node.js 20+): `npm install -g opencode-ai`, then `opencode --version`. If that package name fails, look up the official install command on opencode.ai and show it to me before running.
5. Run `ollama list` and show me the output.
6. Run the self-check: `cd C:\Users\Asus\ClaudeOperator` then `.venv\Scripts\python.exe -m workforce.cli agents list --no-versions` and show me which agents it detects.
7. Summarise what is installed, what failed, and anything that needs me.
