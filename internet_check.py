from pathlib import Path
import queue
import subprocess
from main import Camera
from storage import Storage
return_code = 1
while return_code == 1:
    a = subprocess.run("ping -n 1 1.1.1.1")
    return_code = a.returncode

cam_name = "backyard"
cam = Camera(cam_name)
data = Storage().load().get(cam_name)
while True:
    try:
        cam.play_audio(data, Path("audio/internet_restored.wav"), None, loop=True)
        break
    except Exception:
        pass
