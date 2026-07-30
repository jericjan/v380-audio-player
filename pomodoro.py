from enum import Enum, auto
from pathlib import Path
import time
from typing import NewType, Union

from main import Camera
from storage import Storage

Minute = NewType("Minute", float)


class PomoWork(Enum):
    STANDARD = Minute(25)


class PomoBreak(Enum):
    SHORT = Minute(5)
    LONG = Minute(15)


class Sound(Enum):
    WORK = Path("audio/work.wav")
    SHORT = Path("audio/short_break.wav")
    LONG = Path("audio/long_break.wav")
    # WORK = Path("audio/bell.wav")
    # SHORT = Path("audio/bell.wav")
    # LONG = Path("audio/bell.wav")


loop: list[Union[PomoBreak, PomoWork]] = [
    PomoWork.STANDARD,
    PomoBreak.SHORT,
    PomoWork.STANDARD,
    PomoBreak.SHORT,
    PomoWork.STANDARD,
    PomoBreak.SHORT,
    PomoWork.STANDARD,
    PomoBreak.LONG,
]

if any(not x.exists() for x in (y.value for y in Sound)):
    raise ValueError("Some audio files don't exist")

last_time = time.time()
cam_name = "living-room"

data = Storage().load().get(cam_name)

while True:
    for pomo in loop:
        file = None
        if isinstance(pomo, PomoWork):
            file = Sound.WORK
        else:  # Pomo break
            if pomo == PomoBreak.SHORT:
                file = Sound.SHORT
            elif pomo == PomoBreak.LONG:
                file = Sound.LONG
        if file is None:
            raise Exception("file should not be none")
        cam = Camera(cam_name)
        cam.play_audio(data, file.value, None, loop=False)
        new_time = last_time + (pomo.value * 60)
        
        while time.time() < new_time:
            time.sleep(0)

        last_time = new_time
