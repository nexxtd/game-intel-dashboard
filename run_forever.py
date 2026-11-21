"""Keeps bot.py running: restarts it whenever it exits or crashes, and says why.

    python run_forever.py

Button clicks, slash commands and the auto-scan posts all need bot.py to be running, so when it dies the
buttons on old cards say "This interaction failed". Start THIS instead of bot.py, ideally at boot
(see README, "Keep the Discord bot online").
"""
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
FAST_CRASH_S = 30      # exits sooner than this count as crash loops: wait longer each time
MAX_WAIT_S = 300


def main():
    wait = 3
    while True:
        started = time.time()
        print(f"[run_forever] starting bot.py ({time.strftime('%Y-%m-%d %H:%M:%S')})", flush=True)
        code = subprocess.call([sys.executable, "-u", os.path.join(HERE, "bot.py")], cwd=HERE)
        ran = time.time() - started
        wait = 3 if ran > FAST_CRASH_S else min(MAX_WAIT_S, wait * 2)
        print(f"[run_forever] bot.py exited with code {code} after {ran:.0f}s, restarting in {wait}s", flush=True)
        time.sleep(wait)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
