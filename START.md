# How to start KnockClips

You need Python 3.10 or newer, `ffmpeg`, and an AI key (you can add the key after starting).

## Windows

Open a terminal in the KnockClips folder and run:

```powershell
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python -m studio.server
```

If `python` does not work, try `py`.

## Linux

Open a terminal in the KnockClips folder and run:

```bash
sudo apt install python3 python3-venv python3-pip ffmpeg
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python -m studio.server
```

## macOS

Open a terminal in the KnockClips folder and run:

```bash
brew install python ffmpeg
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python -m studio.server
```

## Open the app

Go to **http://127.0.0.1:8765** in your browser. There is no sign-in: it opens straight to the dashboard.

The first start downloads the English speech model (about 480 MB). Leave the terminal open while using KnockClips; press `Ctrl+C` to stop it.

## Add your AI key

KnockClips makes no clips until you set up an AI service:

1. Open the **AI** page (the AI card at the bottom of the sidebar).
2. Choose a service (for example Gemini), get a key from the provider, paste it in, and press **Save and test**.

Alternatively, put these three lines in a `.env` file in the KnockClips folder (see [.env.example](.env.example)):
