# ADR-0019: The hardware monitor and the resource guard

**Status:** Accepted · **Date:** 2026-11-29

## Context
The RTX 2070 Super has 8 GB of VRAM, and desktop apps already use about 5 GB of it at idle
(ARCHITECTURE §2). A model that doesn't fit spills to the CPU and runs 2 to 4 times slower, or
pushes other apps out of VRAM. The Phase 3 exit asks for two things:
- the resource guard refuses a load when VRAM is too low;
- the UI shows no made-up metrics.

ADR-0009 also applies: when the chosen model can't run, Syrion says so. It never switches to a
smaller model on its own.

## Decision
- **One monitor, in `syrion_runtime.hardware`.**
  - `psutil` reads CPU, RAM and the disk that holds the data folder.
  - `nvidia-ml-py` (NVML) reads each NVIDIA GPU: name, driver, VRAM, load and temperature.
  - Snapshots are cached for 2 seconds, so the dashboard's polling doesn't add load. The guard
    always asks for a fresh one.
- **A reading is real, or it is unavailable.**
  - Any reading that fails becomes `Unavailable` with a reason ("no NVIDIA GPU was found"). The
    other readings are still taken.
  - An unexpected error is reported by its type only, so a path or other detail in its message
    never reaches the dashboard.
  - An optional value the card doesn't support, such as temperature, is left out. It is never
    filled in.
- **The guard checks before Ollama loads a model.** The router calls it after the stop check and
  before sending. A model that runs on this PC (Ollama) passes only if:
  - it is already loaded (Ollama's `/api/ps`), so no new memory is needed; or
  - there is room for it. Room means:
    - the largest free VRAM on one GPU, plus the VRAM held by models Ollama has loaded, because
      Ollama unloads those first;
    - this must be at least the model's measured size plus a 0.5 GiB margin;
    - at least 2 GiB of RAM must also be free.
- **Deny by default.** If GPU memory or RAM can't be read, the load is refused, with the reason.
  If Ollama can't say what is loaded, nothing is credited for unloading.
- **A refusal is `insufficient_resources`, and nothing is swapped (ADR-0009).**
  - The message gives the numbers ("needs about 4.11 GiB of VRAM (3.61 GiB plus 0.50 GiB margin)
    but only 3.50 GiB is free").
  - It names the registered models that fit now, so the owner can choose one with `--model`.
  - A refusal sends nothing to Ollama, records no usage row and doesn't count against the circuit
    breaker.
- **Where it shows.**
  - `syrion system` prints the readings, what Ollama has loaded and which models fit now.
  - `syrion models` has a FITS NOW column.
  - `GET /api/system/status` (session required) serves the same to the dashboard. The Home page
    polls it every 10 seconds. A section that couldn't be read says "Unavailable" and its numbers
    are `null`.
- **Ollama keeps one model at a time.** The owner sets `OLLAMA_MAX_LOADED_MODELS=1` for their
  Windows account. Syrion never changes Ollama's settings.
- **New runtime dependencies:** `psutil` and `nvidia-ml-py`. They have no type stubs, so mypy
  ignores their missing imports.

## Consequences
- The check is made just before the load. Another app can still take VRAM between the check and
  the load. The margin covers small changes, not a game starting at that moment.
- The model sizes come from the 2026-11-28 benchmark at the registry's context sizes. A larger
  context, or a new tag behind the same name, needs a new measurement.
- On a PC without an NVIDIA card or driver, every local model is refused. That is intended:
  Syrion can't tell whether it would fit.
- Tests never touch the real GPU. A fake PC is installed for every test, and `pynvml` is replaced
  with a fake module. `SYRION_HARDWARE_TESTS=1` runs one optional check against the real card.
