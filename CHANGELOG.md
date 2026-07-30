## 0.2.0 (2026-07-30)

### Feat

- add server mode via -s flag
- save new ip from mac resolving to data.yaml
- add mac ip resolving
- add pomodoro test file
- add internet_check test file
- make socket_queue arg optional and add loop arg to play_audio

### Fix

- pad audio chunk if less than chunk size
- add wav type validation

### Perf

- stream audio using producer-consumer queue

## 0.1.0 (2025-12-12)

### Feat

- add logging to file and scoped logs in console
- add multiple camera selection

### Fix

- replace IMA ADPCM implementation with pyami module
- properly close sockets
- catch exceptions from threads
- run mkdir instead of touch for audio folder

### Refactor

- renamed session to handle
- add type hints

## 0.0.1 (2025-12-11)
