from pathlib import Path
from yaml import safe_load, safe_dump


class Storage:
    def __init__(self):
        self.file = Path("data.yaml")
        self.file.touch(exist_ok=True)

    def load(self):
        with self.file.open(encoding="utf-8") as f:
            data = safe_load(f)
        return data

    def save(self, data):
        with self.file.open("w", encoding="utf-8") as f:
            safe_dump(data, f)


if __name__ == "__main__":
    a = Storage()
    b = a.load()
    print(b)
